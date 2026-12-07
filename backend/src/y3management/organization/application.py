"""Public Organization use cases enforce caller authority even without HTTP."""

import re
from uuid import UUID

from y3management.contracts import HistoryFact, Rejected
from y3management.iam.public import Caller
from y3management.organization.infrastructure import Organization as Repository
from y3management.organization.public import (
    BRANCH_CONTACT_MAX_LENGTH,
    BRANCH_NAME_MAX_LENGTH,
    MAX_BRANCH_VERSION,
    AssignmentCandidate,
    Branch,
    BranchNameState,
    BranchPage,
    BranchProfile,
    MemberBranchFact,
    ScopedBranchFact,
)

_CONTACT_PATTERNS = (
    re.compile(r"(02|03[123]|04[1-4]|05[1-5]|06[1-4])([0-9]{3,4})([0-9]{4})"),
    re.compile(r"(010)([0-9]{4})([0-9]{4})"),
    re.compile(r"(14[0-9]{2})([0-9]{2})"),
    re.compile(r"(1[568][0-9]{2})([0-9]{4})"),
)


def normalize_branch_contact(contact: str | None) -> str | None:
    if contact is None:
        return None
    if 1 <= len(contact) <= BRANCH_CONTACT_MAX_LENGTH:
        digits = contact.replace("-", "")
        for pattern in _CONTACT_PATTERNS:
            match = pattern.fullmatch(digits)
            if match:
                canonical = "-".join(match.groups())
                if contact in (digits, canonical):
                    return canonical
    raise Rejected(422, "invalid_request")


class Organization:
    def __init__(self, repository: Repository) -> None:
        self._repo = repository

    def create_initial(self, name: str) -> UUID:
        # Installation command only; application holds IAM's exclusive installation gate.
        return self._repo.create_initial(name)

    def _master(self, caller: Caller) -> None:
        if not caller.master:
            raise Rejected(403, "forbidden")

    def _scope(self, caller: Caller) -> UUID | None:
        if not caller.master and caller.branch_id is None:
            raise Rejected(403, "forbidden")
        return None if caller.master else caller.branch_id

    def create_branch(self, caller: Caller, code: str, name: str) -> Branch:
        self._master(caller)
        return self._repo.create_branch(caller.organization_id, code, name)

    def require_branch(self, caller: Caller, branch_id: UUID, *, assignable: bool = False) -> None:
        self._master(caller)
        if assignable:
            self.require_assignable(
                self._repo.lock_scoped_branch(caller.organization_id, branch_id)
            )
        else:
            self._repo.require_branch(caller.organization_id, branch_id)

    def list_branches(self, caller: Caller, offset: int, limit: int) -> BranchPage:
        if offset < 0 or not 1 <= limit <= 100:
            raise Rejected(422, "invalid_request")
        return self._repo.list_branches(caller.organization_id, self._scope(caller), offset, limit)

    def operator_branch(self, caller: Caller, ident: UUID) -> Branch:
        if caller.operator is None or caller.operator.branch_id != ident:
            raise Rejected(404, "not_found")
        return self._repo.get_branch(caller.organization_id, caller.operator.branch_id, ident)

    def get_branch(self, caller: Caller, branch_id: UUID) -> Branch:
        return self._repo.get_branch(caller.organization_id, self._scope(caller), branch_id)

    def _require_scoped_branch(self, caller: Caller, ident: UUID) -> None:
        scope = self._scope(caller)
        if scope is not None and scope != ident:
            raise Rejected(404, "not_found")

    def branch_name(self, caller: Caller, ident: UUID) -> BranchNameState:
        self._require_scoped_branch(caller, ident)
        return self._repo.branch_name(caller.organization_id, ident)

    def rename_branch(
        self, caller: Caller, ident: UUID, expected_version: int, name: str
    ) -> tuple[BranchNameState, BranchNameState]:
        self._require_scoped_branch(caller, ident)
        if (
            not 1 <= expected_version <= MAX_BRANCH_VERSION
            or not 1 <= len(name) <= BRANCH_NAME_MAX_LENGTH
            or "\x00" in name
        ):
            raise Rejected(422, "invalid_request")
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            raise Rejected(422, "invalid_request") from None
        before = self._repo.branch_name(caller.organization_id, ident, lock=True)
        if before.version != expected_version:
            raise Rejected(409, "conflict")
        if before.name == name:
            return before, before
        if before.version == MAX_BRANCH_VERSION:
            raise Rejected(409, "conflict")
        return before, self._repo.rename_branch(caller.organization_id, before, name)

    def historical_branch_names(self, org: UUID, ids: set[UUID]) -> dict[UUID, str]:
        return self._repo.historical_branch_names(org, ids)

    def recording_branches(self, org: UUID) -> tuple[Branch, ...]:
        return self._repo.recording_branches(org)

    def recording_branch(
        self, org: UUID, branch: UUID
    ) -> tuple[ScopedBranchFact, HistoryFact[bool] | None]:
        return self._repo.lock_scoped_branch(org, branch), self._repo.operating_origin(org, branch)

    def branch_profile(self, caller: Caller, ident: UUID) -> BranchProfile:
        self._require_scoped_branch(caller, ident)
        return self._repo.branch_profile(caller.organization_id, ident)

    def set_branch_contact(
        self, caller: Caller, ident: UUID, expected_version: int, contact: str | None
    ) -> tuple[BranchProfile, BranchProfile]:
        self._require_scoped_branch(caller, ident)
        if not 1 <= expected_version <= MAX_BRANCH_VERSION:
            raise Rejected(422, "invalid_request")
        canonical = normalize_branch_contact(contact)
        before = self._repo.branch_profile(caller.organization_id, ident, lock=True)
        if before.version != expected_version:
            raise Rejected(409, "conflict")
        if before.representative_contact == canonical:
            return before, before
        if before.version == MAX_BRANCH_VERSION:
            raise Rejected(409, "conflict")
        return before, self._repo.set_branch_contact(caller.organization_id, before, canonical)

    def set_branch_state(
        self, caller: Caller, ident: UUID, expected_version: int, active: bool
    ) -> tuple[ScopedBranchFact, ScopedBranchFact]:
        self._master(caller)
        if not 1 <= expected_version <= MAX_BRANCH_VERSION:
            raise Rejected(422, "invalid_request")
        before = self._repo.lock_scoped_branch(caller.organization_id, ident, exclusive=True)
        if before.version != expected_version:
            raise Rejected(409, "conflict")
        if before.active == active:
            return before, before
        if before.version == MAX_BRANCH_VERSION:
            raise Rejected(409, "conflict")
        return before, self._repo.set_branch_state(before, active)

    def lock_scoped_branch(self, caller: Caller, ident: UUID) -> ScopedBranchFact:
        self._require_scoped_branch(caller, ident)
        return self._repo.lock_scoped_branch(caller.organization_id, ident)

    def require_assignable(self, fact: ScopedBranchFact) -> None:
        if not fact.active:
            raise Rejected(409, "branch_inactive")

    def confirm_scoped_branch(self, caller: Caller, fact: ScopedBranchFact) -> None:
        if self.lock_scoped_branch(caller, fact.branch_id) != fact:
            raise Rejected(409, "conflict")

    def assignment_candidates(
        self, caller: Caller, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]:
        if offset < 0 or not 1 <= limit <= 100:
            raise Rejected(422, "invalid_request")
        return self._repo.assignment_candidates(
            caller.organization_id, self._scope(caller), offset, limit
        )

    def lock_member_branch(self, caller: Caller, ident: UUID) -> MemberBranchFact:
        if not (caller.master or caller.branch_id or caller.operator):
            raise Rejected(403, "forbidden")
        if not (
            caller.master
            or caller.branch_id == ident
            or (caller.operator and caller.operator.branch_id == ident)
        ):
            raise Rejected(404, "not_found")
        return self._repo.member_branch(caller.organization_id, ident)

    def member_assignment_candidates(
        self, caller: Caller, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]:
        if not (caller.master or caller.branch_id or caller.operator):
            raise Rejected(403, "forbidden")
        if offset < 0 or not 1 <= limit <= 100:
            raise Rejected(422, "invalid_request")
        return self._repo.member_candidates(caller, offset, limit)

    def _member_home_admin(self, caller: Caller, source: UUID) -> None:
        if not caller.master and caller.branch_id != source:
            raise Rejected(404, "not_found")

    def member_home_candidates(
        self, caller: Caller, source: UUID, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]:
        self._member_home_admin(caller, source)
        if offset < 0 or not 1 <= limit <= 100:
            raise Rejected(422, "invalid_request")
        self._repo.member_branch(caller.organization_id, source)
        return self._repo.assignment_candidates(caller.organization_id, None, offset, limit)

    def lock_member_home_pair(
        self, caller: Caller, source: UUID, target: UUID
    ) -> tuple[MemberBranchFact, MemberBranchFact]:
        self._member_home_admin(caller, source)
        facts = {
            ident: self._repo.member_branch(caller.organization_id, ident)
            for ident in sorted({source, target}, key=str)
        }
        return facts[source], facts[target]

    def issue_branches(
        self, caller: Caller, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]:
        return self.member_assignment_candidates(caller, offset, limit)

    def issue_home(self, caller: Caller, issued: UUID, home: UUID) -> MemberBranchFact:
        branch = self.lock_member_branch(caller, issued)
        if not branch.active:
            raise Rejected(409, "branch_inactive")
        return self._repo.member_branch(caller.organization_id, home)
