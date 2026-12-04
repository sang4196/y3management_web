"""Current Member Home authority, separate from Issued Branch/Operator issuance scope."""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime
from uuid import UUID

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.pt_operations.assignment_repository import AssignmentRepository
from y3management.pt_operations.public import (
    AssignmentCommand,
    AssignmentContext,
    AssignmentEvent,
    AssignmentPass,
    AssignmentPassPage,
    AssignmentResult,
)


def assignment_role(caller: Caller, home: UUID | None = None) -> tuple[str, UUID | None]:
    if caller.master:
        return "MASTER", None
    if caller.branch_id is not None and (home is None or caller.branch_id == home):
        return "BRANCH_ADMIN", caller.branch_id
    raise Rejected(403 if home is None else 404, "forbidden" if home is None else "not_found")


def fingerprint(caller: Caller, c: AssignmentCommand) -> bytes:
    if any(
        not isinstance(v, UUID) for v in [c.operation_id, c.member_id, c.pass_id, c.trainer_id]
    ) or any(
        type(v) is not int or not 1 <= v <= 9223372036854775807
        for v in [
            c.expected_assignment_version,
            c.expected_member_version,
            c.expected_trainer_version,
        ]
    ):
        raise Rejected(422, "invalid_request")
    return hashlib.sha256(
        json.dumps(
            {
                **asdict(c),
                "actor_id": caller.account_id,
                "organization_id": caller.organization_id,
                "canonical_version": 1,
            },
            default=str,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).digest()


class Assignments:
    def __init__(self, repository: AssignmentRepository) -> None:
        self.repo = repository

    def trainer_member_ids(self, org: UUID, trainer: UUID, exclude_zero: bool) -> tuple[UUID, ...]:
        return self.repo.trainer_member_ids(org, trainer, exclude_zero)

    def trainer_can_view_member(self, org: UUID, trainer: UUID, member: UUID) -> bool:
        return self.repo.trainer_can_view_member(org, trainer, member)

    def initialize(self, org: UUID, ident: UUID) -> None:
        self.repo.initialize(org, ident)

    def operation_member(self, caller: Caller, ident: UUID) -> UUID | None:
        assignment_role(caller)
        row = self.repo.operation_owner(caller.organization_id, ident)
        if row is None:
            return None
        if row[1] != caller.account_id:
            raise Rejected(404, "not_found")
        return row[0]

    def get(self, caller: Caller, context: AssignmentContext, ident: UUID) -> AssignmentPass:
        assignment_role(caller, context.home_branch_id)
        if self.repo.member(caller.organization_id, ident) != context.member_id:
            raise Rejected(404, "not_found")
        result = self.repo.get(caller.organization_id, ident)
        return result

    def list(
        self, caller: Caller, context: AssignmentContext, offset: int, limit: int
    ) -> AssignmentPassPage:
        assignment_role(caller, context.home_branch_id)
        if offset < 0 or not 1 <= limit <= 100:
            raise Rejected(422, "invalid_request")
        return self.repo.list(caller.organization_id, context, offset, limit)

    def operation(
        self, caller: Caller, context: AssignmentContext, ident: UUID
    ) -> AssignmentResult:
        assignment_role(caller, context.home_branch_id)
        row = self.repo.operation(caller.organization_id, ident)
        if (
            row is None
            or row[1] != caller.account_id
            or row[0].current_assignment.member_id != context.member_id
        ):
            raise Rejected(404, "not_found")
        return row[0]

    def replay(
        self, caller: Caller, context: AssignmentContext, command: AssignmentCommand
    ) -> AssignmentResult | None:
        digest = fingerprint(caller, command)
        row = self.repo.operation(caller.organization_id, command.operation_id)
        if row is None:
            return None
        result = self.operation(caller, context, command.operation_id)
        if row[2] != digest:
            raise Rejected(409, "operation_conflict")
        return result

    def change(
        self, caller: Caller, context: AssignmentContext, c: AssignmentCommand, trainer_version: int
    ) -> tuple[AssignmentResult, AssignmentEvent | None]:
        digest = fingerprint(caller, c)
        before = self.get(caller, context, c.pass_id).assignment
        if (
            c.member_id != context.member_id
            or c.expected_member_version != context.member_version
            or c.expected_assignment_version != before.version
            or c.expected_trainer_version != trainer_version
        ):
            raise Rejected(409, "conflict")
        changed = before.trainer_id != c.trainer_id
        if changed and before.version == 9223372036854775807:
            raise Rejected(409, "version_exhausted")
        role, branch = assignment_role(caller, context.home_branch_id)
        return self.repo.prepare(caller, context, c, before, role, branch, changed, digest)

    def confirm(self, caller: Caller, context: AssignmentContext, result: AssignmentResult) -> None:
        if self.operation(caller, context, result.operation_id) != result:
            raise Rejected(409, "conflict")

    def seal(self, caller: Caller, result: AssignmentResult, clock: datetime) -> AssignmentResult:
        return self.repo.seal(caller.organization_id, result, clock)
