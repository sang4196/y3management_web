"""Admin current Member Home permission; business activity is not IAM login eligibility."""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime
from uuid import UUID

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.pt_operations.assignments import assignment_role
from y3management.pt_operations.public import (
    SupportCommand,
    SupportContext,
    SupportEvent,
    SupportResult,
    SupportSnapshot,
)
from y3management.pt_operations.support_repository import SupportRepository


def fingerprint(caller: Caller, c: SupportCommand) -> bytes:
    if (
        any(not isinstance(v, UUID) for v in [c.operation_id, c.member_id, c.trainer_id])
        or type(c.desired_granted) is not bool
        or type(c.expected_support_version) is not int
        or not 0 <= c.expected_support_version <= 9223372036854775807
        or type(c.expected_member_version) is not int
        or not 1 <= c.expected_member_version <= 9223372036854775807
    ):
        raise Rejected(422, "invalid_request")
    if c.expected_trainer_version is not None and (
        type(c.expected_trainer_version) is not int
        or not 1 <= c.expected_trainer_version <= 9223372036854775807
    ):
        raise Rejected(422, "invalid_request")
    if c.desired_granted and c.expected_trainer_version is None:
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


class Supports:
    def __init__(self, repository: SupportRepository) -> None:
        self.repo = repository

    def operation_member(self, caller: Caller, ident: UUID) -> UUID | None:
        assignment_role(caller)
        row = self.repo.operation_owner(caller.organization_id, ident)
        if row is None:
            return None
        if row[1] != caller.account_id:
            raise Rejected(404, "not_found")
        return row[0]

    def get(self, caller: Caller, context: SupportContext, trainer: UUID) -> SupportSnapshot:
        assignment_role(caller, context.home_branch_id)
        return self.repo.current(caller.organization_id, context.member_id, trainer)

    def list(
        self, caller: Caller, context: SupportContext, offset: int, limit: int
    ) -> tuple[tuple[SupportSnapshot, ...], int]:
        assignment_role(caller, context.home_branch_id)
        if offset < 0 or not 1 <= limit <= 100:
            raise Rejected(422, "invalid_request")
        return self.repo.list(caller.organization_id, context.member_id, offset, limit)

    def operation(self, caller: Caller, context: SupportContext, ident: UUID) -> SupportResult:
        assignment_role(caller, context.home_branch_id)
        row = self.repo.operation(caller.organization_id, ident)
        if (
            row is None
            or row[1] != caller.account_id
            or row[0].current_support.member_id != context.member_id
        ):
            raise Rejected(404, "not_found")
        return row[0]

    def replay(
        self, caller: Caller, context: SupportContext, c: SupportCommand
    ) -> SupportResult | None:
        digest = fingerprint(caller, c)
        row = self.repo.operation(caller.organization_id, c.operation_id)
        if row is None:
            return None
        result = self.operation(caller, context, c.operation_id)
        if row[2] != digest:
            raise Rejected(409, "operation_conflict")
        return result

    def change(
        self, caller: Caller, context: SupportContext, c: SupportCommand, trainer_version: int
    ) -> tuple[SupportResult, SupportEvent | None]:
        digest = fingerprint(caller, c)
        before = self.get(caller, context, c.trainer_id)
        if (
            c.member_id != context.member_id
            or c.expected_member_version != context.member_version
            or c.expected_support_version != before.version
            or (
                c.expected_trainer_version is not None
                and c.expected_trainer_version != trainer_version
            )
        ):
            raise Rejected(409, "conflict")
        if not c.desired_granted and before.version == 0:
            raise Rejected(404, "not_found")
        changed = before.granted != c.desired_granted
        if changed and before.version == 9223372036854775807:
            raise Rejected(409, "version_exhausted")
        role, branch = assignment_role(caller, context.home_branch_id)
        return self.repo.prepare(caller, context, c, before, role, branch, changed, digest)

    def confirm(self, caller: Caller, context: SupportContext, result: SupportResult) -> None:
        if self.operation(caller, context, result.operation_id) != result:
            raise Rejected(409, "conflict")

    def seal(self, caller: Caller, result: SupportResult, clock: datetime) -> SupportResult:
        return self.repo.seal(caller.organization_id, result, clock)
