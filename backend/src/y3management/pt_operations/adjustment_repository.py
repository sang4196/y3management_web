"""Exact NUMERIC arithmetic, small digest keys, and immutable per-operation balance facts."""

import hashlib
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.pt_operations.pass_state_repository import StateRepository
from y3management.pt_operations.public import (
    AdjustmentCommand,
    AdjustmentEvent,
    AdjustmentResult,
    PassBalance,
    PassState,
)


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("ascii")).digest()


class AdjustmentRepository:
    def __init__(self, session: Session) -> None:
        self.s = session
        self.states = StateRepository(session)

    def initialize(self, org: UUID, ident: UUID) -> None:
        self.s.execute(
            text("""INSERT INTO pt_pass_balance_versions(organization_id,pass_id,version,
          remaining,remaining_hash,kind,state_version,manual_expired,state_recorded_at,recorded_at,
          origin_quantity,origin_issued_at) SELECT organization_id,id,1,initial_remaining_sessions,
          sha256(convert_to(initial_remaining_sessions::text,'UTF8')),'issued',1,false,issued_at,issued_at,
          initial_remaining_sessions,issued_at FROM pt_passes WHERE organization_id=:o AND
            id=:i"""),
            {"o": org, "i": ident},
        )
        self.s.execute(
            text(
                "INSERT INTO "
                "pt_pass_balance_heads(organization_id,pass_id,current_version)"
                " VALUES(:o,:i,1)"
            ),
            {"o": org, "i": ident},
        )

    def version(self, org: UUID, ident: UUID, version: int) -> PassBalance:
        r = self.s.execute(
            text(
                "SELECT version,trunc(remaining)::text,recorded_at FROM "
                "pt_pass_balance_versions WHERE organization_id=:o AND "
                "pass_id=:i AND version=:v"
            ),
            {"o": org, "i": ident, "v": version},
        ).one()
        return PassBalance(ident, r[0], r[1], r[2])

    def operation(self, org: UUID, ident: UUID) -> tuple[AdjustmentResult, UUID, bytes] | None:
        r = (
            self.s.execute(
                text(
                    "SELECT * FROM pt_pass_adjustment_operations WHERE "
                    "organization_id=:o AND operation_id=:i"
                ),
                {"o": org, "i": ident},
            )
            .mappings()
            .first()
        )
        if r is None:
            return None
        return (
            AdjustmentResult(
                ident,
                r["changed"],
                self.version(org, r["pass_id"], r["after_version"]),
                self.states.get(org, r["pass_id"]),
            ),
            r["actor_id"],
            bytes(r["fingerprint"]),
        )

    def prepare(
        self,
        caller: Caller,
        c: AdjustmentCommand,
        state: PassState,
        role: str,
        branch: UUID | None,
        changed: bool,
        fingerprint: bytes,
    ) -> tuple[AdjustmentResult, AdjustmentEvent | None]:
        before = self.version(caller.organization_id, c.pass_id, state.balance_version)
        try:
            after, negative = self.s.execute(
                text(
                    "SELECT trunc(CAST(:b AS numeric)+CAST(:d AS "
                    "numeric))::text, CAST(:b AS numeric)+CAST(:d AS numeric)<0"
                ),
                {"b": before.remaining_sessions, "d": c.delta},
            ).one()
        except DataError as error:
            if getattr(error.orig, "sqlstate", None) == "22003":
                raise Rejected(422, "invalid_request") from None
            raise
        if negative:
            raise Rejected(409, "negative_balance")
        clock = self.s.execute(text("SELECT clock_timestamp()")).scalar_one()
        if clock < max(before.recorded_at, state.recorded_at):
            raise Rejected(409, "clock_conflict")
        args = {
            "o": caller.organization_id,
            "i": c.pass_id,
            "op": c.operation_id,
            "actor": caller.account_id,
            "role": role,
            "branch": branch,
            "issued": state.issued_branch_id,
            "reason": c.reason,
            "bv": before.version,
            "av": before.version + int(changed),
            "b": before.remaining_sessions,
            "d": c.delta,
            "a": after,
            "bh": digest(before.remaining_sessions),
            "dh": digest(c.delta),
            "ah": digest(after),
            "sv": state.version,
            "expired": state.manual_expired,
            "st": state.recorded_at,
            "bt": before.recorded_at,
            "at": clock if changed else before.recorded_at,
            "t": clock,
            "changed": changed,
            "fingerprint": fingerprint,
        }
        if changed:
            self.s.execute(
                text("""INSERT INTO pt_pass_balance_versions(organization_id,pass_id,version,
              remaining,remaining_hash,kind,source_operation_id,before_version,before_remaining,before_hash,
              delta,delta_hash,before_recorded_at,state_version,manual_expired,state_recorded_at,recorded_at)
              VALUES(:o,:i,:av,CAST(:a AS numeric),:ah,'adjust',:op,:bv,CAST(:b AS numeric),:bh,
              CAST(:d AS numeric),:dh,:bt,:sv,:expired,:st,:at)"""),
                args,
            )
            self.s.execute(
                text(
                    "UPDATE pt_pass_balance_heads SET current_version=:av WHERE"
                    " organization_id=:o AND pass_id=:i"
                ),
                args,
            )
        self.s.execute(
            text("""INSERT INTO pt_pass_adjustment_operations(organization_id,operation_id,pass_id,
          issued_branch_id,actor_id,actor_role,actor_branch,reason,before_version,after_version,before_remaining,
          delta,after_remaining,before_hash,delta_hash,after_hash,state_version,manual_expired,state_recorded_at,
          before_recorded_at,after_recorded_at,recorded_at,changed,fingerprint)
          VALUES(:o,:op,:i,:issued,:actor,:role,:branch,:reason,:bv,:av,CAST(:b AS
            numeric),CAST(:d AS numeric),
          CAST(:a AS numeric),:bh,:dh,:ah,:sv,:expired,:st,:bt,:at,:t,:changed,:fingerprint)"""),
            args,
        )
        current = self.states.get(caller.organization_id, c.pass_id)
        balance = self.version(caller.organization_id, c.pass_id, args["av"])
        result = AdjustmentResult(c.operation_id, changed, balance, current)
        event = AdjustmentEvent(
            caller.organization_id,
            c.operation_id,
            c.pass_id,
            state.issued_branch_id,
            caller.account_id,
            role,
            branch,
            c.reason,
            before.version,
            balance.version,
            before.remaining_sessions,
            c.delta,
            after,
            args["bh"],
            args["dh"],
            args["ah"],
            state.version,
            state.manual_expired,
            state.recorded_at,
            before.recorded_at,
            clock,
        )
        return result, event if changed else None

    def seal(self, org: UUID, result: AdjustmentResult, clock: datetime) -> AdjustmentResult:
        args = {
            "o": org,
            "op": result.operation_id,
            "i": result.committed_balance.pass_id,
            "v": result.committed_balance.version,
            "t": clock,
        }
        if result.changed:
            times = self.s.execute(
                text(
                    "SELECT before_recorded_at,state_recorded_at FROM "
                    "pt_pass_adjustment_operations WHERE organization_id=:o AND"
                    " operation_id=:op"
                ),
                args,
            ).one()
            if clock < max(times):
                raise Rejected(409, "clock_conflict")
            self.s.execute(
                text(
                    "UPDATE pt_pass_balance_versions SET recorded_at=:t WHERE "
                    "organization_id=:o AND pass_id=:i AND version=:v"
                ),
                args,
            )
            self.s.execute(
                text(
                    "UPDATE pt_pass_adjustment_operations SET "
                    "recorded_at=:t,after_recorded_at=:t,validated_at=:t WHERE "
                    "organization_id=:o AND operation_id=:op"
                ),
                args,
            )
            return replace(
                result, committed_balance=replace(result.committed_balance, recorded_at=clock)
            )
        self.s.execute(
            text(
                "UPDATE pt_pass_adjustment_operations SET validated_at=:t WHERE"
                " organization_id=:o AND operation_id=:op"
            ),
            args,
        )
        return result
