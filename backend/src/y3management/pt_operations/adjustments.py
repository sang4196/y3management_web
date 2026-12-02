"""Signed canonical decimal quantities; precision is not limited by bigint/JSON numbers."""

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, replace
from datetime import datetime
from uuid import UUID

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.pt_operations.adjustment_repository import AdjustmentRepository
from y3management.pt_operations.pass_states import state_role
from y3management.pt_operations.public import (
    AdjustmentCommand,
    AdjustmentEvent,
    AdjustmentResult,
    PassState,
)


def canonical_delta(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[+-]?[0-9]+", value) is None:
        raise Rejected(422, "invalid_request")
    digits = value.lstrip("+-").lstrip("0") or "0"
    return ("-" if value.startswith("-") and digits != "0" else "") + digits


def canonical(c: AdjustmentCommand) -> AdjustmentCommand:
    if (
        not isinstance(c.operation_id, UUID)
        or not isinstance(c.pass_id, UUID)
        or any(
            type(v) is not int or not 1 <= v <= 9223372036854775807
            for v in [c.expected_balance_version, c.expected_state_version]
        )
        or not isinstance(c.reason, str)
        or not c.reason.strip()
        or len(c.reason.strip()) > 200
        or any(unicodedata.category(x) in {"Cc", "Cs"} for x in c.reason)
    ):
        raise Rejected(422, "invalid_request")
    return replace(c, delta=canonical_delta(c.delta), reason=c.reason.strip())


def fingerprint(caller: Caller, c: AdjustmentCommand) -> bytes:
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


class Adjustments:
    def __init__(self, repository: AdjustmentRepository) -> None:
        self.repo = repository

    def initialize(self, org: UUID, ident: UUID) -> None:
        self.repo.initialize(org, ident)

    def operation(self, caller: Caller, ident: UUID) -> AdjustmentResult:
        state_role(caller)
        row = self.repo.operation(caller.organization_id, ident)
        if row is None or row[1] != caller.account_id:
            raise Rejected(404, "not_found")
        state_role(caller, row[0].current_state.issued_branch_id)
        return row[0]

    def replay(self, caller: Caller, command: AdjustmentCommand) -> AdjustmentResult | None:
        state_role(caller)
        c = canonical(command)
        row = self.repo.operation(caller.organization_id, c.operation_id)
        if row is None:
            return None
        result = self.operation(caller, c.operation_id)
        if row[2] != fingerprint(caller, c):
            raise Rejected(409, "operation_conflict")
        return result

    def change(
        self, caller: Caller, command: AdjustmentCommand, state: PassState
    ) -> tuple[AdjustmentResult, AdjustmentEvent | None]:
        c = canonical(command)
        role, branch = state_role(caller, state.issued_branch_id)
        if (
            state.pass_id != c.pass_id
            or state.version != c.expected_state_version
            or state.balance_version != c.expected_balance_version
        ):
            raise Rejected(409, "conflict")
        changed = c.delta != "0"
        if changed and state.balance_version == 9223372036854775807:
            raise Rejected(409, "version_exhausted")
        return self.repo.prepare(caller, c, state, role, branch, changed, fingerprint(caller, c))

    def confirm(self, caller: Caller, result: AdjustmentResult) -> None:
        if self.operation(caller, result.operation_id) != result:
            raise Rejected(409, "conflict")

    def seal(self, caller: Caller, result: AdjustmentResult, clock: datetime) -> AdjustmentResult:
        return self.repo.seal(caller.organization_id, result, clock)
