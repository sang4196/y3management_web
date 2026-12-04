"""Assignment history never rewrites initial Trainer, quantity, expiration or issued facts."""

from dataclasses import replace
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.pt_operations.pass_state_repository import StateRepository
from y3management.pt_operations.public import (
    AssignmentCommand,
    AssignmentContext,
    AssignmentEvent,
    AssignmentPass,
    AssignmentPassPage,
    AssignmentResult,
    AssignmentSnapshot,
)

TRAINER_MEMBER_RELATIONS = """
    SELECT p.member_id FROM pt_passes p
    JOIN pt_pass_assignment_heads h ON (h.organization_id,h.pass_id)=(p.organization_id,p.id)
    JOIN pt_pass_assignment_versions a ON (a.organization_id,a.pass_id,a.version)=
      (h.organization_id,h.pass_id,h.current_version)
    WHERE p.organization_id=:o AND a.trainer_id=:t
    UNION
    SELECT h.member_id FROM pt_member_support_heads h
    JOIN pt_member_support_versions s ON (s.organization_id,s.member_id,s.trainer_id,s.version)=
      (h.organization_id,h.member_id,h.trainer_id,h.current_version)
    WHERE h.organization_id=:o AND h.trainer_id=:t AND s.granted
"""


class AssignmentRepository:
    def __init__(self, session: Session) -> None:
        self.s = session
        self.states = StateRepository(session)

    def trainer_member_ids(self, org: UUID, trainer: UUID, exclude_zero: bool) -> tuple[UUID, ...]:
        args = {"o": org, "t": trainer}
        if not exclude_zero:
            return tuple(self.s.scalars(text(TRAINER_MEMBER_RELATIONS), args))

        rows = self.s.execute(
            text(f"""WITH trainer_members AS ({TRAINER_MEMBER_RELATIONS})
              SELECT m.member_id, bool_or(b.remaining>0) AS has_remaining,
                count(p.id)=count(b.pass_id) AS complete
              FROM trainer_members m
              LEFT JOIN pt_passes p ON p.organization_id=:o AND p.member_id=m.member_id
              LEFT JOIN pt_pass_balance_heads h
                ON (h.organization_id,h.pass_id)=(p.organization_id,p.id)
              LEFT JOIN pt_pass_balance_versions b ON (b.organization_id,b.pass_id,b.version)=
                (h.organization_id,h.pass_id,h.current_version)
              GROUP BY m.member_id"""),
            args,
        ).all()
        if any(not row.complete for row in rows):
            raise Rejected(503, "unavailable")
        return tuple(row.member_id for row in rows if row.has_remaining)

    def trainer_can_view_member(self, org: UUID, trainer: UUID, member: UUID) -> bool:
        return bool(
            self.s.scalar(
                text(f"""SELECT EXISTS(
                  SELECT 1 FROM ({TRAINER_MEMBER_RELATIONS}) m WHERE m.member_id=:m
                )"""),
                {"o": org, "t": trainer, "m": member},
            )
        )

    def initialize(self, org: UUID, ident: UUID) -> None:
        self.s.execute(
            text("""INSERT INTO pt_pass_assignment_versions(organization_id,pass_id,version,
          trainer_id,target_trainer_version,kind,recorded_at,origin_trainer,origin_trainer_version,origin_issued_at)
          SELECT
          organization_id,id,1,trainer_id,trainer_version,'issued',issued_at,trainer_id,trainer_version,issued_at
          FROM pt_passes WHERE organization_id=:o AND id=:i"""),
            {"o": org, "i": ident},
        )
        self.s.execute(
            text(
                "INSERT INTO pt_pass_assignment_heads(organization_id,pass_id,current_version) "
                "VALUES(:o,:i,1)"
            ),
            {"o": org, "i": ident},
        )

    def version(self, org: UUID, ident: UUID, version: int) -> AssignmentSnapshot:
        r = self.s.execute(
            text("""SELECT p.id,p.member_id,v.trainer_id,v.version,v.recorded_at
          FROM pt_pass_assignment_versions v JOIN pt_passes p ON
          (p.organization_id,p.id)=(v.organization_id,v.pass_id)
          WHERE v.organization_id=:o AND v.pass_id=:i AND v.version=:v"""),
            {"o": org, "i": ident, "v": version},
        ).one()
        return AssignmentSnapshot(*r)

    def current(self, org: UUID, ident: UUID) -> AssignmentSnapshot:
        version = self.s.execute(
            text(
                "SELECT current_version FROM pt_pass_assignment_heads WHERE organization_id=:o AND "
                "pass_id=:i FOR UPDATE"
            ),
            {"o": org, "i": ident},
        ).scalar_one_or_none()
        if version is None:
            raise Rejected(404, "not_found")
        return self.version(org, ident, version)

    def member(self, org: UUID, ident: UUID) -> UUID:
        value = self.s.execute(
            text("SELECT member_id FROM pt_passes WHERE organization_id=:o AND id=:i"),
            {"o": org, "i": ident},
        ).scalar_one_or_none()
        if value is None:
            raise Rejected(404, "not_found")
        return UUID(str(value))

    def get(self, org: UUID, ident: UUID) -> AssignmentPass:
        assignment = self.current(org, ident)
        state = self.states.get(org, ident)
        return AssignmentPass(
            assignment, state.product_name, state.remaining_sessions, state.manual_expired
        )

    def list(
        self, org: UUID, context: AssignmentContext, offset: int, limit: int
    ) -> AssignmentPassPage:
        args = {"o": org, "m": context.member_id, "off": offset, "lim": limit}
        base = "FROM pt_passes WHERE organization_id=:o AND member_id=:m"
        total = int(self.s.execute(text("SELECT count(*) " + base), args).scalar_one())
        ids = self.s.execute(
            text("SELECT id " + base + " ORDER BY issued_at,id OFFSET :off LIMIT :lim"), args
        ).scalars()
        return AssignmentPassPage(
            tuple(self.get(org, i) for i in ids), total, context.member_version
        )

    def operation_owner(self, org: UUID, ident: UUID) -> tuple[UUID, UUID] | None:
        row = self.s.execute(
            text(
                "SELECT member_id,actor_id FROM pt_pass_assignment_operations WHERE "
                "organization_id=:o"
                " AND operation_id=:i"
            ),
            {"o": org, "i": ident},
        ).first()
        return (row[0], row[1]) if row else None

    def operation(self, org: UUID, ident: UUID) -> tuple[AssignmentResult, UUID, bytes] | None:
        r = (
            self.s.execute(
                text(
                    "SELECT * FROM pt_pass_assignment_operations WHERE organization_id=:o AND "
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
            AssignmentResult(
                ident,
                r["changed"],
                self.version(org, r["pass_id"], r["after_version"]),
                self.current(org, r["pass_id"]),
            ),
            r["actor_id"],
            bytes(r["fingerprint"]),
        )

    def prepare(
        self,
        caller: Caller,
        context: AssignmentContext,
        c: AssignmentCommand,
        before: AssignmentSnapshot,
        role: str,
        branch: UUID | None,
        changed: bool,
        digest: bytes,
    ) -> tuple[AssignmentResult, AssignmentEvent | None]:
        clock = self.s.execute(text("SELECT clock_timestamp()")).scalar_one()
        if clock < before.recorded_at:
            raise Rejected(409, "clock_conflict")
        args = {
            "o": caller.organization_id,
            "i": c.pass_id,
            "m": c.member_id,
            "op": c.operation_id,
            "actor": caller.account_id,
            "role": role,
            "branch": branch,
            "home": context.home_branch_id,
            "mv": context.member_version,
            "bv": before.version,
            "av": before.version + int(changed),
            "b": before.trainer_id,
            "a": c.trainer_id,
            "tv": c.expected_trainer_version,
            "bt": before.recorded_at,
            "at": clock if changed else before.recorded_at,
            "t": clock,
            "changed": changed,
            "digest": digest,
        }
        if changed:
            self.s.execute(
                text("""INSERT INTO pt_pass_assignment_versions(organization_id,pass_id,version,
              trainer_id,target_trainer_version,kind,source_operation_id,before_version,before_trainer,before_recorded_at,
              recorded_at) VALUES(:o,:i,:av,:a,:tv,'assign',:op,:bv,:b,:bt,:at)"""),
                args,
            )
            self.s.execute(
                text(
                    "UPDATE pt_pass_assignment_heads SET current_version=:av WHERE "
                    "organization_id=:o AND "
                    "pass_id=:i"
                ),
                args,
            )
        self.s.execute(
            text("""INSERT INTO pt_pass_assignment_operations(organization_id,operation_id,pass_id,
          member_id,member_version,management_home,actor_id,actor_role,actor_branch,before_version,after_version,
          before_trainer,after_trainer,target_trainer_version,before_recorded_at,after_recorded_at,recorded_at,changed,fingerprint)
          VALUES(:o,:op,:i,:m,:mv,:home,:actor,:role,:branch,:bv,:av,:b,:a,:tv,:bt,:at,:t,:changed,:digest)"""),
            args,
        )
        current = self.current(caller.organization_id, c.pass_id)
        result = AssignmentResult(c.operation_id, changed, current, current)
        event = AssignmentEvent(
            caller.organization_id,
            c.operation_id,
            c.pass_id,
            c.member_id,
            context.member_version,
            context.home_branch_id,
            caller.account_id,
            role,
            branch,
            before.version,
            current.version,
            before.trainer_id,
            c.trainer_id,
            c.expected_trainer_version,
            before.recorded_at,
            clock,
        )
        return result, event if changed else None

    def seal(self, org: UUID, result: AssignmentResult, clock: datetime) -> AssignmentResult:
        args = {
            "o": org,
            "op": result.operation_id,
            "i": result.committed_assignment.pass_id,
            "v": result.committed_assignment.version,
            "t": clock,
        }
        if result.changed:
            before = self.s.execute(
                text(
                    "SELECT before_recorded_at FROM pt_pass_assignment_operations WHERE "
                    "organization_id=:o"
                    " AND operation_id=:op"
                ),
                args,
            ).scalar_one()
            if clock < before:
                raise Rejected(409, "clock_conflict")
            self.s.execute(
                text(
                    "UPDATE pt_pass_assignment_versions SET recorded_at=:t WHERE "
                    "organization_id=:o AND "
                    "pass_id=:i AND version=:v"
                ),
                args,
            )
            self.s.execute(
                text(
                    "UPDATE pt_pass_assignment_operations SET "
                    "recorded_at=:t,after_recorded_at=:t,validated_at=:t WHERE organization_id=:o "
                    "AND "
                    "operation_id=:op"
                ),
                args,
            )
            current = replace(result.committed_assignment, recorded_at=clock)
            return replace(result, committed_assignment=current, current_assignment=current)
        self.s.execute(
            text(
                "UPDATE pt_pass_assignment_operations SET validated_at=:t WHERE organization_id=:o"
                " AND"
                " operation_id=:op"
            ),
            args,
        )
        return result
