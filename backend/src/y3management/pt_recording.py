"""Evaluate confirmed sequence without inventing a precise PT start timestamp."""

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from itertools import pairwise
from uuid import UUID
from zoneinfo import ZoneInfo

from y3management.audit.public import BranchOperatingEvent
from y3management.contracts import HistoryFact, Rejected
from y3management.membership.public import MemberParticipation
from y3management.pt_operations.public import (
    RecordingPass,
    TrainingCommand,
    TrainingOrderOption,
    TrainingOrderRequired,
)
from y3management.workforce.public import TrainerParticipation

SEOUL = ZoneInfo("Asia/Seoul")


def command_digest(command: TrainingCommand) -> bytes:
    return hashlib.sha256(
        json.dumps(
            [
                str(command.member_id),
                str(command.performed_branch),
                command.day.isoformat(),
                command.start,
                command.timing_choice,
                *([command.separate_confirmation] if command.separate_confirmation else []),
            ],
            separators=(",", ":"),
        ).encode()
    ).digest()


def separate_confirmation(
    command: TrainingCommand, org: UUID, actor: UUID, trainer: UUID, prior_digest: bytes
) -> str:
    # The installation lock covers both this immutable set and the subsequent insert.
    # Each existing recording contributes a server-generated nonce hidden from clients.
    base = replace(command, timing_choice=None, separate_confirmation=None)
    return hashlib.sha256(
        b"separate-pt-v1"
        + org.bytes
        + actor.bytes
        + trainer.bytes
        + command.operation_id.bytes
        + command_digest(base)
        + prior_digest
    ).hexdigest()


def slot_start(command: TrainingCommand) -> datetime:
    try:
        selected = time.fromisoformat(command.start)
    except ValueError:
        raise Rejected(422, "invalid_request") from None
    if command.start != f"{selected.hour:02}:{selected.minute:02}" or selected.minute not in (
        0,
        30,
    ):
        raise Rejected(422, "invalid_request")
    return datetime.combine(command.day, selected, SEOUL)


def branch_history(
    origin: HistoryFact[bool], current: bool, changes: tuple[BranchOperatingEvent, ...]
) -> tuple[HistoryFact[bool], ...]:
    before = [event for event in changes if event.at <= origin.at]
    after = [event for event in changes if event.at > origin.at]
    if (
        any(left.after != right.before or left.at > right.at for left, right in pairwise(changes))
        or (before and before[-1].after != origin.value)
        or (after and (after[0].before != origin.value or after[-1].after != current))
        or (not after and origin.value != current)
    ):
        raise Rejected(409, "history_unconfirmed")
    return (
        *(HistoryFact(event.at, str(event.reference), event.after) for event in before),
        origin,
        *(HistoryFact(event.at, str(event.reference), event.after) for event in after),
    )


def at[T](history: tuple[HistoryFact[T], ...], point: datetime) -> HistoryFact[T] | None:
    return next((item for item in reversed(history) if item.at <= point), None)


@dataclass(frozen=True)
class Boundary:
    at: datetime
    kind: str
    source: str


@dataclass(frozen=True)
class TrainingPlan:
    member_version: int
    member_home: UUID
    trainer_home: UUID
    selected: RecordingPass


@dataclass(frozen=True)
class Segment:
    start: datetime
    end: datetime
    plan: TrainingPlan | None
    failure: str = "history_unconfirmed"

    def outcome(self) -> tuple[object, ...]:
        if self.plan is None:
            return (self.failure,)
        return self.plan.member_home, self.plan.trainer_home, self.plan.selected.id


@dataclass(frozen=True)
class ConfirmedTraining:
    plan: TrainingPlan
    start_from: datetime
    start_before: datetime
    evidence: str


@dataclass(frozen=True, repr=False)
class RecordingFacts:
    trainer_id: UUID
    member: tuple[HistoryFact[MemberParticipation], ...]
    trainer: TrainerParticipation
    branch: tuple[HistoryFact[bool], ...]
    passes: tuple[RecordingPass, ...]
    support: tuple[HistoryFact[bool], ...]

    def boundaries(self) -> tuple[Boundary, ...]:
        return (
            *(Boundary(p.at, "member", p.reference) for p in self.member[0:1]),
            *(
                Boundary(p.at, "member", p.reference)
                for last, p in pairwise(self.member)
                if (p.value.active, p.value.home_branch_id)
                != (last.value.active, last.value.home_branch_id)
            ),
            *(Boundary(p.at, "trainer_home", p.reference) for p in self.trainer.homes),
            *(Boundary(p.at, "trainer_state", p.reference) for p in self.trainer.states),
            *(Boundary(p.at, "branch", p.reference) for p in self.branch),
            *(Boundary(p.at, "support", p.reference) for p in self.support),
            *(Boundary(p.issued_at, "pass_issued", str(p.id)) for p in self.passes),
            *(
                Boundary(v.at, "assignment", v.reference)
                for p in self.passes
                for v in p.assignment
                if v.at != p.issued_at
            ),
            *(
                Boundary(v.at, "pass_state", v.reference)
                for p in self.passes
                for v in p.state
                if v.at != p.issued_at
            ),
            *(
                Boundary(v.at, "pass_balance", v.reference)
                for p in self.passes
                for v in p.balance
                if v.at != p.issued_at
            ),
        )

    def plan(self, start: datetime, end: datetime) -> Segment:
        member = at(self.member, start)
        home = at(self.trainer.homes, start)
        trainer_active = at(self.trainer.states, start)
        branch = at(self.branch, start)
        if member is None or home is None or trainer_active is None or branch is None:
            return Segment(start, end, None)
        if not member.value.active or not trainer_active.value or not branch.value:
            return Segment(start, end, None, "training_not_permitted")

        current_support = self.support[-1] if self.support else None
        historical_support = at(self.support, start)
        assigned = any(
            (assignment := at(p.assignment, start)) is not None
            and assignment.value == self.trainer_id
            for p in self.passes
        )
        if not (
            assigned
            or (current_support and current_support.value)
            or (historical_support and historical_support.value)
        ):
            return Segment(start, end, None, "training_not_permitted")

        eligible = []
        for p in self.passes:
            state = at(p.state, start)
            balance = at(p.balance, start)
            if (
                p.issued_at <= start
                and state is not None
                and not state.value
                and balance is not None
                and balance.value > 0
                and p.balance[-1].value > 0
            ):
                eligible.append(p)
        if not eligible:
            return Segment(start, end, None, "no_eligible_pass")
        eligible.sort(key=pass_priority)
        if len(eligible) > 1 and pass_priority(eligible[0]) == pass_priority(eligible[1]):
            return Segment(start, end, None)
        return Segment(
            start,
            end,
            TrainingPlan(
                member.value.version, member.value.home_branch_id, home.value, eligible[0]
            ),
        )


def pass_priority(p: RecordingPass) -> tuple[bool, datetime]:
    return p.payment_type != "FIXED_AMOUNT", p.issued_at


def segments(
    facts: RecordingFacts, start: datetime, end: datetime
) -> tuple[tuple[Segment, ...], dict[datetime, list[Boundary]]]:
    events: dict[datetime, list[Boundary]] = {}
    for boundary in facts.boundaries():
        if start < boundary.at < end:
            events.setdefault(boundary.at, []).append(boundary)
    windows: list[Segment] = []
    points = [start, *sorted(events), end]
    for left, right in pairwise(points):
        segment = facts.plan(left, right)
        if windows and windows[-1].outcome() == segment.outcome():
            windows[-1] = replace(windows[-1], end=right)
        else:
            windows.append(segment)
    return tuple(windows), events


def point_evidence(
    events: dict[datetime, list[Boundary]], point: datetime, position: str
) -> list[dict[str, str]]:
    return [
        {
            "position": position,
            "at": event.at.isoformat(),
            "kind": event.kind,
            "reference": event.source,
        }
        for event in sorted(events.get(point, []), key=lambda event: (event.kind, event.source))
    ]


def display_boundary(
    events: dict[datetime, list[Boundary]], point: datetime
) -> tuple[tuple[str, str], ...]:
    clock = point.astimezone(SEOUL).strftime("%H:%M")
    labels = []
    for kind in sorted({event.kind for event in events.get(point, [])}):
        peers = sorted(
            {
                when
                for when, items in events.items()
                if when.astimezone(SEOUL).strftime("%H:%M") == clock
                and any(event.kind == kind for event in items)
            }
        )
        shown = f"{clock} {peers.index(point) + 1}번째" if len(peers) > 1 else clock
        labels.append((kind, shown))
    return tuple(labels)


def choose_training(
    command: TrainingCommand,
    facts: RecordingFacts,
    now: datetime,
    scope: tuple[UUID, UUID, UUID],
) -> ConfirmedTraining | TrainingOrderRequired:
    start = slot_start(command)
    if start >= now:
        raise Rejected(422, "training_in_future")
    end = min(now, start + timedelta(minutes=30))
    windows, events = segments(facts, start, end)
    if len(windows) == 1:
        window = windows[0]
        if window.plan is None:
            raise Rejected(409, window.failure)
        if command.timing_choice is not None:
            raise Rejected(409, "timing_choice_changed")
        return ConfirmedTraining(window.plan, start, end, "[]")

    options = []
    for window in windows:
        # The current partial slot can grow between preview and submission. Only actual event
        # edges and verified outcomes identify a choice; the latest wall clock is not evidence.
        prior = point_evidence(events, window.start, "after")
        following = point_evidence(events, window.end, "before")
        evidence = json.dumps(prior + following, sort_keys=True, separators=(",", ":"))
        key = hashlib.sha256(
            json.dumps(
                [
                    *map(str, scope),
                    str(command.operation_id),
                    str(command.member_id),
                    str(command.performed_branch),
                    start.isoformat(),
                    evidence,
                    window.outcome(),
                ],
                default=str,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        if key == command.timing_choice:
            if window.plan is None:
                raise Rejected(409, window.failure)
            return ConfirmedTraining(window.plan, window.start, window.end, evidence)
        options.append(
            TrainingOrderOption(
                key,
                display_boundary(events, window.start),
                display_boundary(events, window.end),
                window.plan is not None,
            )
        )
    if command.timing_choice is not None:
        raise Rejected(409, "timing_choice_changed")
    if not any(option.allowed for option in options):
        raise Rejected(409, "history_unconfirmed")
    return TrainingOrderRequired(tuple(options))


def session_payment(p: RecordingPass, rate: int, fixed_amount: str) -> int:
    if p.payment_type == "FIXED_AMOUNT":
        return int(fixed_amount)
    denominator = p.purchased_sessions * 100 * 1000
    return 1000 * ((p.price_won * rate + denominator - 1) // denominator)
