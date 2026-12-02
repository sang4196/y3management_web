"""Only support heads/history/receipts; no Pass, name, phone or IAM mutation."""

from dataclasses import replace
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.pt_operations.public import (
    SupportCommand,
    SupportContext,
    SupportEvent,
    SupportResult,
    SupportSnapshot,
)


class SupportRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def version(self, org: UUID, member: UUID, trainer: UUID, version: int) -> SupportSnapshot:
        r = self.s.execute(
            text(
                "SELECT member_id,trainer_id,version,granted,recorded_at FROM "
                "pt_member_support_versions WHERE organization_id=:o AND member_id=:m AND "
                "trainer_id=:t AND version=:v"
            ),
            {"o": org, "m": member, "t": trainer, "v": version},
        ).one()
        return SupportSnapshot(*r)

    def current(self, org: UUID, member: UUID, trainer: UUID) -> SupportSnapshot:
        v = self.s.execute(
            text(
                "SELECT current_version FROM pt_member_support_heads WHERE "
                "organization_id=:o AND member_id=:m AND trainer_id=:t FOR UPDATE"
            ),
            {"o": org, "m": member, "t": trainer},
        ).scalar_one_or_none()
        return (
            SupportSnapshot(member, trainer, 0, False, None)
            if v is None
            else self.version(org, member, trainer, v)
        )

    def list(
        self, org: UUID, member: UUID, offset: int, limit: int
    ) -> tuple[tuple[SupportSnapshot, ...], int]:
        args = {"o": org, "m": member, "off": offset, "lim": limit}
        total = self.s.execute(
            text(
                "SELECT count(*) FROM pt_member_support_heads WHERE organization_id=:o AND "
                "member_id=:m"
            ),
            args,
        ).scalar_one()
        trainers = self.s.execute(
            text(
                "SELECT trainer_id FROM pt_member_support_heads WHERE organization_id=:o AND "
                "member_id=:m ORDER BY trainer_id OFFSET :off LIMIT :lim"
            ),
            args,
        ).scalars()
        return tuple(self.current(org, member, t) for t in trainers), int(total)

    def operation_owner(self, org: UUID, ident: UUID) -> tuple[UUID, UUID] | None:
        r = self.s.execute(
            text(
                "SELECT member_id,actor_id FROM pt_member_support_operations WHERE "
                "organization_id=:o AND operation_id=:i"
            ),
            {"o": org, "i": ident},
        ).first()
        return (r[0], r[1]) if r else None

    def operation(self, org: UUID, ident: UUID) -> tuple[SupportResult, UUID, bytes] | None:
        r = (
            self.s.execute(
                text(
                    "SELECT * FROM pt_member_support_operations WHERE organization_id=:o AND "
                    "operation_id=:i"
                ),
                {"o": org, "i": ident},
            )
            .mappings()
            .first()
        )
        if r is None:
            return None
        return (
            SupportResult(
                ident,
                r["changed"],
                self.version(org, r["member_id"], r["trainer_id"], r["after_version"]),
                self.current(org, r["member_id"], r["trainer_id"]),
            ),
            r["actor_id"],
            bytes(r["fingerprint"]),
        )

    def prepare(
        self,
        caller: Caller,
        context: SupportContext,
        c: SupportCommand,
        before: SupportSnapshot,
        role: str,
        branch: UUID | None,
        changed: bool,
        digest: bytes,
    ) -> tuple[SupportResult, SupportEvent | None]:
        clock = self.s.execute(text("SELECT clock_timestamp()")).scalar_one()
        if before.recorded_at is not None and clock < before.recorded_at:
            raise Rejected(409, "clock_conflict")
        args = {
            "o": caller.organization_id,
            "m": c.member_id,
            "t": c.trainer_id,
            "op": c.operation_id,
            "mv": context.member_version,
            "home": context.home_branch_id,
            "actor": caller.account_id,
            "role": role,
            "branch": branch,
            "bv": before.version,
            "av": before.version + int(changed),
            "bg": before.granted,
            "ag": c.desired_granted,
            "clock": clock,
            "changed": changed,
            "digest": digest,
        }
        # Version0 is an explicit false baseline, never a grant/release event or past permission.
        self.s.execute(
            text(
                "INSERT INTO "
                "pt_member_support_versions(organization_id,member_id,trainer_id,version,granted) "
                "VALUES(:o,:m,:t,0,false) ON CONFLICT DO NOTHING"
            ),
            args,
        )
        self.s.execute(
            text(
                "INSERT INTO "
                "pt_member_support_heads(organization_id,member_id,trainer_id,current_version) "
                "VALUES(:o,:m,:t,0) ON CONFLICT DO NOTHING"
            ),
            args,
        )
        if changed:
            self.s.execute(
                text(
                    "INSERT INTO "
                    "pt_member_support_versions(organization_id,member_id,trainer_id,version,granted,source_operation_id,before_version,before_granted,recorded_at)"
                    " VALUES(:o,:m,:t,:av,:ag,:op,:bv,:bg,:clock)"
                ),
                args,
            )
            self.s.execute(
                text(
                    "UPDATE pt_member_support_heads SET current_version=:av WHERE "
                    "organization_id=:o AND member_id=:m AND trainer_id=:t"
                ),
                args,
            )
        self.s.execute(
            text(
                "INSERT INTO "
                "pt_member_support_operations(organization_id,operation_id,member_id,trainer_id,member_version,management_home,actor_id,actor_role,actor_branch,before_version,after_version,before_granted,after_granted,recorded_at,changed,fingerprint)"
                " "
                "VALUES(:o,:op,:m,:t,:mv,:home,:actor,:role,:branch,:bv,:av,:bg,:ag,:clock,:changed,:digest)"
            ),
            args,
        )
        current = self.current(caller.organization_id, c.member_id, c.trainer_id)
        event = SupportEvent(
            caller.organization_id,
            c.operation_id,
            c.member_id,
            c.trainer_id,
            context.member_version,
            context.home_branch_id,
            caller.account_id,
            role,
            branch,
            before.version,
            current.version,
            before.granted,
            current.granted,
            clock,
        )
        return SupportResult(c.operation_id, changed, current, current), event if changed else None

    def seal(self, org: UUID, result: SupportResult, clock: datetime) -> SupportResult:
        current = result.committed_support
        args = {
            "o": org,
            "op": result.operation_id,
            "m": current.member_id,
            "t": current.trainer_id,
            "v": current.version,
            "clock": clock,
        }
        if result.changed:
            previous = self.version(org, current.member_id, current.trainer_id, current.version - 1)
            if previous.recorded_at is not None and clock < previous.recorded_at:
                raise Rejected(409, "clock_conflict")
            self.s.execute(
                text(
                    "UPDATE pt_member_support_versions SET recorded_at=:clock WHERE "
                    "organization_id=:o AND member_id=:m AND trainer_id=:t AND version=:v"
                ),
                args,
            )
            self.s.execute(
                text(
                    "UPDATE pt_member_support_operations SET "
                    "recorded_at=:clock,validated_at=:clock WHERE organization_id=:o AND "
                    "operation_id=:op"
                ),
                args,
            )
            current = replace(current, recorded_at=clock)
            return replace(result, committed_support=current, current_support=current)
        self.s.execute(
            text(
                "UPDATE pt_member_support_operations SET validated_at=:clock WHERE "
                "organization_id=:o AND operation_id=:op"
            ),
            args,
        )
        return result
