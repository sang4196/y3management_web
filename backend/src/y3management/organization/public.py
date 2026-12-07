"""Organization facts and scoped read contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from y3management.contracts import HistoryFact
from y3management.iam.public import Caller

BRANCH_NAME_MAX_LENGTH = 128
BRANCH_CONTACT_MAX_LENGTH = 13
MAX_BRANCH_VERSION = (1 << 63) - 1


@dataclass(frozen=True)
class Branch:
    id: UUID
    code: str
    name: str


@dataclass(frozen=True)
class BranchNameState(Branch):
    version: int


@dataclass(frozen=True)
class BranchProfile(BranchNameState):
    representative_contact: str | None = field(repr=False)
    active: bool


@dataclass(frozen=True)
class BranchPage:
    items: tuple[Branch, ...]
    total: int


@dataclass(frozen=True)
class MemberBranchFact:
    organization_id: UUID
    branch_id: UUID
    active: bool
    version: int
    name: str


class OrganizationPort(Protocol):
    def issue_branches(
        self, caller: Caller, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]: ...
    def issue_home(self, caller: Caller, issued: UUID, home: UUID) -> MemberBranchFact: ...

    def member_home_candidates(
        self, caller: Caller, source: UUID, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]: ...
    def lock_member_home_pair(
        self, caller: Caller, source: UUID, target: UUID
    ) -> tuple[MemberBranchFact, MemberBranchFact]: ...

    def lock_member_branch(self, caller: Caller, ident: UUID) -> MemberBranchFact: ...
    def member_assignment_candidates(
        self, caller: Caller, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]: ...

    def lock_scoped_branch(self, caller: Caller, ident: UUID) -> ScopedBranchFact: ...
    def require_assignable(self, fact: ScopedBranchFact) -> None: ...
    def confirm_scoped_branch(self, caller: Caller, fact: ScopedBranchFact) -> None: ...
    def assignment_candidates(
        self, caller: Caller, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]: ...

    def create_initial(self, name: str) -> UUID: ...
    def create_branch(self, caller: Caller, code: str, name: str) -> Branch: ...
    def require_branch(
        self, caller: Caller, branch_id: UUID, *, assignable: bool = False
    ) -> None: ...
    def list_branches(self, caller: Caller, offset: int, limit: int) -> BranchPage: ...
    def operator_branch(self, caller: Caller, ident: UUID) -> Branch: ...

    def get_branch(self, caller: Caller, branch_id: UUID) -> Branch: ...

    def branch_name(self, caller: Caller, ident: UUID) -> BranchNameState: ...

    def branch_profile(self, caller: Caller, ident: UUID) -> BranchProfile: ...
    def historical_branch_names(self, org: UUID, ids: set[UUID]) -> dict[UUID, str]: ...
    def recording_branches(self, org: UUID) -> tuple[Branch, ...]: ...
    def recording_branch(
        self, org: UUID, branch: UUID
    ) -> tuple[ScopedBranchFact, HistoryFact[bool] | None]: ...

    def set_branch_state(
        self, caller: Caller, ident: UUID, expected_version: int, active: bool
    ) -> tuple[ScopedBranchFact, ScopedBranchFact]: ...

    def set_branch_contact(
        self, caller: Caller, ident: UUID, expected_version: int, contact: str | None
    ) -> tuple[BranchProfile, BranchProfile]: ...

    def rename_branch(
        self, caller: Caller, ident: UUID, expected_version: int, name: str
    ) -> tuple[BranchNameState, BranchNameState]: ...


@dataclass(frozen=True)
class ScopedBranchFact:
    organization_id: UUID
    branch_id: UUID
    active: bool
    version: int


@dataclass(frozen=True)
class AssignmentCandidate:
    id: UUID
    code: str
    name: str
    version: int
