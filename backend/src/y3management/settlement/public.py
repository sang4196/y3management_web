"""Shared month lock for work that can affect settlement."""

from datetime import date
from typing import Protocol
from uuid import UUID


class SettlementPort(Protocol):
    def lock_unfinalized_month(self, org: UUID, trainer: UUID, month: date) -> None: ...
