"""Validate each effective payment and its historical cost branch before sealing a month."""

from dataclasses import asdict
from datetime import datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from y3management.contracts import HistoryFact, Rejected
from y3management.pt_operations.public import ClosingTraining, PaymentPage
from y3management.settlement.public import (
    ClosingReview,
    MonthlyBase,
    MonthlyBaseEvent,
    monthly_review,
)
from y3management.workforce.public import (
    AdditionalAmounts,
    ClosingPerformance,
    ClosingSupport,
    HomeEvidence,
)

SEOUL = ZoneInfo("Asia/Seoul")


def stamp(at: datetime) -> str:
    return at.astimezone(SEOUL).isoformat()


def historical_home(
    history: tuple[HomeEvidence, ...], begin: datetime, end: datetime
) -> HomeEvidence:
    source = next((r for r in reversed(history) if r.at <= begin), None)
    if source is None or any(begin < r.at < end for r in history):
        raise Rejected(409, "impact_unresolved")
    return source


def closing_review(
    base: MonthlyBase,
    base_event: MonthlyBaseEvent | None,
    payments: PaymentPage,
    additional: AdditionalAmounts,
    training: tuple[ClosingTraining, ...],
    support: tuple[ClosingSupport, ...],
    other: tuple[ClosingPerformance, ...],
    history: tuple[HomeEvidence, ...],
    states: tuple[HistoryFact[bool], ...],
    names: dict[UUID, str],
    now: datetime,
) -> ClosingReview:
    m = base.month
    if m >= now.astimezone(SEOUL).date().replace(day=1):
        return ClosingReview("blocked", ("month_not_ended",))
    start = datetime.combine(m, time.min, SEOUL)
    end = start.replace(year=m.year + (m.month == 12), month=m.month % 12 + 1)
    month_home = next((r for r in reversed(history) if r.at < end), None)
    if month_home is None:
        return ClosingReview("blocked", ("history_unconfirmed",))
    parts = monthly_review(base, payments, additional).components
    assert parts is not None
    if parts.base_input != "provided":
        return ClosingReview(
            "blocked",
            ("base_required" if parts.base_input == "input_required" else "no_payable_basis",),
        )
    if payments.pending_support:
        return ClosingReview("blocked", ("support_amount_required",))
    if not parts.calculated_total_won:
        raise Rejected(409, "history_unconfirmed")
    if month_home.branch not in names:
        raise Rejected(409, "history_unconfirmed")
    items: list[dict[str, Any]] = []

    def add(
        kind: str, source: UUID, revision: int, branch: UUID, won: str, data: dict[str, Any]
    ) -> None:
        if branch not in names:
            raise Rejected(409, "history_unconfirmed")
        items.append(
            {
                "kind": kind,
                "id": str(source),
                "revision": revision,
                "cost_branch": str(branch),
                "cost_branch_name": names[branch],
                "amount_won": won,
                **data,
            }
        )

    detail: dict[str, Any]
    source = base.general
    if (
        base.applied_source == "manual"
        and base_event is not None
        and base_event.manual_after == base.applied_won
    ):
        sid, version, detail = (
            base_event.id,
            base_event.revision,
            {
                "source": "manual",
                "reason": base_event.reason,
                "applied_at": stamp(base_event.recorded_at),
            },
        )
    elif base.applied_source == "general" and source:
        sid, version, detail = (
            source.id,
            source.revision,
            {"source": "general", "start_month": str(source.start_month)},
        )
    else:
        raise Rejected(409, "history_unconfirmed")
    detail.update(
        {
            "month_revision": base.revision,
            "month_end_home_version": month_home.version,
            "home_source": str(month_home.movement or month_home.origin),
            "home_source_at": stamp(month_home.at),
        }
    )
    assert base.applied_won is not None
    add("base", sid, version, month_home.branch, base.applied_won, detail)
    normal = {p.session_id: p for p in payments.items}
    supports = {s.session_id: s for s in support}
    if (
        len(normal) != payments.count
        or len(supports) != additional.support_count
        or len(other) != additional.other_count
        or len(training) != len(supports) + len(normal)
    ):
        raise Rejected(409, "history_unconfirmed")
    for row in training:
        home = historical_home(history, row.begin, row.end)
        if home.branch != row.home or (home.branch != row.performed) != row.support:
            raise Rejected(409, "impact_unresolved")
        data: dict[str, Any] = {
            "slot_start": stamp(row.slot_start),
            "timing_digest": row.timing_digest,
            "recorded_at": stamp(row.recorded_at),
            "home_version": home.version,
        }
        if row.support:
            s = supports.get(row.session_id)
            if s is None or s.branch != row.performed:
                raise Rejected(409, "impact_unresolved")
            data.update(
                {
                    "operation": str(s.operation),
                    "amount_at": stamp(s.recorded_at),
                    "reason": s.reason,
                }
            )
            add("support", row.session_id, s.revision, row.performed, s.amount_won, data)
        else:
            p = normal.get(row.session_id)
            if p is None:
                raise Rejected(409, "history_unconfirmed")
            data.update(
                {
                    "payment_type": p.payment_type,
                    "basis": asdict(p.basis),
                    "product": str(row.product_id),
                    "pass": str(row.pass_id),
                    "product_version": row.product_version,
                    "compensation_version": row.compensation_version,
                }
            )
            add("ordinary", row.session_id, 1, row.performed, p.paid_won, data)
    for a in other:
        home = historical_home(history, a.begin, a.end)
        if (home.branch, home.version, home.at, home.movement, home.origin) != (
            a.branch,
            a.home_version,
            a.source_at,
            a.source_move,
            a.source_origin,
        ):
            raise Rejected(409, "impact_unresolved")
        if a.end_move and not any(r.at == a.end and r.movement == a.end_move for r in history):
            raise Rejected(409, "impact_unresolved")
        add(
            "other",
            a.id,
            a.revision,
            a.branch,
            a.amount_won,
            {
                "operation": str(a.operation),
                "occurred_on": str(a.occurred_on),
                "description": a.description,
                "reason": a.reason,
                "changed_at": stamp(a.changed_at),
                "home_version": home.version,
                "known_from": stamp(a.begin),
                "known_until": stamp(a.end),
                "source_move": str(a.source_move) if a.source_move else None,
            },
        )
    facts = {
        "trainer_id": str(base.trainer_id),
        "month": str(m),
        "version": 1,
        "total_won": parts.calculated_total_won,
        "ordinary_won": payments.won,
        "base_won": base.applied_won,
        "support_won": additional.support_won,
        "other_won": additional.other_won,
        "items": items,
    }
    if len(items) == 1 and base.applied_won == "0":
        # Intervals are left-closed. Two changes at one instant have no intervening duration.
        active = False
        for i, state in enumerate(states):
            until = states[i + 1].at if i + 1 < len(states) else end
            if state.value and max(start, state.at) < min(end, until):
                active = True
                break
        if not active:
            if not states or states[0].at > start:
                return ClosingReview("blocked", ("history_unconfirmed",))
            return ClosingReview("not_required", ("inactive_zero",), facts)
    return ClosingReview("ready", facts=facts)
