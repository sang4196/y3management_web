"""Per-class additional performance. Input and history remain exact decimal won."""

import hashlib
import json
import re
import unicodedata
from dataclasses import replace
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.workforce.public import (
    SupportAmount,
    SupportAmountChange,
    SupportAmountHistory,
    TrainerIdentityFact,
)

SEOUL = ZoneInfo("Asia/Seoul")


class SupportAmounts:
    def __init__(self, session: Session) -> None:
        self.s = session

    def canonical(self, command: SupportAmountChange) -> SupportAmountChange:
        # PostgreSQL NUMERIC represents at most 131072 integer digits. HTTP writes also
        # pass through the existing 8192-byte request body limit before reaching this port.
        if (
            len(command.amount_won) > 131072
            or not re.fullmatch(r"(?:0|[1-9][0-9]*)", command.amount_won)
            or not 0 <= command.expected_version < 2**63 - 1
            or any(unicodedata.category(c) in {"Cc", "Cs"} for c in command.reason)
        ):
            raise Rejected(422, "invalid_request")
        reason = command.reason.strip()
        if len(reason) > 200 or (
            not reason and (command.amount_won == "0" or command.expected_version > 0)
        ):
            raise Rejected(422, "invalid_request")
        return replace(command, reason=reason)

    def digest(self, trainer: UUID, session: UUID, command: SupportAmountChange) -> bytes:
        return hashlib.sha256(
            json.dumps(
                [
                    1,
                    str(trainer),
                    str(session),
                    command.expected_version,
                    command.amount_won,
                    command.reason,
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).digest()

    def current(self, org: UUID, sessions: list[UUID]) -> dict[UUID, tuple[int, str]]:
        if not sessions:
            return {}
        rows = self.s.execute(
            text("""SELECT session_id,version,amount_won::text AS won
           FROM workforce_current_support_amounts WHERE organization_id=:org
           AND session_id=ANY(CAST(:sessions AS uuid[]))"""),
            {"org": org, "sessions": sessions},
        )
        return {r.session_id: (r.version, r.won) for r in rows}

    def receipt(
        self, caller: Caller, trainer: UUID, operation: UUID, digest: bytes | None = None
    ) -> SupportAmount | None:
        row = self.s.execute(
            text("""SELECT session_id,operation_id,version,amount_won::text AS won,
           actor_id,recorded_at,request_digest FROM workforce_support_amount_versions
           WHERE organization_id=:org AND trainer_id=:trainer AND actor_id=:actor
           AND operation_id=:op"""),
            {
                "org": caller.organization_id,
                "trainer": trainer,
                "actor": caller.account_id,
                "op": operation,
            },
        ).first()
        if row is None:
            return None
        if digest is not None and bytes(row.request_digest) != digest:
            raise Rejected(409, "operation_conflict")
        return SupportAmount(
            row.session_id,
            row.operation_id,
            row.version,
            row.won,
            row.actor_id,
            row.recorded_at.astimezone(SEOUL),
        )

    def save(
        self,
        caller: Caller,
        fact: TrainerIdentityFact,
        session: UUID,
        month: date,
        branch: UUID,
        source_at: datetime,
        command: SupportAmountChange,
        digest: bytes,
        at: datetime,
    ) -> SupportAmount:
        if not caller.master and caller.branch_id != fact.home_branch_id:
            raise Rejected(404, "not_found")
        org = caller.organization_id
        before = self.s.execute(
            text("""SELECT version,amount_won::text AS won,recorded_at
            FROM workforce_current_support_amounts WHERE organization_id=:org AND session_id=:s"""),
            {"org": org, "s": session},
        ).first()
        if (before.version if before else 0) != command.expected_version:
            raise Rejected(409, "conflict")
        if before and before.won == command.amount_won:
            raise Rejected(409, "unchanged_amount")
        if at < max(source_at, before.recorded_at if before else source_at):
            raise Rejected(409, "clock_conflict")
        version = command.expected_version + 1
        row = self.s.scalar(
            text("""INSERT INTO workforce_support_amount_versions
            (organization_id,session_id,version,operation_id,trainer_id,month,performed_branch,
             actor_id,actor_role,actor_branch,home_branch,requested_version,prior_version,prior_at,
             amount_won,reason,request_digest,recorded_at,source_at)
            VALUES(:org,:s,:v,:op,:trainer,:month,:branch,:actor,:role,:context,:home,:expected,
                   :prior,:prior_at,CAST(:won AS numeric),:reason,:digest,:at,:source_at)
            ON CONFLICT DO NOTHING RETURNING version"""),
            {
                "org": org,
                "s": session,
                "v": version,
                "op": command.operation_id,
                "trainer": fact.trainer_id,
                "month": month,
                "branch": branch,
                "actor": caller.account_id,
                "role": "MASTER" if caller.master else "BRANCH_ADMIN",
                "context": None if caller.master else caller.branch_id,
                "home": fact.home_branch_id,
                "expected": command.expected_version,
                "prior": before.version if before else None,
                "prior_at": before.recorded_at if before else None,
                "won": command.amount_won,
                "reason": command.reason,
                "digest": digest,
                "at": at,
                "source_at": source_at,
            },
        )
        if row is None:
            raise Rejected(409, "conflict")
        return SupportAmount(
            session,
            command.operation_id,
            version,
            command.amount_won,
            caller.account_id,
            at.astimezone(SEOUL),
        )

    def history(
        self, org: UUID, session: UUID, offset: int, limit: int
    ) -> tuple[SupportAmountHistory, ...]:
        rows = self.s.execute(
            text("""SELECT r.version,p.amount_won::text,r.amount_won::text,
          r.actor_id,r.actor_role,r.home_branch,r.reason,r.recorded_at
          FROM workforce_support_amount_versions r LEFT JOIN workforce_support_amount_versions p
            ON (p.organization_id,p.session_id,p.version)=
               (r.organization_id,r.session_id,r.prior_version)
          WHERE r.organization_id=:org AND r.session_id=:s ORDER BY r.version DESC
          LIMIT :n OFFSET :off"""),
            {"org": org, "s": session, "n": limit, "off": offset},
        )
        return tuple(
            SupportAmountHistory(
                r.version,
                r[1],
                r[2],
                r.actor_id,
                r.actor_role,
                r.home_branch,
                r.reason,
                r.recorded_at.astimezone(SEOUL),
            )
            for r in rows
        )

    def void(self, org: UUID, session: UUID, cancellation: UUID, at: datetime) -> None:
        # The caller holds the original PT row and Trainer/month lock; this link inherits
        # the immutable cancellation reason, actor and the original amount version.
        last = self.s.scalar(
            text("""SELECT recorded_at FROM workforce_current_support_amounts
            WHERE organization_id=:org AND session_id=:s"""),
            {"org": org, "s": session},
        )
        if last is None:
            return
        if at < last:
            raise Rejected(409, "clock_conflict")
        self.s.execute(
            text("""INSERT INTO workforce_support_amount_voids
           (organization_id,session_id,version,recorded_at,cancellation_id,cancelled_at)
           SELECT organization_id,session_id,version,recorded_at,:op,:at
           FROM workforce_current_support_amounts WHERE organization_id=:org AND session_id=:s"""),
            {"op": cancellation, "at": at, "org": org, "s": session},
        )
