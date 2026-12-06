"""PT cancellation, including a compensating entry on the original Pass ledger."""

from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.pt_operations.public import (
    CancellationReceipt,
    CancellationTarget,
    ManagedTraining,
    SupportTraining,
)

SEOUL = ZoneInfo("Asia/Seoul")


class Cancellations:
    def __init__(self, session: Session) -> None:
        self.s = session

    def day(
        self, org: UUID, branch: UUID, day: date, offset: int, limit: int
    ) -> tuple[ManagedTraining, ...]:
        rows = self.s.execute(
            text("""SELECT s.id,s.member_id,s.trainer_id,s.slot_start,s.recorded_at,
            c.session_id IS NOT NULL AS cancelled FROM pt_sessions s
            LEFT JOIN pt_session_cancellations c ON (s.organization_id,s.id)=(c.organization_id,
          c.session_id)
            WHERE s.organization_id=:o AND s.performed_branch=:b
              AND s.slot_start >= (CAST(:d AS date)::timestamp AT TIME ZONE 'Asia/Seoul')
              AND s.slot_start < ((CAST(:d AS date)+1)::timestamp AT TIME ZONE 'Asia/Seoul')
            ORDER BY s.slot_start DESC,s.recorded_at DESC,s.id LIMIT :n OFFSET :start"""),
            {"o": org, "b": branch, "d": day, "n": limit, "start": offset},
        )
        return tuple(
            ManagedTraining(
                r.id,
                r.member_id,
                r.trainer_id,
                r.slot_start.astimezone(SEOUL),
                r.recorded_at.astimezone(SEOUL),
                r.cancelled,
            )
            for r in rows
        )

    def support_for_month(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[SupportTraining, ...]:
        args = {"org": org, "trainer": trainer, "month": month, "off": offset, "limit": limit}
        rows = self.s.execute(
            text("""SELECT id,trainer_id,member_id,month,performed_branch,
          slot_start,recorded_at FROM pt_sessions
          WHERE organization_id=:org AND trainer_id=:trainer AND month=:month AND support_pending
          ORDER BY slot_start DESC,id LIMIT :limit OFFSET :off FOR SHARE"""),
            args,
        ).all()
        # The read of cancellations takes a fresh snapshot after the source locks are acquired.
        ids = [r.id for r in rows]
        cancelled = set(
            self.s.scalars(
                text("""SELECT session_id FROM pt_session_cancellations
            WHERE organization_id=:org AND session_id=ANY(CAST(:ids AS uuid[]))"""),
                {"org": org, "ids": ids},
            )
        )
        return tuple(
            SupportTraining(
                r.id,
                r.trainer_id,
                r.member_id,
                r.month,
                r.performed_branch,
                r.slot_start.astimezone(SEOUL),
                r.recorded_at.astimezone(SEOUL),
                r.id in cancelled,
            )
            for r in rows
        )

    def support_training(self, org: UUID, trainer: UUID, session: UUID) -> SupportTraining:
        args = {"org": org, "trainer": trainer, "id": session}
        row = self.s.execute(
            text("""SELECT id,trainer_id,member_id,month,performed_branch,slot_start,recorded_at
          FROM pt_sessions WHERE organization_id=:org AND trainer_id=:trainer AND id=:id
          AND support_pending FOR UPDATE"""),
            args,
        ).first()
        if row is None:
            raise Rejected(404, "not_found")
        cancelled = bool(
            self.s.scalar(
                text("""SELECT EXISTS(SELECT FROM pt_session_cancellations
          WHERE organization_id=:org AND session_id=:id)"""),
                args,
            )
        )
        return SupportTraining(
            row.id,
            row.trainer_id,
            row.member_id,
            row.month,
            row.performed_branch,
            row.slot_start.astimezone(SEOUL),
            row.recorded_at.astimezone(SEOUL),
            cancelled,
        )

    def target(self, caller: Caller, session: UUID) -> CancellationTarget:
        row = self.s.execute(
            text("""SELECT s.id,s.trainer_id,s.month,s.pass_id,
              s.balance_after_version,s.recorded_at,s.performed_branch,c.session_id IS NOT NULL
            FROM pt_sessions s LEFT JOIN pt_session_cancellations c
              ON (s.organization_id,s.id)=(c.organization_id,c.session_id)
            WHERE s.organization_id=:o AND s.id=:i AND (:master OR s.performed_branch=:b)
            FOR UPDATE OF s"""),
            {
                "o": caller.organization_id,
                "i": session,
                "master": caller.master,
                "b": caller.branch_id,
            },
        ).first()
        if row is None:
            raise Rejected(404, "not_found")
        return CancellationTarget(*row)

    def receipt(
        self, caller: Caller, operation: UUID, target: UUID | None = None, reason: str | None = None
    ) -> CancellationReceipt | None:
        row = self.s.execute(
            text("""SELECT operation_id,session_id,performed_branch,cancelled_at,reason
            FROM pt_session_cancellations WHERE organization_id=:o AND operation_id=:op
              AND actor_id=:a AND (:master OR performed_branch=:b)"""),
            {
                "o": caller.organization_id,
                "op": operation,
                "a": caller.account_id,
                "master": caller.master,
                "b": caller.branch_id,
            },
        ).first()
        if row is None:
            return None
        if target is not None and (target != row.session_id or reason != row.reason):
            raise Rejected(409, "operation_conflict")
        return CancellationReceipt(
            row.operation_id,
            row.session_id,
            row.performed_branch,
            row.cancelled_at.astimezone(SEOUL),
        )

    def lock_pass(self, org: UUID, pass_id: UUID) -> None:
        self.s.execute(
            text("""SELECT s.pass_id FROM pt_pass_state_heads s
            JOIN pt_pass_balance_heads b USING(organization_id,pass_id)
            WHERE s.organization_id=:org AND s.pass_id=:pass FOR UPDATE OF s,b"""),
            {"org": org, "pass": pass_id},
        ).one()

    def cancel(
        self, caller: Caller, target: CancellationTarget, operation: UUID, reason: str, at: datetime
    ) -> CancellationReceipt:
        args = {
            "o": caller.organization_id,
            "i": target.session_id,
            "op": operation,
            "a": caller.account_id,
            "role": "MASTER" if caller.master else "BRANCH_ADMIN",
            "context": None if caller.master else caller.branch_id,
            "branch": target.performed_branch,
            "pass": target.pass_id,
            "consumed": target.consumed_version,
            "original": target.recorded_at,
            "at": at,
            "reason": reason,
        }
        head = self.s.execute(
            text("""SELECT b.version,b.recorded_at AS balance_at,v.recorded_at AS state_at
            FROM pt_pass_balance_heads h JOIN pt_pass_balance_versions b
              ON (b.organization_id,b.pass_id,b.version)=(h.organization_id,h.pass_id,
          h.current_version)
            JOIN pt_pass_state_heads s ON (s.organization_id,s.pass_id)=(h.organization_id,
          h.pass_id)
            JOIN pt_pass_state_versions v ON (v.organization_id,v.pass_id,v.version)=
              (s.organization_id,s.pass_id,s.current_version)
            WHERE h.organization_id=:o AND h.pass_id=:pass FOR UPDATE OF h,s"""),
            args,
        ).one()
        if at < max(target.recorded_at, head.balance_at, head.state_at):
            raise Rejected(409, "clock_conflict")
        if head.version >= 2**63 - 1:
            raise Rejected(409, "version_exhausted")
        args.update(before=head.version, after=head.version + 1)
        saved = self.s.scalar(
            text("""INSERT INTO pt_session_cancellations(organization_id,operation_id,session_id,
            actor_id,actor_role,actor_branch,performed_branch,pass_id,consume_version,
          restore_version,
            recorded_at,cancelled_at,reason)
            VALUES(:o,:op,:i,:a,:role,:context,:branch,:pass,:consumed,:after,:original,:at,:reason)
            ON CONFLICT DO NOTHING RETURNING operation_id"""),
            args,
        )
        if saved is None:
            raise Rejected(409, "conflict")
        self.s.execute(
            text("""INSERT INTO pt_pass_balance_versions
            (organization_id,pass_id,version,remaining,remaining_hash,kind,source_cancellation_id,
             before_version,before_remaining,before_hash,delta,delta_hash,before_recorded_at,
             state_version,manual_expired,state_recorded_at,recorded_at)
            SELECT b.organization_id,b.pass_id,:after,b.remaining+1,
             sha256(convert_to(trunc(b.remaining+1)::text,'UTF8')),'restore',:op,
             b.version,b.remaining,b.remaining_hash,1,sha256(convert_to('1','UTF8')),b.recorded_at,
             v.version,v.manual_expired,v.recorded_at,:at FROM pt_pass_balance_versions b
            JOIN pt_pass_state_heads s ON (s.organization_id,s.pass_id)=(b.organization_id,
          b.pass_id)
            JOIN pt_pass_state_versions v ON (v.organization_id,v.pass_id,v.version)=
              (s.organization_id,s.pass_id,s.current_version)
            WHERE b.organization_id=:o AND b.pass_id=:pass AND b.version=:before"""),
            args,
        )
        changed = self.s.scalar(
            text("""UPDATE pt_pass_balance_heads SET current_version=:after
            WHERE organization_id=:o AND pass_id=:pass AND current_version=:before
          RETURNING current_version"""),
            args,
        )
        if changed is None:
            raise Rejected(409, "conflict")
        return CancellationReceipt(
            operation, target.session_id, target.performed_branch, at.astimezone(SEOUL)
        )
