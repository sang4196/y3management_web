"""Framework-free shared failures; never include submitted values."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

type CommitPhase = Literal["starting", "confirmed", "rejected"]


@dataclass(frozen=True)
class HistoryFact[T]:
    at: datetime
    reference: str
    value: T


class Rejected(Exception):
    def __init__(self, status: int, detail: str, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.retry_after = retry_after


def exact_won(value: str) -> str:
    # PostgreSQL NUMERIC accepts 131072 integer digits.
    if (
        not isinstance(value, str)
        or len(value) > 131072
        or re.fullmatch(r"(?:0|[1-9][0-9]*)", value) is None
    ):
        raise Rejected(422, "invalid_request")
    return value


def month(value: str) -> date:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", value) is None:
        raise Rejected(422, "invalid_request")
    try:
        return date(int(value[:4]), int(value[5:]), 1)
    except ValueError:
        raise Rejected(422, "invalid_request") from None


class HashAdmissionRejected(Rejected):
    """No password verification began; externally identical to generic capacity failure."""

    def __init__(self) -> None:
        super().__init__(503, "unavailable")


class CommitUncertain(Rejected):
    """The server cannot prove whether COMMIT was applied; never retry the command blindly."""

    def __init__(self) -> None:
        super().__init__(503, "commit_outcome_unknown")
