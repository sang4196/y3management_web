"""Settlement month lock and the monthly base component consumed by settlement."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from y3management.iam.public import Caller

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


class SettlementPort(Protocol):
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
