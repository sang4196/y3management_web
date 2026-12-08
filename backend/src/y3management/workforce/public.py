"""Immutable Workforce contracts; no phone or money in identity facts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID

from y3management.contracts import HistoryFact
from y3management.iam.public import Caller
from y3management.organization.public import ScopedBranchFact


@dataclass(frozen=True, repr=False)
class RegisterTrainer:
    operation_id: UUID
    name: str
    phone: str
    home_branch_id: UUID
    rate_percent: int
    fixed_amount_won: str
    base_salary_won: str
    base_salary_start_month: str


@dataclass(frozen=True)
class TrainerIdentityFact:
    trainer_id: UUID
    organization_id: UUID
    home_branch_id: UUID
    active: bool
    version: int


@dataclass(frozen=True)
class ManagedTrainer:
    id: UUID
    name: str
    home_branch_id: UUID
    active: bool
    version: int


@dataclass(frozen=True)
class TrainerPage:
    items: tuple[ManagedTrainer, ...]
    total: int


@dataclass(frozen=True, repr=False)
class InitialValues:
    rate: int
    fixed: str
    base: str
    month: date


@dataclass(frozen=True)
class RegistrationResult:
    operation_id: UUID
    trainer: ManagedTrainer
    created: bool


@dataclass(frozen=True, repr=False)
class SupportAmount:
    session_id: UUID
    operation_id: UUID
    version: int
    amount_won: str
    actor_id: UUID
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class SupportAmountChange:
    operation_id: UUID
    expected_version: int
    amount_won: str
    reason: str


@dataclass(frozen=True, repr=False)
class SupportAmountHistory:
    version: int
    before_won: str | None
    amount_won: str
    actor_id: UUID
    actor_role: str
    home_branch: UUID
    reason: str
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class ManagedSupportClass:
    id: UUID
    member_id: UUID
    performed_branch: UUID
    slot_start: datetime
    status: Literal["pending", "entered", "cancelled"]
    version: int
    amount_won: str | None


@dataclass(frozen=True, repr=False)
class PerformanceCommand:
    operation_id: UUID
    occurred_on: date
    description: str
    amount_won: str
    choice: str | None = None


@dataclass(frozen=True, repr=False)
class HomeEvidence:
    at: datetime
    version: int
    branch: UUID
    origin: str | None
    movement: UUID | None


@dataclass(frozen=True, repr=False)
class PerformanceInterval:
    source: HomeEvidence
    begin: datetime
    end: datetime
    end_move: UUID | None
    explicit: bool
    branch_name: str


@dataclass(frozen=True)
class PerformanceOption:
    key: str
    branch: UUID
    branch_name: str
    begin: datetime
    end: datetime
    start_kind: str


@dataclass(frozen=True)
class PerformanceChoiceRequired:
    options: tuple[PerformanceOption, ...]


@dataclass(frozen=True, repr=False)
class PerformanceReceipt:
    id: UUID
    trainer_id: UUID
    occurred_on: date
    month: date
    description: str
    amount_won: str
    cost_branch: UUID
    cost_branch_name: str
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class PerformanceAction:
    operation_id: UUID
    kind: Literal["edit", "cancel", "replace", "offer", "claim", "redirect"]
    source_id: UUID | None = None
    expected_version: int | None = None
    reason: str | None = None
    description: str | None = None
    amount_won: str | None = None
    occurred_on: date | None = None
    replacement_trainer: UUID | None = None
    destination: UUID | None = None
    offer_id: UUID | None = None
    choice: str | None = None


@dataclass(frozen=True, repr=False)
class PerformanceState:
    record: PerformanceReceipt
    version: int
    kind: str
    source_version: int
    changed_at: datetime


@dataclass(frozen=True)
class ActionReceipt:
    operation_id: UUID
    kind: str


@dataclass(frozen=True)
class PerformanceOffer:
    id: UUID
    destination: UUID


@dataclass(frozen=True)
class OfferSource:
    id: UUID
    source: UUID
    trainer: UUID
    destination: UUID
    created_at: datetime
    kind: str


@dataclass(frozen=True)
class PerformanceLink:
    trainer: UUID
    record: UUID


@dataclass(frozen=True, repr=False)
class PerformanceEvent:
    version: int | None
    kind: str
    before_description: str
    before_won: str
    after_description: str | None
    after_won: str | None
    reason: str
    destination: UUID | None
    prior_destination: UUID | None
    actor: UUID
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class PerformanceDetail:
    state: PerformanceState
    original: PerformanceReceipt
    events: tuple[PerformanceEvent, ...]
    linked: tuple[PerformanceLink, ...]
    replacement_status: str | None
    open_offer: PerformanceOffer | None


@dataclass(frozen=True, repr=False)
class AdditionalAmounts:
    support_count: int
    support_won: str
    other_count: int
    other_won: str


@dataclass(frozen=True, repr=False)
class ClosingSupport:
    session_id: UUID
    revision: int
    operation: UUID
    amount_won: str
    branch: UUID
    recorded_at: datetime
    reason: str


@dataclass(frozen=True, repr=False)
class ClosingPerformance:
    id: UUID
    occurred_on: date
    amount_won: str
    description: str
    branch: UUID
    revision: int
    operation: UUID
    changed_at: datetime
    begin: datetime
    end: datetime
    home_version: int
    source_at: datetime
    source_move: UUID | None
    source_origin: str | None
    end_move: UUID | None
    reason: str | None


class CorrectionPort(Protocol):
    def closing_additional(
        self, org: UUID, trainer: UUID, month: date
    ) -> tuple[tuple[ClosingSupport, ...], tuple[ClosingPerformance, ...]]: ...
    def monthly_amounts(self, org: UUID, trainer: UUID, month: date) -> AdditionalAmounts: ...
    def has_effective_performance(self, org: UUID, trainer: UUID, month: date) -> bool: ...
    def canonical(self, cmd: PerformanceAction) -> PerformanceAction: ...
    def digest(self, cmd: PerformanceAction, trainer: UUID) -> bytes: ...
    def state(self, org: UUID, trainer: UUID, record: UUID) -> PerformanceState: ...
    def original(self, org: UUID, trainer: UUID, record: UUID) -> PerformanceReceipt: ...
    def month(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[PerformanceState, ...]: ...
    def events(
        self, org: UUID, source: UUID, offset: int, limit: int
    ) -> tuple[PerformanceEvent, ...]: ...
    def links(
        self, org: UUID, record: UUID
    ) -> tuple[str | None, tuple[PerformanceLink, ...], PerformanceOffer | None]: ...
    def offers(
        self, org: UUID, branch: UUID | None, offset: int, limit: int
    ) -> tuple[PerformanceOffer, ...]: ...
    def offer(
        self, org: UUID, ident: UUID, *, dest: UUID | None = None, source: UUID | None = None
    ) -> OfferSource: ...
    def receipt(
        self, caller: Caller, trainer: UUID, op: UUID, digest: bytes | None = None
    ) -> ActionReceipt | None: ...
    def closed(self, caller: Caller, trainer: UUID, op: UUID) -> bool: ...
    def close(self, caller: Caller, trainer: UUID, op: UUID) -> bool: ...
    def append(
        self,
        caller: Caller,
        fact: TrainerIdentityFact,
        cmd: PerformanceAction,
        source: UUID,
        source_trainer: UUID,
        at: datetime,
        digest: bytes,
        prior: OfferSource | None,
    ) -> ActionReceipt: ...


class PerformancePort(Protocol):
    def canonical(self, cmd: PerformanceCommand) -> PerformanceCommand: ...
    def digest(self, cmd: PerformanceCommand, trainer: UUID) -> bytes: ...
    def state_evidence(
        self,
        fact: TrainerIdentityFact,
        audited: set[tuple[UUID, datetime, UUID, UUID]],
        now: datetime,
    ) -> tuple[HistoryFact[bool], ...]: ...
    def home_evidence(
        self,
        fact: TrainerIdentityFact,
        audit_moves: set[UUID],
        audit_registration: tuple[UUID, UUID, UUID] | None,
        now: datetime,
    ) -> tuple[HomeEvidence, ...]: ...
    def decide(
        self,
        caller: Caller,
        trainer: UUID,
        cmd: PerformanceCommand,
        history: tuple[HomeEvidence, ...],
        names: dict[UUID, str],
        now: datetime,
        binding: bytes = b"",
    ) -> PerformanceInterval | PerformanceChoiceRequired: ...
    def receipt(
        self, caller: Caller, trainer: UUID, op: UUID, digest: bytes | None = None
    ) -> PerformanceReceipt | None: ...
    def closed(self, caller: Caller, trainer: UUID, op: UUID) -> bool: ...
    def close(self, caller: Caller, trainer: UUID, op: UUID) -> bool: ...
    def save(
        self,
        caller: Caller,
        fact: TrainerIdentityFact,
        cmd: PerformanceCommand,
        interval: PerformanceInterval,
        digest: bytes,
        at: datetime,
    ) -> PerformanceReceipt: ...
    def month(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[PerformanceReceipt, ...]: ...


class SupportAmountPort(Protocol):
    def canonical(self, command: SupportAmountChange) -> SupportAmountChange: ...
    def current(self, org: UUID, sessions: list[UUID]) -> dict[UUID, tuple[int, str]]: ...
    def receipt(
        self, caller: Caller, trainer: UUID, operation: UUID, digest: bytes | None = None
    ) -> SupportAmount | None: ...
    def digest(self, trainer: UUID, session: UUID, command: SupportAmountChange) -> bytes: ...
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
    ) -> SupportAmount: ...
    def history(
        self, org: UUID, session: UUID, offset: int, limit: int
    ) -> tuple[SupportAmountHistory, ...]: ...
    def void(self, org: UUID, session: UUID, cancellation: UUID, at: datetime) -> None: ...


class WorkforcePort(Protocol):
    def recording_trainer(self, fact: TrainerIdentityFact) -> TrainerParticipation: ...
    def assignment_trainer(
        self, caller: Caller, ident: UUID, *, require_active: bool
    ) -> ManagedTrainer: ...
    def assignment_candidates(
        self, caller: Caller, offset: int, limit: int
    ) -> IssueTrainerPage: ...

    def issue_trainers(self, caller: Caller, offset: int, limit: int) -> IssueTrainerPage: ...
    def issue_trainer(self, caller: Caller, ident: UUID) -> TrainerIdentityFact: ...

    def projected_base(
        self, caller: Caller, fact: TrainerIdentityFact, basis_month: str
    ) -> BaseFact | None: ...
    def base_head(self, caller: Caller, trainer: UUID) -> BaseSnapshot: ...
    def base_history_token(
        self,
        snapshot: BaseSnapshot,
        offset: int,
        limit: int,
        expected_ledger: int | None,
        expected_month: str | None,
        clock: datetime,
    ) -> str: ...

    def base_snapshot(self, caller: Caller, trainer: UUID, query: BaseQuery) -> BaseSnapshot: ...
    def base_page(self, snapshot: BaseSnapshot, query: BaseQuery, clock: datetime) -> BasePage: ...
    def base_replay(
        self, caller: Caller, trainer: UUID, request: BaseCommand
    ) -> BaseResult | None: ...
    def base_operation_target(self, organization: UUID, operation: UUID) -> UUID | None: ...

    def base_operation(self, caller: Caller, operation: UUID) -> BaseResult | None: ...
    def prepare_base(
        self, caller: Caller, fact: TrainerIdentityFact, request: BaseCommand
    ) -> PreparedBase: ...
    def confirm_base(self, prepared: PreparedBase, caller: Caller) -> None: ...
    def seal_base(self, prepared: PreparedBase, clock: datetime) -> BaseResult: ...

    def compensation(self, caller: Caller, trainer: UUID) -> CompensationState: ...
    def compensation_operation(
        self, caller: Caller, operation: UUID
    ) -> CompensationResult | None: ...
    def change_compensation(
        self, caller: Caller, fact: TrainerIdentityFact, request: CompensationRequest
    ) -> tuple[CompensationResult, CompensationChange | None]: ...
    def confirm_compensation(self, caller: Caller, result: CompensationResult) -> None: ...

    def home_operation(self, caller: Caller, operation_id: UUID) -> TrainerHomeResult | None: ...
    def change_home(
        self,
        caller: Caller,
        branch: ScopedBranchFact,
        trainer: TrainerIdentityFact,
        request: TrainerHomeRequest,
    ) -> tuple[TrainerHomeResult, TrainerHomeChange | None]: ...
    def confirm_home(self, caller: Caller, result: TrainerHomeResult) -> None: ...

    def state_operation(self, caller: Caller, operation_id: UUID) -> TrainerStateResult | None: ...
    def change_state(
        self,
        caller: Caller,
        branch: ScopedBranchFact,
        trainer: TrainerIdentityFact,
        request: TrainerStateRequest,
    ) -> tuple[TrainerStateResult, TrainerStateChange | None]: ...
    def confirm_state(self, caller: Caller, result: TrainerStateResult) -> None: ...

    def lock_identity(
        self, organization_id: UUID, ident: UUID, *, exclusive: bool = False
    ) -> TrainerIdentityFact: ...

    def normalize(self, command: RegisterTrainer) -> RegisterTrainer: ...
    def hint(self, caller: Caller, operation: UUID) -> TrainerIdentityFact | None: ...
    def identity(self, organization_id: UUID, ident: UUID) -> TrainerIdentityFact: ...
    def get(self, caller: Caller, ident: UUID) -> ManagedTrainer: ...
    def list(self, caller: Caller, offset: int, limit: int) -> TrainerPage: ...
    def register(
        self, caller: Caller, branch: ScopedBranchFact, command: RegisterTrainer
    ) -> RegistrationResult: ...
    def confirm(self, caller: Caller, result: RegistrationResult) -> None: ...


@dataclass(frozen=True)
class TrainerStateRequest:
    operation_id: UUID
    desired_active: bool
    expected_trainer_version: int


@dataclass(frozen=True)
class TrainerStateResult:
    operation_id: UUID
    trainer_id: UUID
    changed: bool
    committed_active: bool
    committed_trainer_version: int
    current_state: TrainerIdentityFact


@dataclass(frozen=True)
class TrainerStateChange:
    organization_id: UUID
    operation_id: UUID
    trainer_id: UUID
    before_active: bool
    after_active: bool
    before_version: int
    after_version: int
    recorded_at: datetime


@dataclass(frozen=True)
class TrainerHomeRequest:
    operation_id: UUID
    destination_home_branch_id: UUID
    expected_trainer_version: int


@dataclass(frozen=True)
class TrainerHomeResult:
    operation_id: UUID
    trainer_id: UUID
    changed: bool
    before_home_branch_id: UUID
    committed_home_branch_id: UUID
    before_trainer_version: int
    committed_trainer_version: int
    recorded_at: datetime
    current_state: TrainerIdentityFact


@dataclass(frozen=True)
class TrainerHomeChange:
    organization_id: UUID
    operation_id: UUID
    trainer_id: UUID
    actor_id: UUID
    before_home_branch_id: UUID
    after_home_branch_id: UUID
    before_version: int
    after_version: int
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class CompensationRequest:
    operation_id: UUID
    rate_percent: int
    fixed_amount_won: str
    expected_compensation_version: int
    expected_trainer_version: int


@dataclass(frozen=True, repr=False)
class CompensationState:
    trainer_id: UUID
    home_branch_id: UUID
    trainer_version: int
    rate_percent: int
    fixed_amount_won: str
    compensation_version: int
    initial_base_salary_won: str
    initial_base_salary_start_month: str


@dataclass(frozen=True, repr=False)
class TrainerParticipation:
    homes: tuple[HistoryFact[UUID], ...]
    states: tuple[HistoryFact[bool], ...]
    compensation: CompensationState


@dataclass(frozen=True, repr=False)
class CompensationResult:
    operation_id: UUID
    trainer_id: UUID
    changed: bool
    before_rate_percent: int
    before_fixed_amount_won: str
    before_compensation_version: int
    committed_rate_percent: int
    committed_fixed_amount_won: str
    committed_compensation_version: int
    recorded_at: datetime
    current_state: CompensationState


@dataclass(frozen=True, repr=False)
class CompensationChange:
    organization_id: UUID
    operation_id: UUID
    trainer_id: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    target_home: UUID
    before_rate: int
    after_rate: int
    before_fixed: str
    after_fixed: str
    before_version: int
    after_version: int
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class BaseCommand:
    operation_id: UUID
    kind: Literal["create", "edit", "cancel"]
    expected_base_ledger_version: int
    expected_trainer_version: int
    change_id: UUID | None = None
    start_month: str | None = None
    planned_amount_won: str | None = None
    expected_change_revision: int | None = None


@dataclass(frozen=True)
class BaseQuery:
    basis_month: str
    offset: int = 0
    limit: int = 25
    expected_base_ledger_version: int | None = None
    expected_server_business_month: str | None = None
    expected_basis_month: str | None = None


@dataclass(frozen=True, repr=False)
class BaseFact:
    change_id: UUID
    start_month: str
    planned_amount_won: str
    revision: int
    active: bool
    is_initial: bool = False
    cancellable: bool | None = None


@dataclass(frozen=True, repr=False)
class BaseSnapshot:
    trainer_id: UUID
    home_branch_id: UUID
    trainer_version: int
    base_ledger_version: int
    anchor: BaseFact
    projection: BaseFact | None
    items: tuple[BaseFact, ...]
    total: int


@dataclass(frozen=True, repr=False)
class BasePage:
    trainer_id: UUID
    home_branch_id: UUID
    trainer_version: int
    base_ledger_version: int
    basis_month: str
    server_business_month: str
    as_of: datetime
    anchor: BaseFact
    general_setting: BaseFact | None
    items: tuple[BaseFact, ...]
    total: int


@dataclass(frozen=True, repr=False)
class BaseMutation:
    organization_id: UUID
    operation_id: UUID
    trainer_id: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    target_home: UUID
    kind: str
    change_id: UUID
    start_month: date
    before_amount: str | None
    after_amount: str
    before_active: bool | None
    after_active: bool
    before_revision: int | None
    after_revision: int
    before_ledger_version: int
    after_ledger_version: int
    changed: bool
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class PreparedBase:
    mutation: BaseMutation
    fingerprint: bytes
    expected_trainer_version: int


@dataclass(frozen=True, repr=False)
class BaseResult:
    operation_id: UUID
    trainer_id: UUID
    kind: str
    changed: bool
    committed_change: BaseFact
    committed_base_ledger_version: int
    recorded_at: datetime
    validated_at: datetime
    validated_business_month: str
    current_base_ledger_version: int
    current_change: BaseFact


@dataclass(frozen=True)
class IssueTrainer:
    id: UUID
    name: str
    home_branch_id: UUID
    version: int
    home_branch_name: str = ""


@dataclass(frozen=True)
class IssueTrainerPage:
    items: tuple[IssueTrainer, ...]
    total: int
