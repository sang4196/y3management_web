"""Immutable Catalog values. No database or HTTP objects cross this boundary."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID

from y3management.contracts import HistoryFact
from y3management.iam.public import Caller


@dataclass(frozen=True)
class ProductValues:
    name: str
    price_won: str
    session_count: str
    payment_type: Literal["RATE", "FIXED_AMOUNT"]
    is_service: bool


@dataclass(frozen=True)
class Product:
    id: UUID
    version: int
    values: ProductValues
    selling: bool
    recorded_at: datetime


@dataclass(frozen=True)
class ProductPage:
    items: tuple[Product, ...]
    total: int


@dataclass(frozen=True)
class CatalogCommand:
    operation_id: UUID
    kind: Literal["create", "update", "stop"]
    product_id: UUID | None = None
    expected_product_version: int | None = None
    values: ProductValues | None = None


@dataclass(frozen=True)
class CatalogMutation:
    organization_id: UUID
    operation_id: UUID
    product_id: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    kind: str
    before_version: int | None
    after_version: int
    changed: bool
    recorded_at: datetime


@dataclass(frozen=True)
class CatalogResult:
    operation_id: UUID
    kind: str
    changed: bool
    committed_product: Product
    current_product: Product


class CatalogPort(Protocol):
    def issue_products(
        self, caller: Caller, branch: UUID, offset: int, limit: int
    ) -> ProductPage: ...
    def issue_product(self, caller: Caller, branch: UUID, ident: UUID) -> Product: ...

    def get(self, caller: Caller, ident: UUID) -> Product: ...
    def list(self, caller: Caller, offset: int, limit: int) -> ProductPage: ...
    def operation(self, caller: Caller, ident: UUID) -> CatalogResult: ...
    def change(
        self, caller: Caller, command: CatalogCommand
    ) -> tuple[CatalogResult, CatalogMutation | None]: ...
    def confirm(self, caller: Caller, result: CatalogResult) -> None: ...
    def seal(self, caller: Caller, result: CatalogResult, clock: datetime) -> CatalogResult: ...


@dataclass(frozen=True)
class IssueCommand:
    operation_id: UUID
    issued_branch_id: UUID
    expected_branch_version: int
    member_id: UUID
    expected_member_version: int
    trainer_id: UUID
    expected_trainer_version: int
    product_id: UUID
    expected_product_version: int


@dataclass(frozen=True)
class IssuedPass:
    id: UUID
    member_id: UUID
    initial_trainer_id: UUID
    product_id: UUID
    product_version: int
    product: ProductValues
    issued_branch_id: UUID
    purchased_sessions: str
    initial_remaining_sessions: str
    issued_at: datetime


@dataclass(frozen=True)
class IssueResult:
    operation_id: UUID
    pass_record: IssuedPass


@dataclass(frozen=True)
class PassIssueEvent:
    organization_id: UUID
    operation_id: UUID
    pass_id: UUID
    member_id: UUID
    trainer_id: UUID
    issued_branch_id: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    recorded_at: datetime


class PassPort(Protocol):
    def operation(self, caller: Caller, ident: UUID) -> IssueResult: ...
    def replay(self, caller: Caller, command: IssueCommand) -> IssueResult | None: ...
    def issue(
        self, caller: Caller, command: IssueCommand, product: Product
    ) -> tuple[IssueResult, PassIssueEvent]: ...
    def confirm(self, caller: Caller, result: IssueResult) -> None: ...
    def seal(self, caller: Caller, result: IssueResult, clock: datetime) -> IssueResult: ...


@dataclass(frozen=True)
class PassState:
    pass_id: UUID
    member_id: UUID
    product_name: str
    issued_branch_id: UUID
    remaining_sessions: str
    version: int
    manual_expired: bool
    recorded_at: datetime
    balance_version: int = 1


@dataclass(frozen=True)
class PassStatePage:
    items: tuple[PassState, ...]
    total: int


@dataclass(frozen=True, repr=False)
class PassStateCommand:
    operation_id: UUID
    pass_id: UUID
    expected_state_version: int
    desired_expired: bool
    reason: str


@dataclass(frozen=True)
class PassStateResult:
    operation_id: UUID
    changed: bool
    committed_state: PassState
    current_state: PassState


@dataclass(frozen=True, repr=False)
class PassStateEvent:
    organization_id: UUID
    operation_id: UUID
    pass_id: UUID
    issued_branch_id: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    kind: str
    reason: str
    before_version: int
    after_version: int
    before_expired: bool
    after_expired: bool
    before_recorded_at: datetime
    recorded_at: datetime
    remaining_snapshot: str
    balance_version: int
    remaining_hash: bytes


class PassStatePort(Protocol):
    def initialize(self, org: UUID, ident: UUID) -> None: ...
    def get(self, caller: Caller, ident: UUID) -> PassState: ...
    def list(self, caller: Caller, offset: int, limit: int) -> PassStatePage: ...
    def operation(self, caller: Caller, ident: UUID) -> PassStateResult: ...
    def replay(self, caller: Caller, command: PassStateCommand) -> PassStateResult | None: ...
    def change(
        self, caller: Caller, command: PassStateCommand
    ) -> tuple[PassStateResult, PassStateEvent | None]: ...
    def confirm(self, caller: Caller, result: PassStateResult) -> None: ...
    def seal(self, caller: Caller, result: PassStateResult, clock: datetime) -> PassStateResult: ...


@dataclass(frozen=True, repr=False)
class AdjustmentCommand:
    operation_id: UUID
    pass_id: UUID
    expected_balance_version: int
    expected_state_version: int
    delta: str
    reason: str


@dataclass(frozen=True)
class PassBalance:
    pass_id: UUID
    version: int
    remaining_sessions: str
    recorded_at: datetime


@dataclass(frozen=True)
class AdjustmentResult:
    operation_id: UUID
    changed: bool
    committed_balance: PassBalance
    current_state: PassState


@dataclass(frozen=True, repr=False)
class AdjustmentEvent:
    organization_id: UUID
    operation_id: UUID
    pass_id: UUID
    issued_branch_id: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    reason: str
    before_version: int
    after_version: int
    before_remaining: str
    delta: str
    after_remaining: str
    before_hash: bytes
    delta_hash: bytes
    after_hash: bytes
    state_version: int
    manual_expired: bool
    state_recorded_at: datetime
    before_recorded_at: datetime
    recorded_at: datetime


class AdjustmentPort(Protocol):
    def initialize(self, org: UUID, ident: UUID) -> None: ...
    def operation(self, caller: Caller, ident: UUID) -> AdjustmentResult: ...
    def replay(self, caller: Caller, command: AdjustmentCommand) -> AdjustmentResult | None: ...
    def change(
        self, caller: Caller, command: AdjustmentCommand, state: PassState
    ) -> tuple[AdjustmentResult, AdjustmentEvent | None]: ...
    def confirm(self, caller: Caller, result: AdjustmentResult) -> None: ...
    def seal(
        self, caller: Caller, result: AdjustmentResult, clock: datetime
    ) -> AdjustmentResult: ...


@dataclass(frozen=True)
class AssignmentContext:
    member_id: UUID
    member_version: int
    home_branch_id: UUID


@dataclass(frozen=True)
class AssignmentCommand:
    operation_id: UUID
    member_id: UUID
    pass_id: UUID
    expected_assignment_version: int
    expected_member_version: int
    trainer_id: UUID
    expected_trainer_version: int


@dataclass(frozen=True)
class AssignmentSnapshot:
    pass_id: UUID
    member_id: UUID
    trainer_id: UUID
    version: int
    recorded_at: datetime


@dataclass(frozen=True)
class AssignmentPass:
    assignment: AssignmentSnapshot
    product_name: str
    remaining_sessions: str
    manual_expired: bool
    trainer_name: str = ""
    trainer_home_branch_id: UUID | None = None
    trainer_home_name: str = ""
    trainer_active: bool = False
    trainer_version: int = 0


@dataclass(frozen=True)
class AssignmentPassPage:
    items: tuple[AssignmentPass, ...]
    total: int
    member_version: int


@dataclass(frozen=True)
class AssignmentPassDetail:
    pass_record: AssignmentPass
    member_version: int


@dataclass(frozen=True)
class AssignmentResult:
    operation_id: UUID
    changed: bool
    committed_assignment: AssignmentSnapshot
    current_assignment: AssignmentSnapshot


@dataclass(frozen=True)
class AssignmentEvent:
    organization_id: UUID
    operation_id: UUID
    pass_id: UUID
    member_id: UUID
    member_version: int
    management_home: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    before_version: int
    after_version: int
    before_trainer: UUID
    after_trainer: UUID
    target_trainer_version: int
    before_recorded_at: datetime
    recorded_at: datetime


class AssignmentPort(Protocol):
    def trainer_member_ids(
        self, org: UUID, trainer: UUID, exclude_zero: bool
    ) -> tuple[UUID, ...]: ...
    def trainer_can_view_member(self, org: UUID, trainer: UUID, member: UUID) -> bool: ...

    def initialize(self, org: UUID, ident: UUID) -> None: ...
    def operation_member(self, caller: Caller, ident: UUID) -> UUID | None: ...
    def get(self, caller: Caller, context: AssignmentContext, ident: UUID) -> AssignmentPass: ...
    def list(
        self, caller: Caller, context: AssignmentContext, offset: int, limit: int
    ) -> AssignmentPassPage: ...
    def operation(
        self, caller: Caller, context: AssignmentContext, ident: UUID
    ) -> AssignmentResult: ...
    def replay(
        self, caller: Caller, context: AssignmentContext, command: AssignmentCommand
    ) -> AssignmentResult | None: ...
    def change(
        self,
        caller: Caller,
        context: AssignmentContext,
        command: AssignmentCommand,
        trainer_version: int,
    ) -> tuple[AssignmentResult, AssignmentEvent | None]: ...
    def confirm(
        self, caller: Caller, context: AssignmentContext, result: AssignmentResult
    ) -> None: ...
    def seal(
        self, caller: Caller, result: AssignmentResult, clock: datetime
    ) -> AssignmentResult: ...


@dataclass(frozen=True)
class SupportContext:
    member_id: UUID
    member_version: int
    home_branch_id: UUID
    active: bool


@dataclass(frozen=True)
class SupportCommand:
    operation_id: UUID
    member_id: UUID
    trainer_id: UUID
    expected_support_version: int
    expected_member_version: int
    desired_granted: bool
    expected_trainer_version: int | None = None


@dataclass(frozen=True)
class SupportSnapshot:
    member_id: UUID
    trainer_id: UUID
    version: int
    granted: bool
    recorded_at: datetime | None


@dataclass(frozen=True, repr=False)
class SupportEntry:
    support: SupportSnapshot
    trainer_name: str
    trainer_active: bool
    trainer_version: int


@dataclass(frozen=True, repr=False)
class SupportPage:
    items: tuple[SupportEntry, ...]
    total: int
    member_version: int


@dataclass(frozen=True, repr=False)
class SupportDetail:
    entry: SupportEntry
    member_version: int


@dataclass(frozen=True, repr=False)
class SupportCandidate:
    id: UUID
    name: str
    version: int


@dataclass(frozen=True, repr=False)
class SupportCandidates:
    items: tuple[SupportCandidate, ...]
    total: int
    member_version: int


@dataclass(frozen=True)
class SupportResult:
    operation_id: UUID
    changed: bool
    committed_support: SupportSnapshot
    current_support: SupportSnapshot


@dataclass(frozen=True)
class SupportEvent:
    organization_id: UUID
    operation_id: UUID
    member_id: UUID
    trainer_id: UUID
    member_version: int
    management_home: UUID
    actor_id: UUID
    actor_role: str
    actor_branch: UUID | None
    before_version: int
    after_version: int
    before_granted: bool
    after_granted: bool
    recorded_at: datetime


class SupportPort(Protocol):
    def operation_member(self, caller: Caller, ident: UUID) -> UUID | None: ...
    def get(self, caller: Caller, context: SupportContext, trainer: UUID) -> SupportSnapshot: ...
    def list(
        self, caller: Caller, context: SupportContext, offset: int, limit: int
    ) -> tuple[tuple[SupportSnapshot, ...], int]: ...
    def operation(self, caller: Caller, context: SupportContext, ident: UUID) -> SupportResult: ...
    def replay(
        self, caller: Caller, context: SupportContext, command: SupportCommand
    ) -> SupportResult | None: ...
    def change(
        self, caller: Caller, context: SupportContext, command: SupportCommand, trainer_version: int
    ) -> tuple[SupportResult, SupportEvent | None]: ...
    def confirm(self, caller: Caller, context: SupportContext, result: SupportResult) -> None: ...
    def seal(self, caller: Caller, result: SupportResult, clock: datetime) -> SupportResult: ...


@dataclass(frozen=True)
class TrainingCommand:
    operation_id: UUID
    member_id: UUID
    performed_branch: UUID
    day: date
    start: str
    timing_choice: str | None
    separate_confirmation: str | None = None


@dataclass(frozen=True)
class TrainingReceipt:
    id: UUID
    slot_start: datetime
    performed_branch: UUID


@dataclass(frozen=True)
class TrainingOrderOption:
    key: str
    after: tuple[tuple[str, str], ...]
    before: tuple[tuple[str, str], ...]
    allowed: bool


@dataclass(frozen=True)
class TrainingOrderRequired:
    options: tuple[TrainingOrderOption, ...]


@dataclass(frozen=True)
class SeparateTrainingRequired:
    existing_count: int
    latest_recorded_at: datetime
    confirmation: str


@dataclass(frozen=True, repr=False)
class PriorTraining:
    count: int
    latest_recorded_at: datetime
    digest: bytes


@dataclass(frozen=True, repr=False)
class RecordingPass:
    id: UUID
    issued_at: datetime
    payment_type: str
    price_won: int
    purchased_sessions: int
    assignment: tuple[HistoryFact[UUID], ...]
    state: tuple[HistoryFact[bool], ...]
    balance: tuple[HistoryFact[int], ...]
    current_state_version: int
    current_balance_version: int


@dataclass(frozen=True, repr=False)
class TrainingRecord:
    operation_id: UUID
    organization_id: UUID
    actor_id: UUID
    trainer_id: UUID
    member_id: UUID
    member_version: int
    trainer_home: UUID
    member_home: UUID
    performed_branch: UUID
    month: date
    slot_start: datetime
    start_from: datetime
    start_before: datetime
    recorded_at: datetime
    request_digest: bytes
    timing_evidence: str
    confirmed_prior_count: int
    confirmed_prior_digest: bytes | None
    compensation_version: int
    rate_percent: int
    fixed_amount_won: str


@dataclass(frozen=True, repr=False)
class RateEvidence:
    issued_price_won: str
    issued_sessions: str
    rate_percent: int


@dataclass(frozen=True, repr=False)
class FixedEvidence:
    fixed_won: str


@dataclass(frozen=True, repr=False)
class OrdinaryPayment:
    session_id: UUID
    slot_start: datetime
    payment_type: Literal["RATE", "FIXED_AMOUNT"]
    basis: RateEvidence | FixedEvidence
    paid_won: str


@dataclass(frozen=True, repr=False)
class PaymentPage:
    count: int
    won: str
    pending_support: int
    membership_digest: str
    items: tuple[OrdinaryPayment, ...]


@dataclass(frozen=True, repr=False)
class ClosingTraining:
    session_id: UUID
    slot_start: datetime
    begin: datetime
    end: datetime
    home: UUID
    performed: UUID
    support: bool
    recorded_at: datetime
    timing_digest: str
    pass_id: UUID
    product_id: UUID
    product_version: int
    compensation_version: int


class RecordingPort(Protocol):
    def closing_training(
        self, org: UUID, trainer: UUID, month: date
    ) -> tuple[ClosingTraining, ...]: ...
    def monthly_payments(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> PaymentPage | None: ...
    def has_effective_training(self, org: UUID, trainer: UUID, month: date) -> bool: ...
    def prior_training(
        self, org: UUID, trainer: UUID, member: UUID, branch: UUID, slot: datetime
    ) -> PriorTraining | None: ...

    def operation_closed(self, org: UUID, actor: UUID, trainer: UUID, operation: UUID) -> bool: ...
    def close_operation(self, org: UUID, actor: UUID, trainer: UUID, operation: UUID) -> bool: ...

    def receipt(
        self, org: UUID, actor: UUID, trainer: UUID, operation: UUID, digest: bytes | None
    ) -> TrainingReceipt | None: ...

    def passes_for_training(
        self, org: UUID, member: UUID, start: datetime, end: datetime
    ) -> tuple[RecordingPass, ...]: ...
    def support_for_training(
        self, org: UUID, member: UUID, trainer: UUID
    ) -> tuple[HistoryFact[bool], ...]: ...

    def record(
        self, command: TrainingRecord, selected: RecordingPass, amount_won: int | None
    ) -> TrainingReceipt: ...


@dataclass(frozen=True)
class ManagedTraining:
    id: UUID
    member_id: UUID
    trainer_id: UUID
    slot_start: datetime
    recorded_at: datetime
    cancelled: bool


@dataclass(frozen=True)
class CancellationTarget:
    session_id: UUID
    trainer_id: UUID
    month: date
    pass_id: UUID
    consumed_version: int
    recorded_at: datetime
    performed_branch: UUID
    cancelled: bool


@dataclass(frozen=True)
class CancellationReceipt:
    operation_id: UUID
    session_id: UUID
    performed_branch: UUID
    cancelled_at: datetime


@dataclass(frozen=True)
class SupportTraining:
    id: UUID
    trainer_id: UUID
    member_id: UUID
    month: date
    performed_branch: UUID
    slot_start: datetime
    recorded_at: datetime
    cancelled: bool


class CancellationPort(Protocol):
    def support_for_month(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[SupportTraining, ...]: ...
    def support_training(self, org: UUID, trainer: UUID, session: UUID) -> SupportTraining: ...

    def day(
        self, org: UUID, branch: UUID, day: date, offset: int, limit: int
    ) -> tuple[ManagedTraining, ...]: ...
    def target(self, caller: Caller, session: UUID) -> CancellationTarget: ...
    def receipt(
        self, caller: Caller, operation: UUID, target: UUID | None = None, reason: str | None = None
    ) -> CancellationReceipt | None: ...
    def lock_pass(self, org: UUID, pass_id: UUID) -> None: ...
    def cancel(
        self, caller: Caller, target: CancellationTarget, operation: UUID, reason: str, at: datetime
    ) -> CancellationReceipt: ...
