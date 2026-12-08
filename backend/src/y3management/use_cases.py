"""Application orchestration: one business commit, with required audit in the same UoW."""

import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID

from y3management.audit.public import (
    BaseHistoryPage,
    BaseScheduleEvent,
    BranchContactChanged,
    BranchNameChanged,
    BranchStateChanged,
    CancelledTraining,
    CompensationEvent,
    CompensationHistoryPage,
    Event,
    InitialCompensationSet,
    MemberEvent,
    MonthlyBaseChanged,
    OperatorAccountEvent,
    OperatorRoleEvent,
    PassAdjusted,
    PassAssigned,
    PassIssued,
    PassStateChanged,
    PasswordEmergencyEvent,
    PerformanceCorrected,
    PerformanceSaved,
    ProductEvent,
    RecordedTraining,
    SettlementConfirmed,
    SupportAmountSaved,
    SupportChanged,
    TrainerHomeEvent,
    TrainerIdentityEvent,
    TrainerRegistered,
    TrainerRoleEvent,
    TrainerStateEvent,
)
from y3management.contracts import CommitPhase, HashAdmissionRejected, Rejected
from y3management.contracts import month as parse_month
from y3management.iam.public import (
    Account,
    AccountRoles,
    Authentication,
    Caller,
    EmergencyRequest,
    EmergencySnapshot,
    EmergencyView,
    HandoffRequest,
    HandoffState,
    IdentityTransition,
    LifecycleAccount,
    OperatingRecoveryAuthority,
    OperatorCandidate,
    OperatorCommand,
    OperatorResult,
    OperatorScope,
    Preparation,
    Reservation,
    ResetState,
    RoleActorSnapshot,
    Setup,
    TrainerAccountState,
    TrainerOperation,
    TrainerRoleCandidate,
    TrainerRoleRequest,
    TrainerRoleResult,
    TrainerRoleState,
)
from y3management.membership.public import (
    IssueMemberPage,
    Member,
    MemberCommand,
    MemberMoveAck,
    MemberPage,
    MemberResult,
    TrainerMember,
    TrainerMemberPage,
)
from y3management.organization.public import (
    AssignmentCandidate,
    Branch,
    BranchNameState,
    BranchPage,
    BranchProfile,
)
from y3management.pt_operations.public import (
    AdjustmentCommand,
    AdjustmentResult,
    AssignmentCommand,
    AssignmentContext,
    AssignmentPass,
    AssignmentPassDetail,
    AssignmentPassPage,
    AssignmentResult,
    CancellationReceipt,
    CatalogCommand,
    CatalogResult,
    IssueCommand,
    IssueResult,
    ManagedTraining,
    PassState,
    PassStateCommand,
    PassStatePage,
    PassStateResult,
    PriorTraining,
    Product,
    ProductPage,
    SeparateTrainingRequired,
    SupportCandidate,
    SupportCandidates,
    SupportCommand,
    SupportContext,
    SupportDetail,
    SupportEntry,
    SupportPage,
    SupportResult,
    SupportSnapshot,
    TrainingCommand,
    TrainingOrderRequired,
    TrainingReceipt,
    TrainingRecord,
)
from y3management.pt_recording import (
    ConfirmedTraining,
    RecordingFacts,
    branch_history,
    choose_training,
    command_digest,
    separate_confirmation,
    session_payment,
    slot_start,
)
from y3management.settlement.closing import SEOUL, closing_review
from y3management.settlement.public import (
    ClosingReview,
    GeneralBase,
    MonthlyBase,
    MonthlyBaseCommand,
    MonthlyBaseEvent,
    MonthlyReview,
    can_specify_monthly_base,
    monthly_review,
)
from y3management.uow import UnitOfWork, Work
from y3management.workforce.public import (
    ActionReceipt,
    BaseCommand,
    BasePage,
    BaseQuery,
    BaseResult,
    BaseSnapshot,
    CompensationRequest,
    CompensationResult,
    CompensationState,
    IssueTrainerPage,
    ManagedSupportClass,
    ManagedTrainer,
    PerformanceAction,
    PerformanceChoiceRequired,
    PerformanceCommand,
    PerformanceDetail,
    PerformanceInterval,
    PerformanceOffer,
    PerformanceReceipt,
    PerformanceState,
    RegisterTrainer,
    RegistrationResult,
    SupportAmount,
    SupportAmountChange,
    SupportAmountHistory,
    TrainerHomeRequest,
    TrainerHomeResult,
    TrainerIdentityFact,
    TrainerPage,
    TrainerStateRequest,
    TrainerStateResult,
)


def normalize_login(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,63}", value):
        raise Rejected(422, "invalid_request")
    return value.lower()


def event(
    action: str,
    caller: Caller,
    target: UUID,
    before: Account | None = None,
    after: Account | None = None,
    branch: Branch | None = None,
) -> Event:
    return Event(
        action,
        caller.organization_id,
        caller.account_id,
        target,
        before_state=before.state if before else None,
        after_state=after.state if after else None,
        before_branch=before.branch_id if before else None,
        after_branch=after.branch_id if after else None,
        actor_role="MASTER" if caller.master else "BRANCH_ADMIN",
        actor_scope="ORGANIZATION" if caller.master else "BRANCH",
        actor_branch=caller.branch_id,
        before_version=before.version if before else None,
        after_version=after.version if after else None,
        branch_code=branch.code if branch else None,
        branch_name=branch.name if branch else None,
        before_login_id=before.login_id if before and action == "login_id_change" else None,
        after_login_id=after.login_id if after and action == "login_id_change" else None,
    )


class Service:
    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow

    def bootstrap(
        self,
        name: str,
        identifier: str,
        password: str,
    ) -> Account:
        identifier = normalize_login(identifier)
        if not name or len(name) > 128:
            raise Rejected(422, "invalid_request")
        with self.uow.open() as w:
            w.iam.prepare_master(identifier, password)
            w.iam.ensure_uninstalled()
            org = w.organization.create_initial(name)
            account = w.iam.bootstrap(org, identifier)
            w.audit.append(
                Event(
                    "bootstrap",
                    org,
                    None,
                    account.id,
                    actor_role="INSTALLER",
                    actor_scope="INSTALLATION",
                    after_state=account.state,
                    after_version=account.version,
                )
            )
            return account

    def csrf(self, auth: str | None, preauth: str | None) -> tuple[str, str | None]:
        if auth:
            try:
                with self.uow.open() as w:
                    a, _ = self._current_principal(w, auth)
                    return a.csrf, None
            except Rejected as error:
                if error.status != 401:
                    raise
        with self.uow.open() as w:
            p: Preparation = w.security.preparation(preauth)
            return p.csrf, p.token

    def login(
        self,
        identifier: str,
        password: str,
        preauth: str | None,
        nonce: str | None,
        auth: str | None,
    ) -> str:
        if auth:
            try:
                with self.uow.open() as w:
                    current, _ = self._current_principal(w, auth)
                    w.iam.csrf(current, nonce)
            except Rejected as error:
                if error.status != 401:
                    raise
            else:
                raise Rejected(409, "logout_required")
        identifier = normalize_login(identifier)
        with self.uow.open() as w:
            preauth_deadline = w.iam.preparation(preauth, nonce)
            w.iam.gc_sessions()
        with self.uow.open(commit_denial=True) as w:
            reservation = w.security.reserve(identifier)
        sid = None
        subject = None
        delivered = False
        try:
            with self.uow.open() as w:
                subject = w.iam.login_subject(identifier)
                if subject is not None and subject.id != reservation.account_id:
                    subject = None
                proof = w.iam.verify_login(identifier, password, reservation)
                if proof is None:
                    raise Rejected(401, "invalid_credentials")
                with self.uow.open() as security:
                    sid = security.security.allocate("session_slot")
                roles = w.iam.lock_login(proof.account_id)
                if roles.admin or roles.operator:
                    fact = None
                elif roles.binding is not None and roles.trainer_granted:
                    w.iam.preparation(preauth, nonce)
                    fact = w.workforce.lock_identity(
                        roles.account.organization_id, roles.binding.trainer_id
                    )
                    if not fact.active:
                        raise Rejected(401, "invalid_credentials")
                else:
                    raise Rejected(401, "invalid_credentials")
                token, account = w.iam.login(proof, sid, preauth, nonce, reservation)
                if roles.operator:
                    self._operator_event(
                        w,
                        "login",
                        roles.operator,
                        account,
                        account,
                        Caller(
                            account.id,
                            account.organization_id,
                            account.branch_id,
                            account.master,
                            roles.operator,
                        ),
                    )
                elif fact is not None:
                    self._identity_audit(w, "login", w.iam.identity_transition(account.id), fact)
                else:
                    caller = Caller(
                        account.id, account.organization_id, account.branch_id, account.master
                    )
                    w.audit.append(event("login", caller, account.id))
                if w.iam.account_roles(account.id) != roles:
                    raise Rejected(401, "invalid_credentials")
                if (
                    fact
                    and w.workforce.lock_identity(account.organization_id, fact.trainer_id) != fact
                ):
                    raise Rejected(401, "invalid_credentials")
                w.iam.confirm_login(proof, reservation, sid)
                assert reservation.lease_until
                w.iam.confirm_preparation(
                    preauth, nonce, deadline=min(reservation.lease_until, preauth_deadline)
                )
            with self.uow.open() as security:
                security.security.finish(reservation, True)
            delivered = True
            return token
        except HashAdmissionRejected:
            self._cancel_login(reservation, sid)
            raise
        except Rejected as error:
            if error.status == 401:
                with self.uow.open() as security:
                    security.security.finish(reservation, False)
                    security.audit.append(
                        Event(
                            "login",
                            subject.organization_id if subject else None,
                            None,
                            subject.id if subject else None,
                            success=False,
                            actor_role="LOGIN_ATTEMPT",
                        )
                    )
            raise
        finally:
            if sid is not None and not delivered:
                assert proof is not None
                # Even COMMIT ACK loss may have persisted the unreturned session.
                # Match the admitted attempt and policy before revoking an undelivered cookie.
                try:
                    with self.uow.open() as cleanup:
                        cleanup.iam.revoke_undelivered_session(
                            sid,
                            attempt_id=reservation.id,
                            account_id=proof.account_id,
                            policy=proof.policy,
                        )
                except Exception:
                    logging.getLogger(__name__).warning("session_revocation_deferred")
                self._release_login_slot(sid)

    def _release_login_slot(self, sid: UUID | None) -> None:
        # Verification may have begun: preserve the reservation for conservative lease handling.
        if sid is not None:
            try:
                with self.uow.open() as w:
                    w.security.release(sid, collect=False)
            except Exception:
                logging.getLogger("y3management").warning("security_cleanup_deferred")

    def _cancel_login(self, reservation: Reservation, sid: UUID | None) -> None:
        try:
            with self.uow.open() as w:
                w.security.cancel(reservation)
                if sid is not None:
                    w.security.release(sid, collect=False)
        except Exception:
            logging.getLogger("y3management").warning("security_cleanup_deferred")

    def me(self, auth: str | None) -> Caller:
        with self.uow.open() as w:
            a, _ = self._current_principal(w, auth)
            return a.caller

    def principal(self, auth: str | None) -> tuple[Caller, TrainerIdentityFact | None]:
        with self.uow.open() as w:
            a, fact = self._current_principal(w, auth)
            return a.caller, fact

    def branches(self, auth: str | None, offset: int, limit: int) -> BranchPage:
        with self.uow.open() as w:
            c = w.iam.authenticate(auth).caller
            if not c.master and c.branch_id is None:
                raise Rejected(403, "forbidden")
            return w.organization.list_branches(c, offset, limit)

    def branch(self, auth: str | None, ident: UUID) -> Branch:
        with self.uow.open() as w:
            c = w.iam.authenticate(auth).caller
            if not c.master and c.branch_id is None:
                raise Rejected(403, "forbidden")
            return w.organization.get_branch(c, ident)

    def create_branch(self, auth: str | None, nonce: str | None, code: str, name: str) -> Branch:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            w.iam.csrf(a, nonce)
            actor_snapshot = w.roles.snapshot(a)
            w.iam.require_master(a.caller)
            b = w.organization.create_branch(a.caller, code, name)
            created = event("branch_create", a.caller, b.id, branch=b)
            w.audit.append(replace(created, after_state="OPERATING_AT_CREATION"))
            w.roles.confirm_actor(actor_snapshot, self_change=False, touch=True)
            return b

    def branch_name(
        self, auth: str | None, ident: UUID, *, expected_actor: UUID
    ) -> BranchNameState:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.organization.branch_name(a.caller, ident)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def rename_branch(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        expected_version: int,
        name: str,
        *,
        expected_actor: UUID,
    ) -> tuple[BranchNameState, bool]:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            before, result = w.organization.rename_branch(caller, ident, expected_version, name)
            changed = before.version != result.version
            if changed:
                w.audit.append_branch_name(
                    BranchNameChanged(
                        caller.organization_id,
                        ident,
                        caller.account_id,
                        "MASTER" if caller.master else "BRANCH_ADMIN",
                        None if caller.master else caller.branch_id,
                        before.name,
                        result.name,
                        before.version,
                        result.version,
                    )
                )
            w.roles.confirm_actor(actor, self_change=False, touch=changed)
            return result, changed

    def branch_profile(
        self, auth: str | None, ident: UUID, *, expected_actor: UUID
    ) -> BranchProfile:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.organization.branch_profile(a.caller, ident)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def set_branch_contact(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        expected_version: int,
        contact: str | None,
        *,
        expected_actor: UUID,
    ) -> tuple[BranchProfile, bool]:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            before, result = w.organization.set_branch_contact(
                caller, ident, expected_version, contact
            )
            changed = before.version != result.version
            if changed:
                w.audit.append_branch_contact(
                    BranchContactChanged(
                        caller.organization_id,
                        ident,
                        caller.account_id,
                        "MASTER" if caller.master else "BRANCH_ADMIN",
                        None if caller.master else caller.branch_id,
                        before.representative_contact,
                        result.representative_contact,
                        before.version,
                        result.version,
                    )
                )
            w.roles.confirm_actor(actor, self_change=False, touch=changed)
            return result, changed

    def set_branch_state(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        expected_version: int,
        active: bool,
        *,
        expected_actor: UUID,
    ) -> tuple[bool, int, bool]:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            before, result = w.organization.set_branch_state(
                caller, ident, expected_version, active
            )
            changed = before.version != result.version
            if changed:
                w.audit.append_branch_state(
                    BranchStateChanged(
                        caller.organization_id,
                        ident,
                        caller.account_id,
                        before.active,
                        result.active,
                        before.version,
                        result.version,
                    )
                )
            w.roles.confirm_actor(actor, self_change=False, touch=changed)
            return result.active, result.version, changed

    def operator_candidate(
        self,
        auth: str | None,
        target: UUID | str,
        branch: UUID | None,
        nonce: str | None = None,
        *,
        expected_actor: UUID,
    ) -> OperatorCandidate:
        if isinstance(target, str):
            with self.uow.open() as w:
                actor = w.iam.authenticate(auth, touch=False)
                if actor.caller.account_id != expected_actor:
                    raise Rejected(409, "actor_changed")
                w.iam.csrf(actor, nonce)
                ident = w.operators.lookup(actor.caller, normalize_login(target))
        else:
            ident = target
        with self.uow.open() as w:
            actor = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            if actor.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            snapshot = w.roles.snapshot(actor)
            result = w.operators.candidate(actor.caller, ident, branch)
            if isinstance(target, str) and result.login_id != normalize_login(target):
                raise Rejected(404, "not_found")
            w.organization.lock_scoped_branch(actor.caller, result.branch_id)
            w.roles.confirm_actor(snapshot, self_change=False, touch=True)
            return result

    def operator_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> OperatorResult:
        with self.uow.open() as w:
            actor = w.iam.authenticate(auth, touch=False)
            if actor.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            ident = w.operators.operation(actor.caller, operation).current.account_id
        with self.uow.open() as w:
            actor = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            if actor.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            snapshot = w.roles.snapshot(actor)
            result = replace(
                w.operators.operation(actor.caller, operation), reauthentication_required=False
            )
            w.roles.confirm_actor(snapshot, self_change=False, touch=True)
            return result

    def change_operator(
        self,
        auth: str | None,
        nonce: str | None,
        command: OperatorCommand,
        *,
        expected_actor: UUID,
    ) -> OperatorResult:
        with self.uow.open() as w:
            actor = w.iam.authenticate(
                auth, management=True, target=command.account_id, touch=False
            )
            if actor.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            w.iam.csrf(actor, nonce)
            snapshot = w.roles.snapshot(actor)
            actor_proof = w.operators.actor_proof(actor.caller.account_id)
            w.roles.lock(command.account_id)
            before = w.operators.candidate(actor.caller, command.account_id, command.branch_id)
            if command.action == "move":
                w.iam.require_master(actor.caller)
            replay = w.operators.replay(actor.caller, command)
            if replay is not None:
                w.operators.verify_actor(actor_proof)
                w.roles.confirm_actor(snapshot, self_change=False)
                return replay
            branch = command.branch_id if command.action == "move" else before.branch_id
            assert branch is not None
            fact = w.organization.lock_scoped_branch(actor.caller, branch)
            grant = before.operator_grant
            changing_assignment = (command.action == "move" and branch != before.branch_id) or (
                command.action == "role"
                and command.desired_granted
                and not (grant and grant.granted)
            )
            if changing_assignment:
                w.organization.require_assignable(fact)
            w.roles.confirm_actor(snapshot, self_change=False)
            w.operators.verify_actor(actor_proof)
            result, mutation = w.operators.change(actor.caller, command)
            if mutation:
                after = mutation.after
                old = before.operator_grant
                new = after.operator_grant
                assert new is not None
                w.audit.append_operator_role(
                    OperatorRoleEvent(
                        actor.caller.organization_id,
                        command.operation_id,
                        command.account_id,
                        actor.caller.account_id,
                        "MASTER" if actor.caller.master else "BRANCH_ADMIN",
                        None if actor.caller.master else actor.caller.branch_id,
                        mutation.kind,
                        bool(old and old.granted),
                        new.granted,
                        old.scope.branch_id if old else None,
                        new.scope.branch_id,
                        old.scope.version if old else 0,
                        new.scope.version,
                        after.state,
                        after.account_version,
                    )
                )
                w.operators.confirm(mutation)
            w.organization.confirm_scoped_branch(actor.caller, fact)
            if mutation and actor.caller.account_id == command.account_id:
                w.operators.confirm_self(snapshot, mutation)
            else:
                w.operators.verify_actor(actor_proof)
                w.roles.confirm_actor(snapshot, self_change=False, touch=mutation is not None)
            return result

    def operator_branch(self, auth: str | None, ident: UUID) -> Branch:
        with self.uow.open() as w:
            actor, _ = self._current_principal(w, auth)
            snapshot = w.roles.snapshot(actor)
            branch = w.organization.operator_branch(actor.caller, ident)
            w.roles.confirm_actor(snapshot, self_change=False, touch=True)
            return branch

    def _operator_event(
        self,
        w: Work,
        kind: str,
        scope: OperatorScope,
        before: Account | None,
        after: Account,
        actor: Caller | None,
    ) -> None:
        role = "CREDENTIAL_HOLDER"
        actor_branch = None
        if actor:
            if actor.master:
                role = "MASTER"
            elif actor.branch_id:
                role, actor_branch = "BRANCH_ADMIN", actor.branch_id
            elif actor.operator:
                role, actor_branch = "OPERATOR", actor.operator.branch_id
            else:
                raise Rejected(403, "forbidden")
        w.audit.append_operator(
            OperatorAccountEvent(
                kind,
                after.organization_id,
                after.id,
                scope.branch_id,
                actor.account_id if actor else None,
                role,
                actor_branch,
                before.state if before else None,
                after.state,
                before.version if before else None,
                after.version,
            )
        )

    def read_operator(
        self, auth: str | None, target: str | UUID, nonce: str | None = None
    ) -> AccountRoles:
        with self.uow.open() as w:
            actor = w.iam.authenticate(
                auth,
                management=True,
                touch=False,
                target=target if isinstance(target, UUID) else None,
            )
            snapshot = w.roles.snapshot(actor)
            if isinstance(target, str):
                w.iam.csrf(actor, nonce)
            result = w.iam.operator_target(actor.caller, target)
            w.roles.confirm_actor(snapshot, self_change=False, touch=True)
            return result

    def issue_operator(
        self,
        auth: str | None,
        nonce: str | None,
        *,
        identifier: str | None = None,
        branch: UUID | None = None,
        target: UUID | None = None,
        expected: int | None = None,
        expected_operator: int | None = None,
    ) -> tuple[AccountRoles, Setup]:
        with self.uow.open() as w:
            actor = w.iam.authenticate(auth, touch=False)
            w.iam.csrf(actor, nonce)
        with self.uow.open() as w:
            slot = w.security.allocate("credential")
        try:
            with self.uow.open() as w:
                actor = w.iam.authenticate(auth, management=True, target=target, touch=False)
                w.iam.csrf(actor, nonce)
                snapshot = w.roles.snapshot(actor)
                before = None
                branch_fact = None
                if target is None:
                    assert identifier is not None and branch is not None
                    branch_fact = w.organization.lock_scoped_branch(actor.caller, branch)
                    w.organization.require_assignable(branch_fact)
                    account = w.iam.issue_operator(
                        actor.caller, normalize_login(identifier), branch
                    )
                    target_id = account.id
                else:
                    target_id = target
                    w.iam.lock_trainer_credentials(target_id)
                    target_roles = w.iam.operator_target(actor.caller, target_id)
                    before = target_roles.account
                    if (
                        before.version != expected
                        or target_roles.operator is None
                        or target_roles.operator.version != expected_operator
                    ):
                        raise Rejected(409, "conflict")
                roles = w.iam.operator_target(actor.caller, target_id)
                setup = w.iam.operator_setup(roles, slot, before is not None)
                result = w.iam.operator_target(actor.caller, target_id)
                assert result.operator
                self._operator_event(
                    w,
                    "issue" if before is None else "reissue",
                    result.operator,
                    before,
                    result.account,
                    actor.caller,
                )
                if branch_fact:
                    w.organization.confirm_scoped_branch(actor.caller, branch_fact)
                source = w.iam.operator_source(setup.token, False)
                if (
                    source.id != slot
                    or source.account != result.account
                    or source.operator != result.operator
                    or source.expires_at != setup.expires_at
                ):
                    raise Rejected(409, "conflict")
                w.roles.confirm_actor(
                    snapshot, self_change=False, touch=True, deadline=source.expires_at
                )
                return result, setup
        except Exception:
            self._release_login_slot(slot)
            raise

    def complete_operator(
        self, token: str, password: str, preauth: str | None, nonce: str | None
    ) -> None:
        with self.uow.open() as w:
            preauth_deadline = w.iam.preparation(preauth, nonce)
        with self.uow.open() as w:
            proof = w.iam.complete_operator(token, password, preauth, nonce)
            after = w.iam.operator_source(token, True)
            self._operator_event(
                w, "setup_complete", proof.operator, proof.account, after.account, None
            )
            final = w.iam.operator_source(token, True)
            if (
                final != after
                or final.security_version != proof.security_version
                or final.account.version != proof.account.version + 1
                or final.id != proof.id
                or final.expires_at != proof.expires_at
                or final.operator != proof.operator
                or final.policy != proof.policy
            ):
                raise Rejected(400, "invalid_setup")
            w.iam.confirm_preparation(
                preauth, nonce, deadline=min(preauth_deadline, proof.expires_at)
            )

    def issue(
        self, auth: str | None, nonce: str | None, identifier: str, branch: UUID
    ) -> tuple[Account, Setup]:
        identifier = normalize_login(identifier)
        with self.uow.open() as w:
            state_id = w.security.allocate("credential")
        try:
            with self.uow.open() as w:
                a = w.iam.authenticate(auth, management=True, touch=False)
                w.iam.csrf(a, nonce)
                actor_snapshot = w.roles.snapshot(a)
                w.iam.require_master(a.caller)
                w.organization.require_branch(a.caller, branch, assignable=True)
                account = w.iam.issue(a.caller, identifier, branch)
                account, setup = w.iam.setup(account, state_id, reissue=False)
                w.audit.append(event("account_issue", a.caller, account.id, after=account))
                w.roles.confirm_actor(actor_snapshot, self_change=False, touch=True)
                return account, setup
        except Exception:
            try:
                with self.uow.open() as w:
                    w.security.release(state_id)
            except Exception:
                logging.getLogger("y3management").warning("security_cleanup_deferred")
            raise

    def get_account(self, auth: str | None, ident: UUID) -> Account:
        with self.uow.open() as w:
            return w.iam.scoped_account(w.iam.authenticate(auth).caller, ident)

    def lookup(self, auth: str | None, nonce: str | None, identifier: str) -> Account:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth)
            w.iam.csrf(a, nonce)
            return w.iam.lookup(a.caller, normalize_login(identifier))

    def reissue(
        self, auth: str | None, nonce: str | None, ident: UUID, version: int
    ) -> tuple[Account, Setup]:
        with self.uow.open() as w:
            state_id = w.security.allocate("credential")
        try:
            with self.uow.open() as w:
                a = w.iam.authenticate(auth, management=True, target=ident, touch=False)
                w.iam.csrf(a, nonce)
                actor_snapshot = w.roles.snapshot(a)
                before = w.iam.scoped_account(a.caller, ident)
                if before.version != version:
                    raise Rejected(409, "conflict")
                after, setup = w.iam.setup(before, state_id, reissue=True)
                w.audit.append(event("setup_reissue", a.caller, ident, before, after))
                w.roles.confirm_actor(actor_snapshot, self_change=False, touch=True)
                return after, setup
        except Exception:
            try:
                with self.uow.open() as w:
                    w.security.release(state_id)
            except Exception:
                logging.getLogger("y3management").warning("security_cleanup_deferred")
            raise

    def complete(self, token: str, password: str, preauth: str | None, nonce: str | None) -> None:
        with self.uow.open() as w:
            w.iam.preparation(preauth, nonce)
        with self.uow.open() as w:
            after = w.iam.complete(token, password, preauth, nonce)
            before = Account(
                after.id,
                after.organization_id,
                after.login_id,
                "PENDING_SETUP",
                after.branch_id,
                after.master,
                after.version - 1,
            )
            w.audit.append(
                Event(
                    "setup_complete",
                    after.organization_id,
                    None,
                    after.id,
                    actor_role="CREDENTIAL_HOLDER",
                    actor_scope="ACTIVATION",
                    before_state=before.state,
                    after_state=after.state,
                    before_branch=before.branch_id,
                    after_branch=after.branch_id,
                    before_version=before.version,
                    after_version=after.version,
                )
            )
            w.iam.confirm_setup(token)

    def change(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        version: int,
        branch: UUID | None = None,
        *,
        disable: bool = False,
    ) -> Account:
        if disable:
            return self.lifecycle_change(auth, nonce, ident, version, "account_disable")
        if branch is None:
            raise Rejected(422, "invalid_request")
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            w.iam.csrf(a, nonce)
            actor_snapshot = w.roles.snapshot(a)
            before = w.iam.scoped_account(a.caller, ident)
            if before.version != version:
                raise Rejected(409, "conflict")
            w.iam.lock_credentials(ident)
            w.organization.require_branch(a.caller, branch, assignable=before.branch_id != branch)
            after = w.iam.change_scope(before, branch)
            if after.version != before.version:
                w.audit.append(event("scope_change", a.caller, ident, before, after))
            w.roles.confirm_actor(actor_snapshot, self_change=False, touch=True)
            return after

    def _lifecycle_view(self, w: Work, caller: Caller, ident: UUID) -> LifecycleAccount:
        roles = w.iam.lifecycle_target(caller, ident)
        account = roles.account
        trainer = roles.binding.trainer_id if roles.binding else None
        fact = self._trainer_scope(w, caller, trainer) if trainer else None
        route = None
        if account.state == "PENDING_SETUP":
            if roles.admin:
                resource = "master-accounts" if account.master else "accounts"
                route = f"/api/v1/admin/{resource}/{ident}/activation"
            elif roles.operator:
                route = f"/api/v1/admin/operator-accounts/{ident}/initial-setup"
            elif fact and fact.active and roles.trainer_granted:
                route = f"/api/v1/admin/trainers/{trainer}/initial-setup"
        return LifecycleAccount(
            **asdict(account),
            trainer_id=trainer,
            trainer_granted=roles.trainer_granted,
            setup_route=route,
            operator=roles.operator,
        )

    def lifecycle_read(
        self, auth: str | None, target: UUID | str, nonce: str | None = None
    ) -> LifecycleAccount:
        identifier = normalize_login(target) if isinstance(target, str) else None
        if isinstance(target, str):
            with self.uow.open() as w:
                actor = w.iam.authenticate(auth, touch=False)
                w.iam.csrf(actor, nonce)
                assert identifier is not None
                ident = w.iam.lifecycle_id(actor.caller, identifier)
        else:
            ident = target
        with self.uow.open() as w:
            actor = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            if identifier is not None:
                w.iam.csrf(actor, nonce)
            snapshot = w.roles.snapshot(actor)
            result = self._lifecycle_view(w, actor.caller, ident)
            if identifier is not None and identifier != result.login_id:
                raise Rejected(404, "not_found")
            w.roles.confirm_actor(snapshot, self_change=False, touch=True)
            return result

    def change_login_id(
        self, auth: str | None, nonce: str | None, ident: UUID, version: int, identifier: str
    ) -> Account:
        return self.lifecycle_change(auth, nonce, ident, version, "login_id_change", identifier)

    def manage_master(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        version: int,
        action: Literal["account_disable", "account_restore", "login_id_change"],
        identifier: str | None = None,
    ) -> Account:
        return self.lifecycle_change(
            auth, nonce, ident, version, action, identifier, master_only=True
        )

    def lifecycle_change(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        version: int,
        action: Literal["account_disable", "account_restore", "login_id_change"],
        identifier: str | None = None,
        *,
        master_only: bool = False,
    ) -> LifecycleAccount:
        if action == "login_id_change":
            identifier = normalize_login(identifier or "")
        with self.uow.open() as w:
            actor = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            w.iam.csrf(actor, nonce)
            snapshot = w.roles.snapshot(actor)
            if master_only:
                w.iam.master_management(actor.caller, ident)
            w.iam.require_master(actor.caller)
            w.roles.lock(ident)
            before = self._lifecycle_view(w, actor.caller, ident)
            if before.version != version:
                raise Rejected(409, "conflict")
            if action == "login_id_change":
                assert identifier is not None
                after = w.iam.change_login_id(before, identifier)
            elif action == "account_disable":
                after = w.iam.disable(before)
            else:
                after = w.iam.restore(before)
            changed = after.version != before.version
            result = before
            if changed:
                w.iam.revoke_lifecycle_sources(ident)
                expected = self._lifecycle_view(w, actor.caller, ident)
                w.audit.append(event(action, actor.caller, ident, before, after))
                result = self._lifecycle_view(w, actor.caller, ident)
                if result != expected:
                    raise Rejected(409, "conflict")
            w.roles.confirm_actor(snapshot, self_change=False, touch=changed)
            return result

    def change_password(
        self, auth: str | None, nonce: str | None, current_password: str, new_password: str
    ) -> None:
        with self.uow.open() as w:
            initial, _ = self._current_principal(w, auth)
            w.iam.csrf(initial, nonce)
            ident = initial.caller.account_id
        with self.uow.open() as w:
            proof = w.iam.prepare_password_change(ident, current_password, new_password)
            final, fact = self._current_principal(
                w, auth, management=True, target=ident, credentials=True
            )
            w.iam.csrf(final, nonce)
            if final.caller.account_id != ident:
                raise Rejected(401, "unauthorized")
            snapshot = (
                w.iam.identity_transition(ident)
                if fact is not None
                and not (final.caller.master or final.caller.branch_id or final.caller.operator)
                else None
            )
            password_actor = w.iam.password_change_actor(final, proof) if snapshot is None else None
            before, after = w.iam.change_password(proof)
            if snapshot is not None and fact is not None:
                self._identity_audit(w, "password_change", snapshot, fact)
                w.iam.confirm_identity_transition(snapshot, changed=True, authentication=final)
            else:
                if final.caller.operator:
                    self._operator_event(
                        w, "password_change", final.caller.operator, before, after, final.caller
                    )
                else:
                    w.audit.append(event("password_change", final.caller, ident, before, after))
                assert password_actor is not None
                w.iam.confirm_password_change(password_actor)

    def restore(self, auth: str | None, nonce: str | None, ident: UUID, version: int) -> Account:
        return self.lifecycle_change(auth, nonce, ident, version, "account_restore")

    def logout(self, auth: str | None, preauth: str | None, nonce: str | None) -> None:
        try:
            with self.uow.open() as w:
                a, fact = self._current_principal(w, auth)
                w.iam.csrf(a, nonce)
                snapshot = (
                    w.iam.identity_transition(a.caller.account_id)
                    if fact is not None
                    and not (a.caller.master or a.caller.branch_id or a.caller.operator)
                    else None
                )
                operator_actor = w.roles.snapshot(a) if a.caller.operator else None
                w.iam.logout(a)
                if snapshot is not None and fact is not None:
                    self._identity_audit(w, "logout", snapshot, fact)
                    w.iam.confirm_identity_transition(
                        snapshot, changed=False, authentication=a, logout=True
                    )
                else:
                    if a.caller.operator and operator_actor:
                        account = w.iam.account_roles(a.caller.account_id).account
                        self._operator_event(
                            w, "logout", a.caller.operator, account, account, a.caller
                        )
                        w.roles.confirm_actor(operator_actor, self_change=False, logout=True)
                        return
                    w.audit.append(event("logout", a.caller, a.caller.account_id))
        except Rejected as error:
            if error.status != 401:
                raise
            with self.uow.open() as w:
                w.iam.preparation(preauth, nonce, consume=True)

    def issue_master(
        self, auth: str | None, nonce: str | None, identifier: str
    ) -> tuple[Account, Setup]:
        identifier = normalize_login(identifier)
        with self.uow.open() as w:
            initial = w.iam.authenticate(auth, touch=False)
            w.iam.csrf(initial, nonce)
            w.iam.require_master(initial.caller)
        with self.uow.open() as w:
            slot = w.security.allocate("credential")
        try:
            with self.uow.open() as w:
                current = w.iam.authenticate(auth, management=True, touch=False)
                w.iam.csrf(current, nonce)
                actor_snapshot = w.roles.snapshot(current)
                account = w.iam.issue_master(current.caller, identifier)
                account, setup = w.iam.setup(account, slot, reissue=False)
                w.audit.append(event("account_issue", current.caller, account.id, after=account))
                w.roles.confirm_actor(actor_snapshot, self_change=False, touch=True)
                return account, setup
        except Exception:
            self._release_login_slot(slot)
            raise

    def get_master(self, auth: str | None, ident: UUID) -> Account:
        with self.uow.open() as w:
            current = w.iam.authenticate(auth)
            return w.iam.master_onboarding(current.caller, ident)

    def lookup_master(self, auth: str | None, nonce: str | None, identifier: str) -> Account:
        with self.uow.open() as w:
            current = w.iam.authenticate(auth)
            w.iam.csrf(current, nonce)
            return w.iam.lookup_master(current.caller, normalize_login(identifier))

    def reissue_master(
        self, auth: str | None, nonce: str | None, ident: UUID, version: int
    ) -> tuple[Account, Setup]:
        with self.uow.open() as w:
            initial = w.iam.authenticate(auth, touch=False)
            w.iam.csrf(initial, nonce)
            w.iam.master_onboarding(initial.caller, ident)
        with self.uow.open() as w:
            slot = w.security.allocate("credential")
        try:
            with self.uow.open() as w:
                current = w.iam.authenticate(auth, management=True, target=ident, touch=False)
                w.iam.csrf(current, nonce)
                actor_snapshot = w.roles.snapshot(current)
                before = w.iam.master_onboarding(current.caller, ident)
                if before.version != version:
                    raise Rejected(409, "conflict")
                after, setup = w.iam.setup(before, slot, reissue=True)
                w.audit.append(event("setup_reissue", current.caller, ident, before, after))
                w.roles.confirm_actor(actor_snapshot, self_change=False, touch=True)
                return after, setup
        except Exception:
            self._release_login_slot(slot)
            raise

    def reset_state(self, auth: str | None, ident: UUID) -> ResetState:
        with self.uow.open() as w:
            current = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            snapshot = w.roles.snapshot(current)
            result = w.password_reset.reset_state(current.caller, ident)
            w.roles.confirm_actor(snapshot, self_change=False, touch=True)
            return result

    def reset_password(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        version: int,
        generation: int,
        identity_confirmed: bool,
        *,
        reissue: bool,
    ) -> Setup:
        if identity_confirmed is not True:
            raise Rejected(422, "identity_confirmation_required")
        with self.uow.open() as w:
            initial = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            w.iam.csrf(initial, nonce)
            w.password_reset.reset_state(initial.caller, ident)
        with self.uow.open() as w:
            slot = w.security.allocate("password_reset")
        try:
            with self.uow.open() as w:
                current = w.iam.authenticate(auth, management=True, target=ident, touch=False)
                w.iam.csrf(current, nonce)
                snapshot = w.roles.snapshot(current)
                before, after, result, changes = w.password_reset.start_reset(
                    current.caller, ident, version, generation, slot, reissue=reissue
                )
                w.audit.append(
                    replace(
                        event(
                            "password_reset_reissue" if reissue else "password_reset_start",
                            current.caller,
                            ident,
                            before,
                            after,
                        ),
                        **asdict(changes),
                    )
                )
                w.roles.confirm_actor(snapshot, self_change=False, touch=True)
                return result
        except Exception:
            self._release_login_slot(slot)
            raise

    def complete_reset(
        self, token: str, password: str, preauth: str | None, nonce: str | None
    ) -> None:
        with self.uow.open() as w:
            preauth_deadline = w.iam.preparation(preauth, nonce)
        with self.uow.open() as w:
            proof = w.password_reset.prepare_reset(token, password)
            before, after, changes = w.password_reset.complete_reset(proof)
            w.iam.preparation(preauth, nonce, consume=True)
            w.audit.append(
                Event(
                    "password_reset_complete",
                    after.organization_id,
                    after.id,
                    after.id,
                    before_state=before.state,
                    after_state=after.state,
                    before_branch=before.branch_id,
                    after_branch=after.branch_id,
                    actor_scope="PASSWORD_RESET",
                    before_version=before.version,
                    after_version=after.version,
                    **asdict(changes),
                )
            )
            w.password_reset.confirm_complete(proof)
            assert proof.expires_at
            w.iam.confirm_preparation(
                preauth, nonce, deadline=min(preauth_deadline, proof.expires_at)
            )

    def emergency_inspect(
        self, authority: OperatingRecoveryAuthority, ident: UUID
    ) -> EmergencySnapshot:
        with self.uow.open() as w:
            return w.emergency.inspect(authority, ident)

    def emergency_status(
        self, authority: OperatingRecoveryAuthority, operation: UUID
    ) -> EmergencyView:
        with self.uow.open() as w:
            return w.emergency.status(authority, operation)

    def emergency_issue(
        self,
        authority: OperatingRecoveryAuthority,
        request: EmergencyRequest,
        deliver: Callable[[Setup], None],
        commit_observer: Callable[[CommitPhase], None] | None = None,
    ) -> None:
        with self.uow.open() as w:
            w.emergency.preflight(authority, request.account_id)
        with self.uow.open() as w:
            slot = w.security.allocate("emergency", collect=False)
        try:
            with self.uow.open(commit_observer=commit_observer) as w:
                result, audit = w.emergency.issue(authority, request, slot)
                w.audit.append_password_emergency(PasswordEmergencyEvent(**asdict(audit)))
                deliver(result)
        finally:
            self.emergency_release(slot)

    def emergency_release(self, slot: UUID) -> None:
        # Retain the original error, especially an unknown COMMIT. An unattached
        # bounded slot can be reclaimed by ordinary GC after its lease.
        try:
            with self.uow.open() as w:
                w.security.release(slot, collect=False)
        except Exception:
            try:
                logging.getLogger(__name__).warning("Emergency allocation cleanup pending")
            except Exception:
                pass  # Cleanup diagnostics cannot overwrite a business commit outcome.

    def emergency_signed_out(self, auth: str | None) -> None:
        if auth:
            try:
                with self.uow.open() as w:
                    w.iam.authenticate(auth, touch=False)
            except Rejected as error:
                if error.status != 401:
                    raise
            else:
                raise Rejected(409, "logout_required")

    def emergency_preauth(self, auth: str | None, preauth: str | None, nonce: str | None) -> None:
        self.emergency_signed_out(auth)
        with self.uow.open() as w:
            w.iam.preparation(preauth, nonce)

    def emergency_recipient(
        self, token: str, auth: str | None, preauth: str | None, nonce: str | None
    ) -> EmergencyView:
        self.emergency_preauth(auth, preauth, nonce)
        with self.uow.open() as w:
            return w.emergency.recipient(token)

    def emergency_password(
        self, token: str, password: str, auth: str | None, preauth: str | None, nonce: str | None
    ) -> None:
        self.emergency_preauth(auth, preauth, nonce)
        with self.uow.open() as w:
            proof = w.emergency.prepare_password(token, password)
            audit = w.emergency.complete_password(proof)
            w.iam.preparation(preauth, nonce, consume=True)
            w.audit.append_password_emergency(PasswordEmergencyEvent(**asdict(audit)))
            w.emergency.confirm_complete(proof)

    def handoff_state(
        self, auth: str | None, ident: UUID, operation: UUID | None = None
    ) -> HandoffState:
        with self.uow.open() as w:
            current = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            return w.handoff.state(current.caller, ident, operation)

    def handoff(
        self,
        auth: str | None,
        nonce: str | None,
        ident: UUID,
        request: HandoffRequest,
        identity_confirmed: bool,
    ) -> Setup:
        if identity_confirmed is not True:
            raise Rejected(422, "identity_confirmation_required")
        with self.uow.open() as w:
            current = w.iam.authenticate(auth, management=True, target=ident, touch=False)
            w.iam.csrf(current, nonce)
            w.handoff.validate(current.caller, ident, request.supersedes_case_id)
        with self.uow.open() as w:
            slot = w.security.allocate("emergency", collect=False)
        try:
            with self.uow.open() as w:
                current = w.iam.authenticate(auth, management=True, target=ident, touch=False)
                w.iam.csrf(current, nonce)
                actor = w.roles.snapshot(current)
                result, change = w.handoff.issue(current.caller, ident, request, slot)
                w.audit.append_password_emergency(PasswordEmergencyEvent(**asdict(change)))
                # No initial touch: even an audit/lock wait cannot rescue an idle session.
                final = w.iam.authenticate(auth, management=True, target=ident, touch=False)
                w.iam.csrf(final, nonce)
                w.iam.master_management(final.caller, ident)
                w.handoff.confirm(ident, request.operation_id, slot)
                w.roles.confirm_actor(actor, self_change=False, touch=True)
            return result
        finally:
            self.emergency_release(slot)

    def register_trainer(
        self, auth: str | None, nonce: str | None, command: RegisterTrainer
    ) -> RegistrationResult:
        with self.uow.open() as w:
            c = w.workforce.normalize(command)
            a = w.iam.authenticate(auth, management=True, touch=False)
            w.iam.csrf(a, nonce)
            hint = w.workforce.hint(a.caller, c.operation_id)
            branch = w.organization.lock_scoped_branch(
                a.caller, hint.home_branch_id if hint else c.home_branch_id
            )
            if hint is None:
                w.organization.require_assignable(branch)
            result = w.workforce.register(a.caller, branch, c)
            if result.created:
                change = TrainerRegistered(
                    a.caller.organization_id,
                    c.operation_id,
                    result.trainer.id,
                    a.caller.account_id,
                    "MASTER" if a.caller.master else "BRANCH_ADMIN",
                    None if a.caller.master else a.caller.branch_id,
                    branch.branch_id,
                )
                w.audit.append_trainer_registered(change)
                w.audit.append_initial_compensation(
                    InitialCompensationSet(
                        change,
                        c.rate_percent,
                        c.fixed_amount_won,
                        c.base_salary_won,
                        c.base_salary_start_month,
                    )
                )
            final = w.iam.authenticate(auth, management=True, touch=False)
            w.iam.csrf(final, nonce)
            w.organization.confirm_scoped_branch(final.caller, branch)
            if result.created:
                w.organization.require_assignable(branch)
            w.workforce.confirm(final.caller, result)
            w.iam.authenticate(auth, management=True)
        return result

    def trainer_registration(self, auth: str | None, operation: UUID) -> RegistrationResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            hint = w.workforce.hint(a.caller, operation)
            if hint is None:
                raise Rejected(404, "not_found")
            branch = w.organization.lock_scoped_branch(a.caller, hint.home_branch_id)
            trainer = w.workforce.get(a.caller, hint.trainer_id)
            if trainer.home_branch_id != branch.branch_id:
                raise Rejected(409, "conflict")
            final = w.iam.authenticate(auth, management=True, touch=False)
            w.organization.confirm_scoped_branch(final.caller, branch)
            result = RegistrationResult(operation, trainer, False)
            w.workforce.confirm(final.caller, result)
        return result

    def trainer(self, auth: str | None, ident: UUID) -> ManagedTrainer:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            hint = w.workforce.identity(a.caller.organization_id, ident)
            branch = w.organization.lock_scoped_branch(a.caller, hint.home_branch_id)
            trainer = w.workforce.get(a.caller, ident)
            if trainer.home_branch_id != branch.branch_id:
                raise Rejected(409, "conflict")
            final = w.iam.authenticate(auth, management=True, touch=False)
            w.organization.confirm_scoped_branch(final.caller, branch)
            if w.workforce.get(final.caller, ident) != trainer:
                raise Rejected(409, "conflict")
        return trainer

    def trainers(self, auth: str | None, offset: int, limit: int) -> TrainerPage:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            page = w.workforce.list(a.caller, offset, limit)
            branches = tuple(
                w.organization.lock_scoped_branch(a.caller, ident)
                for ident in sorted({t.home_branch_id for t in page.items}, key=str)
            )
            for t in sorted(page.items, key=lambda t: str(t.id)):
                if w.workforce.get(a.caller, t.id) != t:
                    raise Rejected(409, "conflict")
            final = w.iam.authenticate(auth, management=True, touch=False)
            for branch in branches:
                w.organization.confirm_scoped_branch(final.caller, branch)
            if w.workforce.list(final.caller, offset, limit) != page:
                raise Rejected(409, "conflict")
        return page

    def trainer_candidates(
        self, auth: str | None, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            candidates = w.organization.assignment_candidates(a.caller, offset, limit)
            facts = tuple(w.organization.lock_scoped_branch(a.caller, c.id) for c in candidates)
            final = w.iam.authenticate(auth, management=True, touch=False)
            for fact in facts:
                w.organization.confirm_scoped_branch(final.caller, fact)
                w.organization.require_assignable(fact)
        return candidates

    def _current_principal(
        self,
        w: Work,
        auth: str | None,
        *,
        management: bool = False,
        target: UUID | None = None,
        credentials: bool = False,
    ) -> tuple[Authentication, TrainerIdentityFact | None]:
        w.iam.installation_lock()
        a = w.iam.authenticate(
            auth, management=management, target=target, touch=False, audience="account"
        )
        if credentials:
            w.iam.lock_trainer_credentials(a.caller.account_id)
        fact = None
        if a.binding is not None and a.trainer_granted:
            fact = w.workforce.lock_identity(a.caller.organization_id, a.binding.trainer_id)
            if not fact.active and not (a.caller.master or a.caller.branch_id or a.caller.operator):
                raise Rejected(401, "unauthorized")
        final = w.iam.authenticate(
            auth, management=management, target=target, touch=False, audience="account"
        )
        if (
            final.binding != a.binding
            or final.trainer_granted != a.trainer_granted
            or final.caller != a.caller
        ):
            raise Rejected(401, "unauthorized")
        return final, fact

    def _identity_audit(
        self,
        w: Work,
        kind: str,
        before: IdentityTransition | None,
        fact: TrainerIdentityFact,
        *,
        account_id: UUID | None = None,
        caller: Caller | None = None,
        operation: UUID | None = None,
    ) -> None:
        ident = account_id if account_id is not None else (before.account.id if before else None)
        assert ident is not None
        after = w.iam.identity_transition(ident)
        role = (
            ("MASTER" if caller.master else "BRANCH_ADMIN")
            if caller
            else ("CREDENTIAL_HOLDER" if kind == "setup_complete" else "TRAINER")
        )
        actor = caller.account_id if caller else (None if kind == "setup_complete" else ident)
        w.audit.append_trainer_identity(
            TrainerIdentityEvent(
                fact.organization_id,
                ident,
                fact.trainer_id,
                kind,
                actor,
                role,
                caller.branch_id if caller else None,
                fact.home_branch_id,
                operation,
                before.account.state if before else None,
                after.account.state,
                before.account.version if before else None,
                after.account.version,
                before.security_version if before else None,
                after.security_version,
            )
        )

    def _trainer_scope(
        self, w: Work, caller: Caller, trainer: UUID, *, exclusive: bool = False
    ) -> TrainerIdentityFact:
        hint = w.workforce.identity(caller.organization_id, trainer)
        branch = w.organization.lock_scoped_branch(caller, hint.home_branch_id)
        fact = w.workforce.lock_identity(caller.organization_id, trainer, exclusive=exclusive)
        if fact.home_branch_id != branch.branch_id:
            raise Rejected(409, "conflict")
        w.organization.confirm_scoped_branch(caller, branch)
        return fact

    def trainer_account_state(self, auth: str | None, trainer: UUID) -> TrainerAccountState:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            fact = self._trainer_scope(w, a.caller, trainer)
            result = w.iam.trainer_state(a.caller.organization_id, trainer)
            final = w.iam.authenticate(auth, management=True, touch=False)
            self._trainer_scope(w, final.caller, fact.trainer_id)
            return result

    def trainer_account_operation(self, auth: str | None, operation: UUID) -> TrainerOperation:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            result = w.iam.trainer_operation(a.caller.organization_id, operation)
            if result is None:
                raise Rejected(404, "not_found")
            self._trainer_scope(w, a.caller, result.trainer_id)
            w.iam.authenticate(auth, management=True, touch=False)
            return result

    def issue_trainer_account(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        operation: UUID,
        identifier: str | None,
        expected: int | None = None,
    ) -> tuple[TrainerOperation, Setup | None]:
        if identifier is not None:
            identifier = normalize_login(identifier)
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            w.iam.csrf(a, nonce)
            self._trainer_scope(w, a.caller, trainer)
            organization_id = a.caller.organization_id
        with self.uow.open() as w:
            slot = w.security.allocate("credential", collect=False)
        try:
            with self.uow.open() as w:
                # Stabilize the target hint before acquiring any sorted account locks.
                w.iam.installation_lock()
                binding = w.iam.trainer_binding(organization_id, trainer)
                target = binding.account_id if binding else None
                a = w.iam.authenticate(auth, management=True, target=target, touch=False)
                w.iam.csrf(a, nonce)
                if target:
                    w.iam.lock_trainer_credentials(target)
                fact = self._trainer_scope(w, a.caller, trainer, exclusive=True)
                old = w.iam.trainer_operation(a.caller.organization_id, operation)
                if old is None and not fact.active:
                    raise Rejected(409, "conflict")
                result, setup, before = w.iam.trainer_issue(
                    a.caller, trainer, fact.home_branch_id, operation, identifier, expected, slot
                )
                if setup is not None:
                    self._identity_audit(
                        w,
                        result.kind,
                        before,
                        fact,
                        account_id=result.account_id,
                        caller=a.caller,
                        operation=operation,
                    )
                final = w.iam.authenticate(auth, management=True, target=target, touch=False)
                w.iam.csrf(final, nonce)
                final_fact = self._trainer_scope(w, final.caller, trainer)
                if setup is not None:
                    if not final_fact.active:
                        raise Rejected(409, "conflict")
                    w.iam.confirm_trainer_delivery(result, slot)
                w.iam.authenticate(auth, management=True, target=target)
            return result, setup
        finally:
            with self.uow.open() as w:
                w.security.release(slot, collect=False)

    def complete_trainer_setup(
        self, token: str, password: str, preauth: str | None, nonce: str | None
    ) -> None:
        with self.uow.open() as w:
            w.iam.preparation(preauth, nonce)
        with self.uow.open() as w:
            proof = w.iam.prepare_trainer_setup(token, password)
            binding = w.iam.lock_trainer_setup(proof, preauth, nonce)
            fact = w.workforce.lock_identity(binding.organization_id, binding.trainer_id)
            if not fact.active:
                raise Rejected(400, "invalid_setup")
            before = w.iam.complete_trainer_setup(proof, preauth, nonce)
            self._identity_audit(w, "setup_complete", before, fact)
            w.iam.confirm_trainer_setup(proof)
            w.iam.confirm_preparation(preauth, nonce)

    def role_state(self, auth: str | None, trainer: UUID) -> TrainerRoleState:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            self._trainer_scope(w, a.caller, trainer)
            result = w.roles.state(a.caller.organization_id, trainer)
            final = w.iam.authenticate(auth, management=True, touch=False)
            self._trainer_scope(w, final.caller, trainer)
            return result

    def role_lookup(
        self, auth: str | None, trainer: UUID, identifier: str, nonce: str | None
    ) -> TrainerRoleCandidate:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            w.iam.csrf(a, nonce)
            self._trainer_scope(w, a.caller, trainer)
            hint = w.roles.lookup(a.caller.organization_id, trainer, identifier)
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, target=hint.account_id, touch=False)
            w.iam.csrf(a, nonce)
            self._trainer_scope(w, a.caller, trainer)
            result = w.roles.lookup(a.caller.organization_id, trainer, identifier)
            if result.account_id != hint.account_id:
                raise Rejected(409, "conflict")
            final = w.iam.authenticate(auth, management=True, target=hint.account_id, touch=False)
            self._trainer_scope(w, final.caller, trainer)
            return result

    def role_operation(self, auth: str | None, operation: UUID) -> TrainerRoleResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            result = w.roles.operation(a.caller.organization_id, operation)
            if result is None:
                raise Rejected(404, "not_found")
            self._trainer_scope(w, a.caller, result.current_state.trainer_id)
            final = w.iam.authenticate(auth, management=True, touch=False)
            self._trainer_scope(w, final.caller, result.current_state.trainer_id)
            return result

    def change_trainer_role(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        request: TrainerRoleRequest,
    ) -> TrainerRoleResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, target=request.account_id, touch=False)
            w.iam.csrf(a, nonce)
            w.roles.lock(request.account_id)
            fact = self._trainer_scope(w, a.caller, trainer, exclusive=True)
            snapshot = w.roles.snapshot(a)
            result, change = w.roles.change(
                a.caller, trainer, fact.home_branch_id, fact.active, fact.version, request
            )
            if change is not None:
                w.audit.append_trainer_role(
                    TrainerRoleEvent(
                        a.caller.organization_id,
                        request.operation_id,
                        request.account_id,
                        trainer,
                        a.caller.account_id,
                        "MASTER" if a.caller.master else "BRANCH_ADMIN",
                        a.caller.branch_id,
                        fact.home_branch_id,
                        change.kind,
                        change.before_granted,
                        change.after_granted,
                        change.before_role_version,
                        change.after_role_version,
                        change.before_role_version,
                        change.after_role_version,
                        change.account_version,
                        change.account_version,
                        change.security_version,
                        change.security_version,
                    )
                )
                w.roles.confirm_change(result, change)
            self_change = change is not None and a.caller.account_id == request.account_id
            final_fact = self._trainer_scope(w, a.caller, trainer)
            if final_fact != fact:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(snapshot, self_change=self_change)
            return replace(result, reauthentication_required=self_change)

    def self_role_state(self, auth: str | None) -> TrainerRoleState | None:
        with self.uow.open() as w:
            a, _ = self._current_principal(w, auth)
            if a.binding is None:
                return None
            return w.roles.state(a.caller.organization_id, a.binding.trainer_id)

    def identity_profile(
        self,
        auth: str | None,
    ) -> tuple[Caller, TrainerIdentityFact | None, TrainerRoleState | None]:
        with self.uow.open() as w:
            a, fact = self._current_principal(w, auth)
            snapshot = w.roles.snapshot(a) if a.caller.operator else None
            role = (
                w.roles.state(a.caller.organization_id, a.binding.trainer_id)
                if a.binding is not None
                else None
            )
            if snapshot:
                w.roles.confirm_actor(snapshot, self_change=False, touch=True)
            return a.caller, fact, role

    def trainer_state_operation(self, auth: str | None, operation: UUID) -> TrainerStateResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            snapshot = w.roles.snapshot(a)
            result = w.workforce.state_operation(a.caller, operation)
            if result is None:
                raise Rejected(404, "not_found")
            fact = self._trainer_scope(w, a.caller, result.trainer_id)
            if fact != result.current_state:
                raise Rejected(409, "conflict")
            w.workforce.confirm_state(a.caller, result)
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def change_trainer_state(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        request: TrainerStateRequest,
    ) -> TrainerStateResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            w.iam.csrf(a, nonce)
            self._trainer_scope(w, a.caller, trainer)
            hint = w.iam.trainer_binding(a.caller.organization_id, trainer)
        with self.uow.open() as w:
            a = w.iam.authenticate(
                auth, management=True, target=hint.account_id if hint else None, touch=False
            )
            w.iam.csrf(a, nonce)
            binding = w.iam.trainer_binding(a.caller.organization_id, trainer)
            if binding != hint:
                raise Rejected(409, "conflict")
            snapshot = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, trainer, exclusive=True)
            branch = w.organization.lock_scoped_branch(a.caller, fact.home_branch_id)
            result, change = w.workforce.change_state(a.caller, branch, fact, request)
            if change is not None:
                if not change.after_active and binding is not None:
                    w.iam.revoke_trainer_only_sessions(binding)
                w.audit.append_trainer_state(
                    TrainerStateEvent(
                        change.organization_id,
                        change.operation_id,
                        change.trainer_id,
                        binding.account_id if binding else None,
                        a.caller.account_id,
                        "MASTER" if a.caller.master else "BRANCH_ADMIN",
                        a.caller.branch_id,
                        fact.home_branch_id,
                        change.before_active,
                        change.after_active,
                        change.before_version,
                        change.after_version,
                        change.recorded_at,
                    )
                )
            w.organization.confirm_scoped_branch(a.caller, branch)
            w.workforce.confirm_state(a.caller, result)
            if self._trainer_scope(w, a.caller, trainer) != result.current_state:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def trainer_home_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> TrainerHomeResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            w.iam.require_master(a.caller)
            snapshot = w.roles.snapshot(a)
            result = w.workforce.home_operation(a.caller, operation)
            if result is None:
                raise Rejected(404, "not_found")
            fact = self._trainer_scope(w, a.caller, result.trainer_id)
            if fact != result.current_state:
                raise Rejected(409, "conflict")
            w.workforce.confirm_home(a.caller, result)
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def change_trainer_home(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        request: TrainerHomeRequest,
        *,
        expected_actor: UUID,
    ) -> TrainerHomeResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            w.iam.require_master(a.caller)
            w.iam.csrf(a, nonce)
            fact_hint = self._trainer_scope(w, a.caller, trainer)
            binding_hint = w.iam.trainer_binding(a.caller.organization_id, trainer)
        with self.uow.open() as w:
            a = w.iam.authenticate(
                auth,
                management=True,
                target=binding_hint.account_id if binding_hint else None,
                touch=False,
            )
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            w.iam.require_master(a.caller)
            w.iam.csrf(a, nonce)
            snapshot = w.roles.snapshot(a)
            if w.iam.trainer_binding(a.caller.organization_id, trainer) != binding_hint:
                raise Rejected(409, "conflict")
            branches = {
                ident: w.organization.lock_scoped_branch(a.caller, ident)
                for ident in sorted(
                    {fact_hint.home_branch_id, request.destination_home_branch_id}, key=str
                )
            }
            fact = w.workforce.lock_identity(a.caller.organization_id, trainer, exclusive=True)
            if (
                fact.home_branch_id != fact_hint.home_branch_id
                or w.iam.trainer_binding(a.caller.organization_id, trainer) != binding_hint
            ):
                raise Rejected(409, "conflict")
            # Exact replay retains its committed facts even after destination deactivation.
            old = w.workforce.home_operation(a.caller, request.operation_id)
            if old is None and request.destination_home_branch_id != fact.home_branch_id:
                w.organization.require_assignable(branches[request.destination_home_branch_id])
            result, change = w.workforce.change_home(
                a.caller, branches[request.destination_home_branch_id], fact, request
            )
            if change is not None:
                w.audit.append_trainer_home(TrainerHomeEvent(**asdict(change)))
            for branch in branches.values():
                w.organization.confirm_scoped_branch(a.caller, branch)
            w.workforce.confirm_home(a.caller, result)
            if w.iam.trainer_binding(a.caller.organization_id, trainer) != binding_hint:
                raise Rejected(409, "conflict")
            if w.workforce.lock_identity(a.caller.organization_id, trainer) != result.current_state:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(snapshot, self_change=False, touch=change is not None)
            return result

    def compensation(
        self, auth: str | None, trainer: UUID, *, expected_actor: UUID
    ) -> CompensationState:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            snapshot = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, trainer)
            result = w.workforce.compensation(a.caller, trainer)
            if self._trainer_scope(w, a.caller, trainer) != fact:
                raise Rejected(409, "conflict")
            if w.workforce.compensation(a.caller, trainer) != result:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def compensation_history(
        self, auth: str | None, trainer: UUID, offset: int, limit: int, *, expected_actor: UUID
    ) -> CompensationHistoryPage:
        if offset < 0 or not 1 <= limit <= 100:
            raise Rejected(422, "invalid_request")
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            snapshot = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, trainer)
            result = w.audit.compensation_history(a.caller.organization_id, trainer, offset, limit)
            if self._trainer_scope(w, a.caller, trainer) != fact:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def compensation_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> CompensationResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            snapshot = w.roles.snapshot(a)
            result = w.workforce.compensation_operation(a.caller, operation)
            if result is None:
                raise Rejected(404, "not_found")
            self._trainer_scope(w, a.caller, result.trainer_id)
            w.workforce.confirm_compensation(a.caller, result)
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def change_compensation(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        request: CompensationRequest,
        *,
        expected_actor: UUID,
    ) -> CompensationResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            w.iam.csrf(a, nonce)
            snapshot = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, trainer, exclusive=True)
            result, change = w.workforce.change_compensation(a.caller, fact, request)
            if change is not None:
                w.audit.append_compensation(CompensationEvent(**asdict(change)))
            if self._trainer_scope(w, a.caller, trainer) != fact:
                raise Rejected(409, "conflict")
            w.workforce.confirm_compensation(a.caller, result)
            w.roles.confirm_actor(snapshot, self_change=False, touch=change is not None)
            return result

    def _monthly_base(
        self, w: Work, caller: Caller, fact: TrainerIdentityFact, month: date
    ) -> MonthlyBase:
        org, t = fact.organization_id, fact.trainer_id
        basis = w.workforce.projected_base(caller, fact, month.isoformat()[:7])
        general = (
            GeneralBase(
                basis.change_id,
                basis.revision,
                parse_month(basis.start_month),
                basis.planned_amount_won,
            )
            if basis
            else None
        )
        activity = general is None and (
            w.recordings.has_effective_training(org, t, month)
            or w.corrections.has_effective_performance(org, t, month)
        )
        return w.settlement.monthly_base(
            org, t, fact.home_branch_id, month, general, activity, w.iam.now()
        )

    def monthly_base(
        self, auth: str | None, t: UUID, m: str, *, expected_actor: UUID
    ) -> MonthlyBase:
        month = parse_month(m)
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, t)
            state = self._monthly_base(w, a.caller, fact, month)
            w.roles.confirm_actor(actor, self_change=False)
            return state

    def settlement_components(
        self,
        auth: str | None,
        t: UUID,
        m: str,
        offset: int,
        limit: int,
        snapshot: str | None,
        *,
        expected_actor: UUID,
    ) -> MonthlyReview:
        month = parse_month(m)
        if offset < 0 or not 1 <= limit <= 100 or (offset and not snapshot):
            raise Rejected(422, "invalid_request")
        with self.uow.open(consistent_read=True) as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, t)
            org = a.caller.organization_id
            if w.settlement.month_status(org, t, month) == "FINALIZED":
                review = MonthlyReview(
                    t,
                    month,
                    "finalized"
                    if w.settlement.original(org, t, month)
                    else "finalized_snapshot_unavailable",
                )
            else:
                payments = w.recordings.monthly_payments(org, t, month, offset, limit)
                if payments is None:
                    review = MonthlyReview(t, month, "history_unavailable")
                else:
                    base = self._monthly_base(w, a.caller, fact, month)
                    review = monthly_review(
                        base, payments, w.corrections.monthly_amounts(org, t, month)
                    )
            w.roles.confirm_actor(actor, self_change=False)
            if snapshot is not None and snapshot != review.snapshot:
                raise Rejected(409, "settlement_changed")
            return review

    def _closing_facts(
        self, w: Work, caller: Caller, fact: TrainerIdentityFact, month: date, now: datetime
    ) -> ClosingReview:
        org, t = fact.organization_id, fact.trainer_id
        if month >= now.astimezone(SEOUL).date().replace(day=1):
            return ClosingReview("blocked", ("month_not_ended",))
        try:
            moves, registration = w.audit.home_sources(org, t)
            homes = w.performances.home_evidence(fact, moves, registration, now)
            states = w.performances.state_evidence(fact, w.audit.state_sources(org, t), now)
            training = w.recordings.closing_training(org, t, month)
            support, other = w.corrections.closing_additional(org, t, month)
            branches = (
                {h.branch for h in homes}
                | {r.performed for r in training}
                | {a.branch for a in other}
            )
            names = w.organization.historical_branch_names(org, branches)
            payments = w.recordings.monthly_payments(org, t, month, 0, len(training) + 1)
            if payments is None:
                raise Rejected(409, "history_unconfirmed")
            base = self._monthly_base(w, caller, fact, month)
            events = w.settlement.base_events(org, t, month, 0, 1) if base.revision else ()
            review = closing_review(
                base,
                events[0] if events else None,
                payments,
                w.corrections.monthly_amounts(org, t, month),
                training,
                support,
                other,
                homes,
                states,
                names,
                now,
            )
        except Rejected as e:
            if e.detail in {"history_unconfirmed", "impact_unresolved"}:
                return ClosingReview("blocked", (e.detail,))
            raise
        if review.status == "ready" and review.facts is not None:
            return replace(
                review,
                review_token=w.settlement.review_token(
                    caller, fact.home_branch_id, t, month, review.facts
                ),
            )
        return review

    def settlement_closing(
        self, auth: str | None, t: UUID, m: str, *, expected_actor: UUID
    ) -> ClosingReview:
        month = parse_month(m)
        with self.uow.open(consistent_read=True) as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, t)
            if w.settlement.month_status(fact.organization_id, t, month) == "FINALIZED":
                result = w.settlement.original(fact.organization_id, t, month) or ClosingReview(
                    "legacy_finalized"
                )
            else:
                result = self._closing_facts(w, a.caller, fact, month, w.iam.now())
            w.roles.confirm_actor(actor, self_change=False)
            return replace(result, review_token=None) if result.status == "finalized" else result

    def finalize_settlement(
        self,
        auth: str | None,
        nonce: str | None,
        t: UUID,
        m: str,
        op: UUID,
        token: str,
        *,
        expected_actor: UUID,
    ) -> ClosingReview:
        month = parse_month(m)
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            fact = self._trainer_scope(w, caller, t, exclusive=True)
            old = w.settlement.original(fact.organization_id, t, month)
            if old:
                if old.operation_id != op or old.actor_id != caller.account_id:
                    raise Rejected(409, "settlement_finalized")
                if old.review_token != token:
                    raise Rejected(409, "operation_conflict")
                w.roles.confirm_actor(actor, self_change=False)
                return replace(old, review_token=None)
            w.settlement.lock_unfinalized_month(fact.organization_id, t, month)
            result = self._closing_facts(w, caller, fact, month, w.iam.now())
            if result.status != "ready" or result.facts is None:
                raise Rejected(409, result.reasons[0] if result.reasons else "settlement_changed")
            if result.review_token != token:
                raise Rejected(409, "settlement_changed")
            at = w.iam.now()
            if month >= at.astimezone(SEOUL).date().replace(day=1):
                raise Rejected(409, "month_not_ended")
            closed = w.settlement.seal(
                caller, fact.home_branch_id, t, month, op, token, result.facts, at
            )
            w.audit.append_settlement(
                SettlementConfirmed(fact.organization_id, op, caller.account_id, t, month, at)
            )
            final_at = w.roles.confirm_actor(actor, self_change=False, touch=True)
            if final_at < at:
                raise Rejected(409, "clock_conflict")
            return replace(closed, review_token=None)

    def monthly_base_events(
        self, auth: str | None, t: UUID, m: str, offset: int, limit: int, *, expected_actor: UUID
    ) -> tuple[MonthlyBaseEvent, ...]:
        month = parse_month(m)
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            self._trainer_scope(w, a.caller, t)
            events = w.settlement.base_events(a.caller.organization_id, t, month, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return events

    def monthly_base_operation(
        self,
        auth: str | None,
        t: UUID,
        m: str,
        op: UUID,
        *,
        expected_actor: UUID,
        close: bool = False,
        nonce: str | None = None,
    ) -> MonthlyBaseEvent | None:
        month = parse_month(m)
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            if close:
                w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            self._trainer_scope(w, a.caller, t)
            event = w.settlement.base_receipt(a.caller, t, month, op)
            changed = False
            if event is None:
                if close:
                    changed = w.settlement.close_base(a.caller, t, month, op)
                elif w.settlement.base_closed(a.caller, t, month, op):
                    raise Rejected(410, "operation_closed")
                else:
                    raise Rejected(404, "not_found")
            w.roles.confirm_actor(actor, self_change=False, touch=changed)
            return event

    def change_monthly_base(
        self,
        auth: str | None,
        nonce: str | None,
        t: UUID,
        m: str,
        cmd: MonthlyBaseCommand,
        *,
        expected_actor: UUID,
    ) -> MonthlyBaseEvent:
        month = parse_month(m)
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            fact = self._trainer_scope(w, caller, t)
            cmd = w.settlement.base_command(cmd)
            digest = w.settlement.base_digest(t, month, cmd)
            existing = w.settlement.base_receipt(caller, t, month, cmd.operation_id, digest)
            if existing:
                w.roles.confirm_actor(actor, self_change=False)
                return existing
            if w.settlement.base_closed(caller, t, month, cmd.operation_id):
                raise Rejected(410, "operation_closed")
            w.settlement.lock_unfinalized_month(caller.organization_id, t, month)
            state = self._monthly_base(w, caller, fact, month)
            event = w.settlement.change_monthly_base(
                caller, fact.home_branch_id, state, cmd, digest, w.iam.now()
            )
            w.audit.append_monthly_base(
                MonthlyBaseChanged(
                    caller.organization_id,
                    event.id,
                    caller.account_id,
                    t,
                    month,
                    event.revision,
                    event.recorded_at,
                )
            )
            clock = w.roles.confirm_actor(actor, self_change=False, touch=True)
            if cmd.kind == "set" and not can_specify_monthly_base(state.base_input, month, clock):
                raise Rejected(409, "settlement_basis_missing")
            return event

    def base_schedule(
        self, auth: str | None, trainer: UUID, query: BaseQuery, *, expected_actor: UUID
    ) -> BasePage:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            actor = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, trainer)
            state = w.workforce.base_snapshot(a.caller, trainer, query)
            if self._trainer_scope(w, a.caller, trainer) != fact:
                raise Rejected(409, "conflict")
            clock = w.roles.confirm_actor(actor, self_change=False)
            return w.workforce.base_page(state, query, clock)

    def base_history(
        self,
        auth: str | None,
        trainer: UUID,
        offset: int,
        limit: int,
        expected_ledger: int | None,
        expected_month: str | None,
        *,
        expected_actor: UUID,
    ) -> tuple[BaseSnapshot, BaseHistoryPage, datetime, str]:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            actor = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, trainer)
            head = w.workforce.base_head(a.caller, trainer)
            if offset < 0 or not 1 <= limit <= 100:
                raise Rejected(422, "invalid_request")
            history = w.audit.base_schedule_history(
                a.caller.organization_id, trainer, offset, limit
            )
            if self._trainer_scope(w, a.caller, trainer) != fact:
                raise Rejected(409, "conflict")
            clock = w.roles.confirm_actor(actor, self_change=False)
            current_month = w.workforce.base_history_token(
                head, offset, limit, expected_ledger, expected_month, clock
            )
            return head, history, clock, current_month

    def base_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> BaseResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            actor = w.roles.snapshot(a)
            target = w.workforce.base_operation_target(a.caller.organization_id, operation)
            if target is None:
                raise Rejected(404, "not_found")
            self._trainer_scope(w, a.caller, target)
            result = w.workforce.base_operation(a.caller, operation)
            if result is None:
                raise Rejected(404, "not_found")
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def change_base(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        request: BaseCommand,
        *,
        expected_actor: UUID,
    ) -> BaseResult:
        with self.uow.open() as w:
            a = w.iam.authenticate(auth, management=True, touch=False)
            if a.caller.account_id != expected_actor:
                raise Rejected(409, "actor_changed")
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            fact = self._trainer_scope(w, a.caller, trainer, exclusive=True)
            old = w.workforce.base_replay(a.caller, trainer, request)
            if old is not None:
                w.roles.confirm_actor(actor, self_change=False)
                return old
            prepared = w.workforce.prepare_base(a.caller, fact, request)
            if prepared.mutation.changed:
                w.audit.append_base_schedule(BaseScheduleEvent(**asdict(prepared.mutation)))
            if self._trainer_scope(w, a.caller, trainer) != fact:
                raise Rejected(409, "conflict")
            w.workforce.confirm_base(prepared, a.caller)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=prepared.mutation.changed)
            return w.workforce.seal_base(prepared, clock)

    def _catalog_actor(self, w: Work, auth: str | None, expected_actor: UUID) -> Authentication:
        a = w.iam.authenticate(auth, management=True, touch=False)
        if a.caller.account_id != expected_actor:
            raise Rejected(409, "actor_changed")
        w.iam.require_master(a.caller)
        return a

    def products(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> ProductPage:
        with self.uow.open() as w:
            a = self._catalog_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.catalog.list(a.caller, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def product(self, auth: str | None, ident: UUID, *, expected_actor: UUID) -> Product:
        with self.uow.open() as w:
            a = self._catalog_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.catalog.get(a.caller, ident)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def product_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> CatalogResult:
        with self.uow.open() as w:
            a = self._catalog_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.catalog.operation(a.caller, operation)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def change_product(
        self, auth: str | None, nonce: str | None, command: CatalogCommand, *, expected_actor: UUID
    ) -> CatalogResult:
        with self.uow.open() as w:
            a = self._catalog_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            result, mutation = w.catalog.change(a.caller, command)
            if mutation is not None:
                w.audit.append_product(ProductEvent(**asdict(mutation)))
            w.catalog.confirm(a.caller, result)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=mutation is not None)
            return w.catalog.seal(a.caller, result, clock)

    def _member_actor(self, w: Work, auth: str | None, expected_actor: UUID) -> Authentication:
        a, _ = self._current_principal(w, auth, management=True)
        if a.caller.account_id != expected_actor:
            raise Rejected(409, "actor_changed")
        return a

    def members(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> MemberPage:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.membership.list(a.caller, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def _trainer_member_actor(
        self, w: Work, auth: str | None, expected_actor: UUID
    ) -> tuple[Authentication, TrainerIdentityFact]:
        a, fact = self._current_principal(w, auth)
        if a.caller.account_id != expected_actor:
            raise Rejected(409, "actor_changed")
        if fact is None or not fact.active:
            raise Rejected(403, "forbidden")
        return a, fact

    def trainer_members(
        self,
        auth: str | None,
        offset: int,
        limit: int,
        exclude_zero: bool,
        *,
        expected_actor: UUID,
        query: str | None = None,
        nonce: str | None = None,
    ) -> TrainerMemberPage:
        with self.uow.open() as w:
            a, trainer = self._trainer_member_actor(w, auth, expected_actor)
            if query is not None:
                w.iam.csrf(a, nonce)
            snapshot = w.roles.snapshot(a)
            org = a.caller.organization_id
            ids = w.assignments.trainer_member_ids(org, trainer.trainer_id, exclude_zero)
            result = w.membership.trainer_members(org, ids, query, offset, limit)
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def _training_admin_actor(self, w: Work, auth: str | None, expected: UUID) -> Authentication:
        a = self._member_actor(w, auth, expected)
        if not (a.caller.master or a.caller.branch_id is not None):
            raise Rejected(403, "forbidden")
        return a

    def correction_month(
        self,
        auth: str | None,
        trainer: UUID,
        month: date,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> tuple[PerformanceState, ...]:
        if month.day != 1:
            raise Rejected(422, "invalid_request")
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            self._trainer_scope(w, a.caller, trainer)
            result = w.corrections.month(a.caller.organization_id, trainer, month, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def correction_detail(
        self,
        auth: str | None,
        trainer: UUID,
        record: UUID,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> PerformanceDetail:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            caller = a.caller
            org = caller.organization_id
            self._trainer_scope(w, caller, trainer)
            current = w.corrections.state(org, trainer, record)
            original = w.corrections.original(org, trainer, record)
            events = w.corrections.events(org, record, offset, limit)
            status, links, offer = w.corrections.links(org, record)
            visible = []
            for link in links:
                linked = w.workforce.lock_identity(org, link.trainer, exclusive=False)
                if caller.master or caller.branch_id == linked.home_branch_id:
                    visible.append(link)
            w.roles.confirm_actor(actor, self_change=False)
            return PerformanceDetail(current, original, events, tuple(visible), status, offer)

    def correction_offers(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> tuple[PerformanceOffer, ...]:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            caller = a.caller
            items = w.corrections.offers(
                caller.organization_id, None if caller.master else caller.branch_id, offset, limit
            )
            w.roles.confirm_actor(actor, self_change=False)
            return items

    def correction_destinations(
        self, auth: str | None, *, expected_actor: UUID
    ) -> tuple[Branch, ...]:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            branches = w.organization.recording_branches(a.caller.organization_id)
            w.roles.confirm_actor(actor, self_change=False)
            return branches

    def correction_operation(
        self,
        auth: str | None,
        trainer: UUID,
        op: UUID,
        *,
        expected_actor: UUID,
        close: bool = False,
        nonce: str | None = None,
    ) -> ActionReceipt | None:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            if close:
                w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            self._trainer_scope(w, caller, trainer)
            result = w.corrections.receipt(caller, trainer, op)
            changed = False
            if result is None:
                if close:
                    changed = w.corrections.close(caller, trainer, op)
                elif w.corrections.closed(caller, trainer, op):
                    raise Rejected(410, "operation_closed")
                else:
                    raise Rejected(404, "not_found")
            w.roles.confirm_actor(actor, self_change=False, touch=changed)
            return result

    def _performance_interval(
        self,
        w: Work,
        caller: Caller,
        fact: TrainerIdentityFact,
        cmd: PerformanceCommand,
        now: datetime,
        binding: bytes = b"",
    ) -> PerformanceInterval | PerformanceChoiceRequired:
        org = caller.organization_id
        trainer = fact.trainer_id
        moves, registration = w.audit.home_sources(org, trainer)
        history = w.performances.home_evidence(fact, moves, registration, now)
        names = w.organization.historical_branch_names(org, {r.branch for r in history})
        return w.performances.decide(caller, trainer, cmd, history, names, now, binding)

    def correct_performance(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        cmd: PerformanceAction,
        *,
        expected_actor: UUID,
    ) -> ActionReceipt | PerformanceChoiceRequired:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            org = caller.organization_id
            cmd = w.corrections.canonical(cmd)
            # Scope is checked before source/ticket lookup or a committed receipt is returned.
            ids = sorted({trainer, cmd.replacement_trainer or trainer})
            facts = {i: self._trainer_scope(w, caller, i) for i in ids}
            fact = facts[trainer]
            digest = w.corrections.digest(cmd, trainer)
            receipt = w.corrections.receipt(caller, trainer, cmd.operation_id, digest)
            if receipt:
                w.roles.confirm_actor(actor, self_change=False)
                return receipt
            if w.corrections.closed(caller, trainer, cmd.operation_id):
                raise Rejected(410, "operation_closed")
            new_fact = facts[cmd.replacement_trainer or trainer]
            now = w.iam.now()
            months = set()
            prior = None
            source = None
            if cmd.kind == "claim":
                assert cmd.offer_id is not None
                prior = w.corrections.offer(org, cmd.offer_id, dest=fact.home_branch_id)
                source_id, source_trainer = prior.source, prior.trainer
                if source_trainer == trainer:
                    raise Rejected(409, "target_unchanged")
            else:
                assert cmd.source_id is not None
                source_id, source_trainer = cmd.source_id, trainer
                source = w.corrections.state(org, trainer, source_id)
                if cmd.kind == "redirect":
                    assert cmd.offer_id is not None
                    prior = w.corrections.offer(org, cmd.offer_id, source=source_id)
                else:
                    if (
                        source.kind not in ("original", "edit")
                        or source.version != cmd.expected_version
                    ):
                        raise Rejected(409, "performance_changed")
                    months.add((trainer, source.record.month))
            if cmd.destination is not None:
                if cmd.destination not in w.organization.historical_branch_names(
                    org, {cmd.destination}
                ):
                    raise Rejected(404, "not_found")
                if cmd.destination == (prior.destination if prior else fact.home_branch_id):
                    raise Rejected(409, "destination_unchanged")
            if (
                cmd.kind == "edit"
                and source
                and (cmd.description, cmd.amount_won)
                == (source.record.description, source.record.amount_won)
            ):
                raise Rejected(409, "performance_unchanged")
            if cmd.occurred_on is not None:
                months.add((new_fact.trainer_id, cmd.occurred_on.replace(day=1)))
            for ident, month in sorted(months):
                w.settlement.require_unfinalized_month(org, ident, month)
            new_cmd = None
            interval = None
            if cmd.kind in ("claim", "replace"):
                assert cmd.occurred_on is not None and cmd.amount_won and cmd.description
                new_cmd = PerformanceCommand(
                    cmd.operation_id, cmd.occurred_on, cmd.description, cmd.amount_won, cmd.choice
                )
                binding = w.corrections.digest(replace(cmd, choice=None), trainer)
                timing = self._performance_interval(w, caller, new_fact, new_cmd, now, binding)
                if isinstance(timing, PerformanceChoiceRequired):
                    w.roles.confirm_actor(actor, self_change=False)
                    return timing
                interval = timing
                if (
                    source
                    and new_fact.trainer_id == source.record.trainer_id
                    and cmd.occurred_on == source.record.occurred_on
                    and interval.source.version == source.source_version
                ):
                    raise Rejected(409, "source_unchanged")
            for ident, month in sorted(months):
                w.settlement.lock_unfinalized_month(org, ident, month)
            at = w.iam.now()
            if (source and at < source.changed_at) or (prior and at < prior.created_at):
                raise Rejected(409, "clock_conflict")
            if new_cmd and interval:
                # A replacement always inserts a fresh registration before linking it.
                new = w.performances.save(caller, new_fact, new_cmd, interval, digest, at)
                w.audit.append_performance(
                    PerformanceSaved(org, new.id, caller.account_id, new_fact.trainer_id, at)
                )
            result = w.corrections.append(
                caller, fact, cmd, source_id, source_trainer, at, digest, prior
            )
            w.audit.append_performance_correction(
                PerformanceCorrected(org, cmd.operation_id, caller.account_id, at)
            )
            w.roles.confirm_actor(actor, self_change=False, touch=True)
            return result

    def performance_month(
        self,
        auth: str | None,
        trainer: UUID,
        month: date,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> tuple[PerformanceReceipt, ...]:
        if month.day != 1:
            raise Rejected(422, "invalid_request")
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            self._trainer_scope(w, a.caller, trainer)
            result = w.performances.month(a.caller.organization_id, trainer, month, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def performance_operation(
        self,
        auth: str | None,
        trainer: UUID,
        operation: UUID,
        *,
        expected_actor: UUID,
        close: bool = False,
        nonce: str | None = None,
    ) -> PerformanceReceipt | None:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            if close:
                w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            self._trainer_scope(w, caller, trainer)
            receipt = w.performances.receipt(caller, trainer, operation)
            changed = False
            if receipt is None:
                if close:
                    changed = w.performances.close(caller, trainer, operation)
                elif w.performances.closed(caller, trainer, operation):
                    raise Rejected(410, "operation_closed")
                else:
                    raise Rejected(404, "not_found")
            w.roles.confirm_actor(actor, self_change=False, touch=changed)
            return receipt

    def register_performance(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        cmd: PerformanceCommand,
        *,
        expected_actor: UUID,
    ) -> PerformanceChoiceRequired | PerformanceReceipt:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            org = caller.organization_id
            fact = self._trainer_scope(w, caller, trainer)
            cmd = w.performances.canonical(cmd)
            digest = w.performances.digest(cmd, trainer)
            existing = w.performances.receipt(caller, trainer, cmd.operation_id, digest)
            if existing:
                w.roles.confirm_actor(actor, self_change=False)
                return existing
            if w.performances.closed(caller, trainer, cmd.operation_id):
                raise Rejected(410, "operation_closed")
            month = cmd.occurred_on.replace(day=1)
            w.settlement.require_unfinalized_month(org, trainer, month)
            now = w.iam.now()
            interval = self._performance_interval(w, caller, fact, cmd, now)
            if isinstance(interval, PerformanceChoiceRequired):
                w.roles.confirm_actor(actor, self_change=False)
                return interval
            w.settlement.lock_unfinalized_month(org, trainer, month)
            receipt = w.performances.save(caller, fact, cmd, interval, digest, w.iam.now())
            w.audit.append_performance(
                PerformanceSaved(org, receipt.id, caller.account_id, trainer, receipt.recorded_at)
            )
            w.roles.confirm_actor(actor, self_change=False, touch=True)
            return receipt

    def support_pay_trainers(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> TrainerPage:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.workforce.list(a.caller, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def support_pay_classes(
        self,
        auth: str | None,
        trainer: UUID,
        month: date,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> tuple[ManagedSupportClass, ...]:
        if month.day != 1:
            raise Rejected(422, "invalid_request")
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            self._trainer_scope(w, a.caller, trainer)
            org = a.caller.organization_id
            rows = w.cancellations.support_for_month(org, trainer, month, offset, limit)
            amounts = w.support_amounts.current(org, [r.id for r in rows])
            items = []
            for r in rows:
                current = amounts.get(r.id)
                items.append(
                    ManagedSupportClass(
                        r.id,
                        r.member_id,
                        r.performed_branch,
                        r.slot_start,
                        "cancelled" if r.cancelled else "entered" if current else "pending",
                        current[0] if current else 0,
                        current[1] if current and not r.cancelled else None,
                    )
                )
            w.roles.confirm_actor(actor, self_change=False)
            return tuple(items)

    def support_pay_history(
        self,
        auth: str | None,
        trainer: UUID,
        session_id: UUID,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> tuple[SupportAmountHistory, ...]:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            self._trainer_scope(w, a.caller, trainer)
            w.cancellations.support_training(a.caller.organization_id, trainer, session_id)
            result = w.support_amounts.history(a.caller.organization_id, session_id, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def support_pay_status(
        self,
        auth: str | None,
        trainer: UUID,
        session_id: UUID,
        operation: UUID,
        expected: int,
        *,
        expected_actor: UUID,
    ) -> str:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            caller = a.caller
            self._trainer_scope(w, caller, trainer)
            source = w.cancellations.support_training(caller.organization_id, trainer, session_id)
            saved = w.support_amounts.receipt(caller, trainer, operation)
            if saved is not None:
                if saved.session_id != session_id:
                    raise Rejected(404, "not_found")
                status = "recorded"
            else:
                current = w.support_amounts.current(caller.organization_id, [session_id]).get(
                    session_id
                )
                status = (
                    "superseded"
                    if source.cancelled or (current and current[0] > expected)
                    else "pending"
                )
            w.roles.confirm_actor(actor, self_change=False)
            return status

    def support_pay_receipt(
        self, auth: str | None, trainer: UUID, operation: UUID, *, expected_actor: UUID
    ) -> SupportAmount:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            self._trainer_scope(w, a.caller, trainer)
            result = w.support_amounts.receipt(a.caller, trainer, operation)
            w.roles.confirm_actor(actor, self_change=False)
            if result is None:
                raise Rejected(404, "not_found")
            return result

    def save_support_pay(
        self,
        auth: str | None,
        nonce: str | None,
        trainer: UUID,
        session_id: UUID,
        command: SupportAmountChange,
        *,
        expected_actor: UUID,
    ) -> SupportAmount:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            fact = self._trainer_scope(w, caller, trainer)
            command = w.support_amounts.canonical(command)
            digest = w.support_amounts.digest(trainer, session_id, command)
            source = w.cancellations.support_training(caller.organization_id, trainer, session_id)
            existing = w.support_amounts.receipt(caller, trainer, command.operation_id, digest)
            if existing:
                w.roles.confirm_actor(actor, self_change=False)
                return existing
            if source.cancelled:
                raise Rejected(409, "training_cancelled")
            w.settlement.lock_unfinalized_month(caller.organization_id, trainer, source.month)
            result = w.support_amounts.save(
                caller,
                fact,
                session_id,
                source.month,
                source.performed_branch,
                source.recorded_at,
                command,
                digest,
                w.iam.now(),
            )
            w.audit.append_support_amount(
                SupportAmountSaved(
                    caller.organization_id,
                    session_id,
                    result.version,
                    result.operation_id,
                    caller.account_id,
                    result.recorded_at,
                )
            )
            w.roles.confirm_actor(actor, self_change=False, touch=True)
            return result

    def cancellation_branches(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> BranchPage:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.organization.list_branches(a.caller, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def managed_training(
        self,
        auth: str | None,
        branch: UUID,
        day: date,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> tuple[ManagedTraining, ...]:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            w.organization.get_branch(a.caller, branch)
            result = w.cancellations.day(a.caller.organization_id, branch, day, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def cancellation_receipt(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> CancellationReceipt:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.cancellations.receipt(a.caller, operation)
            w.roles.confirm_actor(actor, self_change=False)
            if result is None:
                raise Rejected(404, "not_found")
            return result

    def cancel_training(
        self,
        auth: str | None,
        nonce: str | None,
        operation: UUID,
        session_id: UUID,
        reason: str,
        *,
        expected_actor: UUID,
    ) -> CancellationReceipt:
        with self.uow.open() as w:
            a = self._training_admin_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            caller = a.caller
            if any(unicodedata.category(c) in {"Cc", "Cs"} for c in reason):
                raise Rejected(422, "invalid_request")
            reason = reason.strip()
            if not 1 <= len(reason) <= 200:
                raise Rejected(422, "invalid_request")
            target = w.cancellations.target(caller, session_id)
            previous = w.cancellations.receipt(caller, operation, session_id, reason)
            if previous is not None:
                w.roles.confirm_actor(actor, self_change=False)
                return previous
            if target.cancelled:
                raise Rejected(409, "training_already_cancelled")
            w.cancellations.lock_pass(caller.organization_id, target.pass_id)
            w.settlement.lock_unfinalized_month(
                caller.organization_id, target.trainer_id, target.month
            )
            result = w.cancellations.cancel(caller, target, operation, reason, w.iam.now())
            w.support_amounts.void(
                caller.organization_id, session_id, operation, result.cancelled_at
            )
            w.audit.append_cancellation(
                CancelledTraining(
                    caller.organization_id,
                    operation,
                    session_id,
                    caller.account_id,
                    "MASTER" if caller.master else "BRANCH_ADMIN",
                    target.performed_branch,
                    reason,
                    result.cancelled_at,
                )
            )
            w.roles.confirm_actor(actor, self_change=False, touch=True)
            return result

    def training_branches(self, auth: str | None, *, expected_actor: UUID) -> tuple[Branch, ...]:
        with self.uow.open() as w:
            a, _ = self._trainer_member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.organization.recording_branches(a.caller.organization_id)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def training_receipt(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> TrainingReceipt:
        with self.uow.open() as w:
            a, trainer = self._trainer_member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.recordings.receipt(
                a.caller.organization_id, a.caller.account_id, trainer.trainer_id, operation, None
            )
            closed = result is None and w.recordings.operation_closed(
                a.caller.organization_id, a.caller.account_id, trainer.trainer_id, operation
            )
            w.roles.confirm_actor(actor, self_change=False)
            if closed:
                raise Rejected(410, "operation_closed")
            if result is None:
                raise Rejected(404, "not_found")
            return result

    def close_training_operation(
        self,
        auth: str | None,
        nonce: str | None,
        operation: UUID,
        *,
        expected_actor: UUID,
    ) -> TrainingReceipt | None:
        with self.uow.open() as w:
            a, trainer = self._trainer_member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            snapshot = w.roles.snapshot(a)
            org, account = a.caller.organization_id, a.caller.account_id
            result = w.recordings.receipt(org, account, trainer.trainer_id, operation, None)
            changed = result is None and w.recordings.close_operation(
                org, account, trainer.trainer_id, operation
            )
            w.roles.confirm_actor(snapshot, self_change=False, touch=changed)
            return result

    def record_training(
        self,
        auth: str | None,
        nonce: str | None,
        command: TrainingCommand,
        *,
        expected_actor: UUID,
    ) -> TrainingReceipt | TrainingOrderRequired | SeparateTrainingRequired:
        requested = slot_start(command)
        digest = command_digest(command)
        with self.uow.open() as w:
            a, trainer = self._trainer_member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            org, account = a.caller.organization_id, a.caller.account_id
            trainer_id = trainer.trainer_id
            existing = w.recordings.receipt(org, account, trainer_id, command.operation_id, digest)
            if existing is not None:
                w.roles.confirm_actor(actor, self_change=False)
                return existing
            if w.recordings.operation_closed(org, account, trainer_id, command.operation_id):
                raise Rejected(410, "operation_closed")
            now = w.iam.now()
            if requested >= now:
                raise Rejected(422, "training_in_future")

            prior = w.recordings.prior_training(
                org, trainer_id, command.member_id, command.performed_branch, requested
            )
            if prior is not None:
                expected = separate_confirmation(command, org, account, trainer_id, prior.digest)
                if command.separate_confirmation != expected:
                    w.roles.confirm_actor(actor, self_change=False)
                    return SeparateTrainingRequired(prior.count, prior.latest_recorded_at, expected)
            elif command.separate_confirmation is not None:
                raise Rejected(409, "separate_confirmation_changed")

            branch, origin = w.organization.recording_branch(org, command.performed_branch)
            origin = origin or w.audit.recording_branch_origin(org, command.performed_branch)
            if origin is None:
                raise Rejected(409, "history_unconfirmed")
            passes = w.recordings.passes_for_training(
                org, command.member_id, requested, min(now, requested + timedelta(minutes=30))
            )
            support = w.recordings.support_for_training(org, command.member_id, trainer_id)
            if not (
                any(fact.value for fact in support)
                or any(fact.value == trainer_id for p in passes for fact in p.assignment)
            ):
                raise Rejected(404, "not_found")
            participating = w.workforce.recording_trainer(trainer)
            facts = RecordingFacts(
                trainer_id,
                w.membership.recording_member(org, command.member_id),
                participating,
                branch_history(
                    origin,
                    branch.active,
                    w.audit.branch_operating_history(org, command.performed_branch),
                ),
                passes,
                support,
            )
            answer = choose_training(command, facts, now, (org, account, trainer_id))
            if isinstance(answer, TrainingOrderRequired):
                w.roles.confirm_actor(actor, self_change=False)
                return answer
            return self._store_training(w, command, actor, facts, answer, requested, digest, prior)

    def _store_training(
        self,
        w: Work,
        command: TrainingCommand,
        actor: RoleActorSnapshot,
        facts: RecordingFacts,
        answer: ConfirmedTraining,
        requested: datetime,
        digest: bytes,
        prior: PriorTraining | None,
    ) -> TrainingReceipt:
        caller = actor.authentication.caller
        month = command.day.replace(day=1)
        w.settlement.lock_unfinalized_month(caller.organization_id, facts.trainer_id, month)
        # Registration and cancellation lock the consumed Pass before this Trainer/month.
        # A cancellation can change the confirmed set while selection waits on either lock.
        latest = w.recordings.prior_training(
            caller.organization_id,
            facts.trainer_id,
            command.member_id,
            command.performed_branch,
            requested,
        )
        if latest != prior:
            raise Rejected(409, "separate_confirmation_changed")
        recorded = w.iam.now()
        if recorded < answer.start_before:
            raise Rejected(409, "clock_conflict")
        plan = answer.plan
        config = facts.trainer.compensation
        amount = (
            session_payment(plan.selected, config.rate_percent, config.fixed_amount_won)
            if plan.trainer_home == command.performed_branch
            else None
        )
        entry = TrainingRecord(
            command.operation_id,
            caller.organization_id,
            caller.account_id,
            facts.trainer_id,
            command.member_id,
            plan.member_version,
            plan.trainer_home,
            plan.member_home,
            command.performed_branch,
            month,
            requested,
            answer.start_from,
            answer.start_before,
            recorded,
            digest,
            answer.evidence,
            prior.count if prior else 0,
            prior.digest if prior else None,
            config.compensation_version,
            config.rate_percent,
            config.fixed_amount_won,
        )
        receipt = w.recordings.record(entry, plan.selected, amount)
        w.audit.append_training(
            RecordedTraining(
                caller.organization_id,
                receipt.id,
                caller.account_id,
                facts.trainer_id,
                command.performed_branch,
                recorded,
                answer.evidence,
            )
        )
        w.roles.confirm_actor(actor, self_change=False, touch=True)
        return receipt

    def trainer_member(
        self, auth: str | None, ident: UUID, *, expected_actor: UUID
    ) -> TrainerMember:
        with self.uow.open() as w:
            a, trainer = self._trainer_member_actor(w, auth, expected_actor)
            snapshot = w.roles.snapshot(a)
            org = a.caller.organization_id
            if not w.assignments.trainer_can_view_member(org, trainer.trainer_id, ident):
                raise Rejected(404, "not_found")
            result = w.membership.trainer_member(org, ident)
            w.roles.confirm_actor(snapshot, self_change=False)
            return result

    def member_branches(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> tuple[AssignmentCandidate, ...]:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.organization.member_assignment_candidates(a.caller, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def member(self, auth: str | None, ident: UUID, *, expected_actor: UUID) -> Member:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.membership.get(a.caller, ident)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def member_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> MemberResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.membership.operation(a.caller, operation)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def change_member(
        self, auth: str | None, nonce: str | None, command: MemberCommand, *, expected_actor: UUID
    ) -> MemberResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            result, mutation = w.membership.change(a.caller, command)
            if mutation is not None:
                w.audit.append_member(MemberEvent(**asdict(mutation)))
            w.membership.confirm(a.caller, result)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=mutation is not None)
            return w.membership.seal(a.caller, result, clock)

    def member_home_candidates(
        self, auth: str | None, ident: UUID, offset: int, limit: int, *, expected_actor: UUID
    ) -> tuple[AssignmentCandidate, ...]:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.membership.home_candidates(a.caller, ident, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def member_home_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> MemberMoveAck:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.membership.move_operation(a.caller, operation)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def move_member_home(
        self, auth: str | None, nonce: str | None, command: MemberCommand, *, expected_actor: UUID
    ) -> MemberMoveAck:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            ack, mutation, proof = w.membership.move_home(a.caller, command)
            if mutation is not None:
                w.audit.append_member(MemberEvent(**asdict(mutation)))
            w.membership.confirm_move(a.caller, ack, proof)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=mutation is not None)
            return w.membership.seal_move(a.caller, ack, clock)

    def pass_branches(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> tuple[AssignmentCandidate, ...]:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.organization.issue_branches(a.caller, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def pass_members(
        self,
        auth: str | None,
        nonce: str | None,
        branch: UUID,
        query: str,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> IssueMemberPage:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            w.iam.csrf(a, nonce)
            result = w.membership.issue_search(a.caller, branch, query, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def pass_choices(
        self,
        auth: str | None,
        branch: UUID,
        kind: str,
        offset: int,
        limit: int,
        *,
        expected_actor: UUID,
    ) -> ProductPage | IssueTrainerPage:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            fact = w.organization.lock_member_branch(a.caller, branch)
            if not fact.active:
                raise Rejected(409, "branch_inactive")
            if kind == "products":
                result: ProductPage | IssueTrainerPage = w.catalog.issue_products(
                    a.caller, branch, offset, limit
                )
            else:
                trainers = w.workforce.issue_trainers(a.caller, offset, limit)
                result = replace(
                    trainers,
                    items=tuple(
                        replace(
                            t,
                            home_branch_name=w.organization.issue_home(
                                a.caller, branch, t.home_branch_id
                            ).name,
                        )
                        for t in trainers.items
                    ),
                )
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def pass_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> IssueResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.passes.operation(a.caller, operation)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def issue_pass(
        self, auth: str | None, nonce: str | None, command: IssueCommand, *, expected_actor: UUID
    ) -> IssueResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            replay = w.passes.replay(a.caller, command)
            if replay is not None:
                w.roles.confirm_actor(actor, self_change=False)
                return replay
            branch = w.organization.lock_member_branch(a.caller, command.issued_branch_id)
            if not branch.active:
                raise Rejected(409, "branch_inactive")
            member = w.membership.issue_member(a.caller, branch.branch_id, command.member_id)
            trainer = w.workforce.issue_trainer(a.caller, command.trainer_id)
            product = w.catalog.issue_product(a.caller, branch.branch_id, command.product_id)
            if (
                branch.version != command.expected_branch_version
                or member.version != command.expected_member_version
                or trainer.version != command.expected_trainer_version
                or product.version != command.expected_product_version
            ):
                raise Rejected(409, "conflict")
            result, mutation = w.passes.issue(a.caller, command, product)
            w.audit.append_pass_issue(PassIssued(**asdict(mutation)))
            if (
                w.organization.lock_member_branch(a.caller, branch.branch_id) != branch
                or w.membership.issue_member(a.caller, branch.branch_id, member.id) != member
                or w.workforce.issue_trainer(a.caller, trainer.trainer_id) != trainer
                or w.catalog.issue_product(a.caller, branch.branch_id, product.id) != product
            ):
                raise Rejected(409, "conflict")
            w.passes.confirm(a.caller, result)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=True)
            # The final successful proof time is the immutable issuance-completion time.
            w.audit.seal_pass_issue(a.caller.organization_id, result.operation_id, clock)
            sealed = w.passes.seal(a.caller, result, clock)
            w.pass_states.initialize(a.caller.organization_id, sealed.pass_record.id)
            w.adjustments.initialize(a.caller.organization_id, sealed.pass_record.id)
            w.assignments.initialize(a.caller.organization_id, sealed.pass_record.id)
            return sealed

    def managed_passes(
        self, auth: str | None, offset: int, limit: int, *, expected_actor: UUID
    ) -> PassStatePage:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.pass_states.list(a.caller, offset, limit)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def managed_pass(self, auth: str | None, ident: UUID, *, expected_actor: UUID) -> PassState:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.pass_states.get(a.caller, ident)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def pass_state_operation(
        self, auth: str | None, ident: UUID, *, expected_actor: UUID
    ) -> PassStateResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.pass_states.operation(a.caller, ident)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def change_pass_state(
        self,
        auth: str | None,
        nonce: str | None,
        command: PassStateCommand,
        *,
        expected_actor: UUID,
    ) -> PassStateResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            replay = w.pass_states.replay(a.caller, command)
            if replay is not None:
                w.roles.confirm_actor(actor, self_change=False)
                return replay
            result, mutation = w.pass_states.change(a.caller, command)
            if mutation is not None:
                w.audit.append_pass_state(PassStateChanged(**asdict(mutation)))
            w.pass_states.confirm(a.caller, result)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=mutation is not None)
            if mutation is not None:
                w.audit.seal_pass_state(a.caller.organization_id, result.operation_id, clock)
            return w.pass_states.seal(a.caller, result, clock)

    def adjustment_operation(
        self, auth: str | None, ident: UUID, *, expected_actor: UUID
    ) -> AdjustmentResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            result = w.adjustments.operation(a.caller, ident)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def adjust_pass(
        self,
        auth: str | None,
        nonce: str | None,
        command: AdjustmentCommand,
        *,
        expected_actor: UUID,
    ) -> AdjustmentResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            replay = w.adjustments.replay(a.caller, command)
            if replay is not None:
                w.roles.confirm_actor(actor, self_change=False)
                return replay
            state = w.pass_states.get(a.caller, command.pass_id)
            result, mutation = w.adjustments.change(a.caller, command, state)
            if mutation is not None:
                w.audit.append_adjustment(PassAdjusted(**asdict(mutation)))
            w.adjustments.confirm(a.caller, result)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=mutation is not None)
            if mutation is not None:
                w.audit.seal_adjustment(a.caller.organization_id, result.operation_id, clock)
            return w.adjustments.seal(a.caller, result, clock)

    def _assignment_context(self, w: Work, caller: Caller, member: UUID) -> AssignmentContext:
        fact = w.membership.assignment_member(caller, member)
        return AssignmentContext(fact.id, fact.version, fact.home_branch_id)

    def _assignment_label(
        self, w: Work, caller: Caller, context: AssignmentContext, item: AssignmentPass
    ) -> AssignmentPass:
        trainer = w.workforce.assignment_trainer(
            caller, item.assignment.trainer_id, require_active=False
        )
        _, home = w.organization.lock_member_home_pair(
            caller, context.home_branch_id, trainer.home_branch_id
        )
        return replace(
            item,
            trainer_name=trainer.name,
            trainer_home_branch_id=trainer.home_branch_id,
            trainer_home_name=home.name,
            trainer_active=trainer.active,
            trainer_version=trainer.version,
        )

    def member_passes(
        self, auth: str | None, member: UUID, offset: int, limit: int, *, expected_actor: UUID
    ) -> AssignmentPassPage:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            context = self._assignment_context(w, a.caller, member)
            page = w.assignments.list(a.caller, context, offset, limit)
            result = replace(
                page,
                items=tuple(self._assignment_label(w, a.caller, context, p) for p in page.items),
            )
            if self._assignment_context(w, a.caller, member) != context:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def member_pass(
        self, auth: str | None, member: UUID, ident: UUID, *, expected_actor: UUID
    ) -> AssignmentPassDetail:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            context = self._assignment_context(w, a.caller, member)
            result = self._assignment_label(
                w, a.caller, context, w.assignments.get(a.caller, context, ident)
            )
            if self._assignment_context(w, a.caller, member) != context:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(actor, self_change=False)
            return AssignmentPassDetail(result, context.member_version)

    def assignment_candidates(
        self, auth: str | None, member: UUID, offset: int, limit: int, *, expected_actor: UUID
    ) -> tuple[IssueTrainerPage, int]:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            context = self._assignment_context(w, a.caller, member)
            page = w.workforce.assignment_candidates(a.caller, offset, limit)
            items = []
            for t in page.items:
                _, home = w.organization.lock_member_home_pair(
                    a.caller, context.home_branch_id, t.home_branch_id
                )
                items.append(replace(t, home_branch_name=home.name))
            if self._assignment_context(w, a.caller, member) != context:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(actor, self_change=False)
            return replace(page, items=tuple(items)), context.member_version

    def assignment_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> AssignmentResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            member = w.assignments.operation_member(a.caller, operation)
            if member is None:
                raise Rejected(404, "not_found")
            context = self._assignment_context(w, a.caller, member)
            result = w.assignments.operation(a.caller, context, operation)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def assign_trainer(
        self,
        auth: str | None,
        nonce: str | None,
        command: AssignmentCommand,
        *,
        expected_actor: UUID,
    ) -> AssignmentResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            owned = w.assignments.operation_member(a.caller, command.operation_id)
            if owned is not None:
                context = self._assignment_context(w, a.caller, owned)
                result = w.assignments.replay(a.caller, context, command)
                assert result is not None
                w.roles.confirm_actor(actor, self_change=False)
                return result
            context = self._assignment_context(w, a.caller, command.member_id)
            # Check the real Pass→Member relation before target metadata is consumed.
            w.assignments.get(a.caller, context, command.pass_id)
            trainer = w.workforce.assignment_trainer(
                a.caller, command.trainer_id, require_active=True
            )
            result, mutation = w.assignments.change(a.caller, context, command, trainer.version)
            if mutation is not None:
                w.audit.append_assignment(PassAssigned(**asdict(mutation)))
            if self._assignment_context(w, a.caller, command.member_id) != context:
                raise Rejected(409, "conflict")
            if (
                w.workforce.assignment_trainer(a.caller, command.trainer_id, require_active=True)
                != trainer
            ):
                raise Rejected(409, "conflict")
            w.assignments.confirm(a.caller, context, result)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=mutation is not None)
            if mutation is not None:
                w.audit.seal_assignment(a.caller.organization_id, result.operation_id, clock)
            return w.assignments.seal(a.caller, result, clock)

    def _support_context(self, w: Work, caller: Caller, member: UUID) -> SupportContext:
        fact = w.membership.assignment_member(caller, member)
        return SupportContext(fact.id, fact.version, fact.home_branch_id, fact.active)

    def _support_entry(self, w: Work, caller: Caller, snapshot: SupportSnapshot) -> SupportEntry:
        trainer = w.workforce.assignment_trainer(caller, snapshot.trainer_id, require_active=False)
        return SupportEntry(snapshot, trainer.name, trainer.active, trainer.version)

    def member_supports(
        self, auth: str | None, member: UUID, offset: int, limit: int, *, expected_actor: UUID
    ) -> SupportPage:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            context = self._support_context(w, a.caller, member)
            rows, total = w.supports.list(a.caller, context, offset, limit)
            result = SupportPage(
                tuple(self._support_entry(w, a.caller, r) for r in rows),
                total,
                context.member_version,
            )
            if self._support_context(w, a.caller, member) != context:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def member_support(
        self, auth: str | None, member: UUID, trainer: UUID, *, expected_actor: UUID
    ) -> SupportDetail:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            context = self._support_context(w, a.caller, member)
            # Actual same-org Trainer is required even for a virtual never-granted pair.
            fact = w.workforce.assignment_trainer(a.caller, trainer, require_active=False)
            result = SupportDetail(
                SupportEntry(
                    w.supports.get(a.caller, context, trainer), fact.name, fact.active, fact.version
                ),
                context.member_version,
            )
            if self._support_context(w, a.caller, member) != context:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def support_candidates(
        self, auth: str | None, member: UUID, offset: int, limit: int, *, expected_actor: UUID
    ) -> SupportCandidates:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            context = self._support_context(w, a.caller, member)
            page = w.workforce.assignment_candidates(a.caller, offset, limit)
            result = SupportCandidates(
                tuple(SupportCandidate(t.id, t.name, t.version) for t in page.items)
                if context.active
                else (),
                page.total if context.active else 0,
                context.member_version,
            )
            if self._support_context(w, a.caller, member) != context:
                raise Rejected(409, "conflict")
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def support_operation(
        self, auth: str | None, operation: UUID, *, expected_actor: UUID
    ) -> SupportResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            actor = w.roles.snapshot(a)
            member = w.supports.operation_member(a.caller, operation)
            if member is None:
                raise Rejected(404, "not_found")
            context = self._support_context(w, a.caller, member)
            result = w.supports.operation(a.caller, context, operation)
            w.roles.confirm_actor(actor, self_change=False)
            return result

    def change_support(
        self, auth: str | None, nonce: str | None, command: SupportCommand, *, expected_actor: UUID
    ) -> SupportResult:
        with self.uow.open() as w:
            a = self._member_actor(w, auth, expected_actor)
            w.iam.csrf(a, nonce)
            actor = w.roles.snapshot(a)
            owned = w.supports.operation_member(a.caller, command.operation_id)
            if owned is not None:
                context = self._support_context(w, a.caller, owned)
                result = w.supports.replay(a.caller, context, command)
                assert result is not None
                w.roles.confirm_actor(actor, self_change=False)
                return result
            # Installation→current Branch→Member→Trainer→pair is the normal command order.
            context = self._support_context(w, a.caller, command.member_id)
            trainer = w.workforce.assignment_trainer(
                a.caller, command.trainer_id, require_active=command.desired_granted
            )
            if command.desired_granted and not context.active:
                raise Rejected(409, "member_inactive")
            result, mutation = w.supports.change(a.caller, context, command, trainer.version)
            if mutation is not None:
                w.audit.append_support(SupportChanged(**asdict(mutation)))
            if self._support_context(w, a.caller, command.member_id) != context:
                raise Rejected(409, "conflict")
            current = w.workforce.assignment_trainer(
                a.caller, command.trainer_id, require_active=command.desired_granted
            )
            if command.desired_granted and current != trainer:
                raise Rejected(409, "conflict")
            w.supports.confirm(a.caller, context, result)
            clock = w.roles.confirm_actor(actor, self_change=False, touch=mutation is not None)
            if mutation is not None:
                w.audit.seal_support(a.caller.organization_id, result.operation_id, clock)
            return w.supports.seal(a.caller, result, clock)
