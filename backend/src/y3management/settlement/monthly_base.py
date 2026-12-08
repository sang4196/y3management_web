"""Monthly exceptions stay independent of the general salary schedule."""

import json
import unicodedata
from dataclasses import asdict, replace
from datetime import date, datetime
from hashlib import sha256
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Row, text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected, exact_won
from y3management.iam.public import Caller
from y3management.settlement.public import (
    BaseInput,
    GeneralBase,
    MonthlyBase,
    MonthlyBaseCommand,
    MonthlyBaseEvent,
    can_specify_monthly_base,
)

SEOUL = ZoneInfo("Asia/Seoul")

_EVENT = """id,trainer_id,month,revision,kind,manual_before::text,manual_after::text,
          applied_before::text,applied_after::text,general_id,general_revision,general_start,
          general_won::text,reason,actor_id,actor_role,current_home,recorded_at,request_digest"""


def event(row: Row[Any]) -> MonthlyBaseEvent:
    general = (
        GeneralBase(row.general_id, row.general_revision, row.general_start, row.general_won)
        if row.general_id
        else None
    )
    return MonthlyBaseEvent(
        row.id,
        row.trainer_id,
        row.month,
        row.revision,
        row.kind,
        row.manual_before,
        row.manual_after,
        row.applied_before,
        row.applied_after,
        general,
        row.reason,
        row.actor_id,
        row.actor_role,
        row.current_home,
        row.recorded_at.astimezone(SEOUL),
    )


class MonthlyBases:
    def __init__(self, session: Session) -> None:
        self.s = session

    def month_status(self, org: UUID, trainer: UUID, month: date) -> str:
        return str(
            self.s.scalar(
                text("""SELECT status FROM settlement_months
            WHERE organization_id=:o AND trainer_id=:t AND month=:m FOR SHARE"""),
                {"o": org, "t": trainer, "m": month},
            )
            or "UNFINALIZED"
        )

    def monthly_base(
        self,
        org: UUID,
        trainer: UUID,
        home: UUID,
        month: date,
        general: GeneralBase | None,
        activity: bool,
        clock: datetime,
    ) -> MonthlyBase:
        args = {"org": org, "t": trainer, "m": month}
        status = self.month_status(org, trainer, month)
        row = self.s.execute(
            text("""SELECT revision,manual_after::text AS won FROM settlement_monthly_base_versions
          WHERE organization_id=:org AND trainer_id=:t AND month=:m
          ORDER BY revision DESC LIMIT 1"""),
            args,
        ).first()
        revision, manual = (row.revision, row.won) if row else (0, None)
        basis = sha256(
            json.dumps(
                [str(trainer), str(home), month.isoformat(), asdict(general) if general else None],
                default=str,
                sort_keys=True,
            ).encode()
        ).hexdigest()
        source: Literal["general", "manual", "missing", "finalized"]
        component: BaseInput
        if status == "FINALIZED":
            source, applied, component = "finalized", None, "finalized"
        elif manual is not None:
            source, applied, component = "manual", manual, "provided"
        elif general:
            source, applied, component = "general", general.amount_won, "provided"
        else:
            source, applied = "missing", None
            if activity:
                component = "input_required"
            elif revision:
                component = "released_without_activity"
            else:
                component = "no_evidence"
        return MonthlyBase(
            trainer,
            month,
            status,
            revision,
            general if status != "FINALIZED" else None,
            manual,
            applied,
            source,
            basis,
            component,
            can_specify_monthly_base(component, month, clock),
            status != "FINALIZED" and manual is not None,
        )

    def base_command(self, cmd: MonthlyBaseCommand) -> MonthlyBaseCommand:
        reason = cmd.reason.strip()
        if (
            not reason
            or any(unicodedata.category(c) in {"Cc", "Cs"} for c in cmd.reason)
            or cmd.kind not in {"set", "edit", "release"}
            or not 0 <= cmd.expected_revision < 2**63 - 1
            or (cmd.amount_won is None) != (cmd.kind == "release")
        ):
            raise Rejected(422, "invalid_request")
        if cmd.amount_won is not None:
            exact_won(cmd.amount_won)
        return replace(cmd, reason=reason)

    def base_digest(self, trainer: UUID, month: date, cmd: MonthlyBaseCommand) -> bytes:
        return sha256(
            json.dumps(
                [str(trainer), month.isoformat(), asdict(cmd)],
                default=str,
                ensure_ascii=False,
                sort_keys=True,
            ).encode()
        ).digest()

    def base_receipt(
        self, caller: Caller, trainer: UUID, month: date, op: UUID, digest: bytes | None = None
    ) -> MonthlyBaseEvent | None:
        r = self.s.execute(
            text(
                "SELECT "
                + _EVENT
                + """ FROM settlement_monthly_base_versions
          WHERE organization_id=:org AND trainer_id=:t AND month=:m
            AND actor_id=:actor AND id=:op"""
            ),
            {
                "org": caller.organization_id,
                "t": trainer,
                "m": month,
                "actor": caller.account_id,
                "op": op,
            },
        ).first()
        if r is None:
            return None
        if digest is not None and bytes(r.request_digest) != digest:
            raise Rejected(409, "operation_conflict")
        return event(r)

    def base_closed(self, caller: Caller, trainer: UUID, month: date, op: UUID) -> bool:
        return bool(
            self.s.scalar(
                text("""SELECT EXISTS(SELECT FROM settlement_closed_base_requests
          WHERE organization_id=:o AND trainer_id=:t AND month=:m AND actor_id=:a AND id=:op)"""),
                {
                    "o": caller.organization_id,
                    "t": trainer,
                    "m": month,
                    "a": caller.account_id,
                    "op": op,
                },
            )
        )

    def close_base(self, caller: Caller, trainer: UUID, month: date, op: UUID) -> bool:
        return (
            self.s.scalar(
                text("""INSERT INTO settlement_closed_base_requests
          (organization_id,trainer_id,month,actor_id,id) VALUES(:o,:t,:m,:a,:op)
          ON CONFLICT DO NOTHING RETURNING id"""),
                {
                    "o": caller.organization_id,
                    "t": trainer,
                    "m": month,
                    "a": caller.account_id,
                    "op": op,
                },
            )
            is not None
        )

    def base_events(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[MonthlyBaseEvent, ...]:
        rows = self.s.execute(
            text(
                "SELECT "
                + _EVENT
                + """ FROM settlement_monthly_base_versions
          WHERE organization_id=:org AND trainer_id=:t AND month=:m ORDER BY revision DESC
          LIMIT :n OFFSET :off"""
            ),
            {"org": org, "t": trainer, "m": month, "n": limit, "off": offset},
        )
        return tuple(event(r) for r in rows)

    def change_monthly_base(
        self,
        caller: Caller,
        home: UUID,
        state: MonthlyBase,
        cmd: MonthlyBaseCommand,
        digest: bytes,
        at: datetime,
    ) -> MonthlyBaseEvent:
        if state.status == "FINALIZED":
            raise Rejected(409, "settlement_finalized")
        if state.revision != cmd.expected_revision or state.basis != cmd.expected_basis:
            raise Rejected(409, "monthly_base_changed")
        if (cmd.kind == "set") != (state.manual_won is None):
            raise Rejected(409, "monthly_base_changed")
        if cmd.kind == "set" and not state.can_set:
            raise Rejected(409, "settlement_basis_missing")
        if cmd.kind == "edit" and cmd.amount_won == state.manual_won:
            raise Rejected(409, "monthly_base_unchanged")
        if state.revision:
            previous = self.s.scalar(
                text("""SELECT recorded_at FROM settlement_monthly_base_versions
               WHERE organization_id=:org AND trainer_id=:t AND month=:m AND revision=:v"""),
                {
                    "org": caller.organization_id,
                    "t": state.trainer_id,
                    "m": state.month,
                    "v": state.revision,
                },
            )
            if previous is None or at < previous:
                raise Rejected(409, "clock_conflict")
        general = state.general
        applied = (
            cmd.amount_won
            if cmd.amount_won is not None
            else general.amount_won
            if general
            else None
        )
        args = {
            "org": caller.organization_id,
            "t": state.trainer_id,
            "m": state.month,
            "v": state.revision + 1,
            "op": cmd.operation_id,
            "k": cmd.kind,
            "before": state.manual_won,
            "after": cmd.amount_won,
            "applied_before": state.applied_won,
            "applied_after": applied,
            "g": general.id if general else None,
            "gv": general.revision if general else None,
            "gm": general.start_month if general else None,
            "gw": general.amount_won if general else None,
            "actor": caller.account_id,
            "role": "MASTER" if caller.master else "BRANCH_ADMIN",
            "ctx": None if caller.master else caller.branch_id,
            "home": home,
            "reason": cmd.reason,
            "at": at,
            "digest": digest,
        }
        r = self.s.execute(
            text(
                """INSERT INTO settlement_monthly_base_versions
          (organization_id,trainer_id,month,revision,id,kind,manual_before,manual_after,
           applied_before,applied_after,general_id,general_revision,general_start,general_won,
           actor_id,actor_role,actor_branch,current_home,reason,recorded_at,request_digest)
          VALUES(:org,:t,:m,:v,:op,:k,CAST(:before AS numeric),CAST(:after AS numeric),
           CAST(:applied_before AS numeric),CAST(:applied_after AS numeric),
           :g,:gv,:gm,CAST(:gw AS numeric),
           :actor,:role,:ctx,:home,:reason,:at,:digest) ON CONFLICT DO NOTHING RETURNING """
                + _EVENT
            ),
            args,
        ).first()
        if r is None:
            raise Rejected(409, "operation_conflict")
        return event(r)
