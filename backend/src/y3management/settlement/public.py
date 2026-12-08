"""Settlement month lock and the monthly base component consumed by settlement."""

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
from hashlib import sha256
from typing import Any, Literal, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from y3management.iam.public import Caller
from y3management.pt_operations.public import OrdinaryPayment, PaymentPage
from y3management.workforce.public import AdditionalAmounts

# Describes this component only. Target selection and other blockers are separate.
type BaseInput = Literal[
    "provided", "input_required", "released_without_activity", "no_evidence", "finalized"
]


def can_specify_monthly_base(component: BaseInput, month: date, clock: datetime) -> bool:
    if component == "no_evidence":
        return month > clock.astimezone(ZoneInfo("Asia/Seoul")).date().replace(day=1)
    return component != "finalized"


@dataclass(frozen=True, repr=False)
class GeneralBase:
    id: UUID
    revision: int
    start_month: date
    amount_won: str


@dataclass(frozen=True, repr=False)
class MonthlyBase:
    trainer_id: UUID
    month: date
    status: str
    revision: int
    general: GeneralBase | None
    manual_won: str | None
    applied_won: str | None
    applied_source: Literal["general", "manual", "missing", "finalized"]
    basis: str
    base_input: BaseInput
    can_set: bool
    can_release: bool


@dataclass(frozen=True, repr=False)
class MonthComponents:
    base_won: str | None
    base_source: str
    base_input: BaseInput
    ordinary_count: int
    ordinary_won: str
    pending_support_count: int
    additional: AdditionalAmounts
    known_subtotal_won: str | None
    calculated_total_won: str | None


@dataclass(frozen=True, repr=False)
class MonthlyReview:
    trainer_id: UUID
    month: date
    status: Literal[
        "unfinalized", "finalized", "finalized_snapshot_unavailable", "history_unavailable"
    ]
    components: MonthComponents | None = None
    ordinary_items: tuple[OrdinaryPayment, ...] = ()
    snapshot: str | None = None


def monthly_review(
    base: MonthlyBase, payments: PaymentPage, additional: AdditionalAmounts
) -> MonthlyReview:
    # Each SQL projection already summed all rows in its own module. Four nonnegative
    # integer amounts need at most one extra digit beyond the longest operand.
    known = None
    if (
        base.applied_won is not None
        or payments.count
        or additional.support_count
        or additional.other_count
    ):
        parts = [payments.won, additional.support_won, additional.other_won]
        if base.applied_won is not None:
            parts.append(base.applied_won)
        with localcontext() as ctx:
            ctx.prec = max(map(len, parts)) + 1
            known = format(sum(map(Decimal, parts)), "f")
    total = known if base.base_input == "provided" and not payments.pending_support else None
    components = MonthComponents(
        base.applied_won,
        base.applied_source,
        base.base_input,
        payments.count,
        payments.won,
        payments.pending_support,
        additional,
        known,
        total,
    )
    snapshot = sha256(
        json.dumps(
            [
                str(base.trainer_id),
                str(base.month),
                base.revision,
                base.basis,
                payments.membership_digest,
                asdict(components),
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return MonthlyReview(
        base.trainer_id, base.month, "unfinalized", components, payments.items, snapshot
    )


@dataclass(frozen=True, repr=False)
class MonthlyBaseCommand:
    operation_id: UUID
    kind: Literal["set", "edit", "release"]
    expected_revision: int
    expected_basis: str
    reason: str
    amount_won: str | None = None


@dataclass(frozen=True, repr=False)
class MonthlyBaseEvent:
    id: UUID
    trainer_id: UUID
    month: date
    revision: int
    kind: str
    manual_before: str | None
    manual_after: str | None
    applied_before: str | None
    applied_after: str | None
    general: GeneralBase | None
    reason: str
    actor_id: UUID
    actor_role: str
    home: UUID
    recorded_at: datetime


@dataclass(frozen=True, repr=False)
class ClosingReview:
    status: Literal["ready", "blocked", "not_required", "finalized", "legacy_finalized"]
    reasons: tuple[str, ...] = ()
    facts: dict[str, Any] | None = None
    review_token: str | None = None
    operation_id: UUID | None = None
    actor_id: UUID | None = None
    confirmed_at: datetime | None = None


class SettlementPort(Protocol):
    def original(self, org: UUID, t: UUID, m: date) -> ClosingReview | None: ...
    def review_token(
        self, caller: Caller, home: UUID, t: UUID, m: date, facts: dict[str, Any]
    ) -> str: ...
    def seal(
        self,
        caller: Caller,
        home: UUID,
        t: UUID,
        m: date,
        op: UUID,
        token: str,
        facts: dict[str, Any],
        at: datetime,
    ) -> ClosingReview: ...

    def month_status(self, org: UUID, trainer: UUID, month: date) -> str: ...
    def require_unfinalized_month(self, org: UUID, trainer: UUID, month: date) -> None: ...
    def lock_unfinalized_month(self, org: UUID, trainer: UUID, month: date) -> None: ...
    def monthly_base(
        self,
        org: UUID,
        trainer: UUID,
        home: UUID,
        month: date,
        general: GeneralBase | None,
        activity: bool,
        clock: datetime,
    ) -> MonthlyBase: ...
    def base_command(self, cmd: MonthlyBaseCommand) -> MonthlyBaseCommand: ...
    def base_digest(self, trainer: UUID, month: date, cmd: MonthlyBaseCommand) -> bytes: ...
    def base_receipt(
        self, caller: Caller, trainer: UUID, month: date, op: UUID, digest: bytes | None = None
    ) -> MonthlyBaseEvent | None: ...
    def base_closed(self, caller: Caller, trainer: UUID, month: date, op: UUID) -> bool: ...
    def close_base(self, caller: Caller, trainer: UUID, month: date, op: UUID) -> bool: ...
    def base_events(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[MonthlyBaseEvent, ...]: ...
    def change_monthly_base(
        self,
        caller: Caller,
        home: UUID,
        state: MonthlyBase,
        cmd: MonthlyBaseCommand,
        digest: bytes,
        at: datetime,
    ) -> MonthlyBaseEvent: ...
