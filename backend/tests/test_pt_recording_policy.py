"""Exact payment and confirmed start-order policy without a wall-clock authority."""

from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from y3management.contracts import HistoryFact, Rejected
from y3management.membership.public import MemberParticipation
from y3management.pt_operations.public import RecordingPass, TrainingCommand, TrainingOrderRequired
from y3management.pt_recording import (
    SEOUL,
    ConfirmedTraining,
    RecordingFacts,
    choose_training,
    session_payment,
)
from y3management.workforce.public import CompensationState, TrainerParticipation


def sample() -> tuple[TrainingCommand, RecordingFacts, datetime, tuple[UUID, UUID, UUID]]:
    org, actor, trainer, branch, member, product = (UUID(int=n) for n in range(1, 7))
    start = datetime(2026, 12, 5, 14, tzinfo=SEOUL)
    previous = start - timedelta(days=1)
    issued = start + timedelta(minutes=5)
    comp = CompensationState(trainer, branch, 1, 50, "12301", 1, "0", "2026-01")
    facts = RecordingFacts(
        trainer,
        (HistoryFact(previous, "member", MemberParticipation(1, branch, True)),),
        TrainerParticipation(
            (HistoryFact(previous, "home", branch),),
            (HistoryFact(previous, "trainer", True),),
            comp,
        ),
        (HistoryFact(previous, "branch", True),),
        (
            RecordingPass(
                product,
                issued,
                "RATE",
                1000000,
                20,
                (HistoryFact(issued, "assign", trainer),),
                (HistoryFact(issued, "open", False),),
                (HistoryFact(issued, "balance", 20),),
                1,
                1,
            ),
        ),
        (),
    )
    command = TrainingCommand(UUID(int=7), member, branch, start.date(), "14:00", None)
    return command, facts, start + timedelta(minutes=45), (org, actor, trainer)


def test_order_requires_confirmed_actual_boundary_and_scoped_choice() -> None:
    command, facts, now, scope = sample()
    first = choose_training(command, facts, now, scope)
    assert isinstance(first, TrainingOrderRequired)
    assert [(option.allowed, option.after, option.before) for option in first.options] == [
        (False, (), (("pass_issued", "14:05"),)),
        (True, (("pass_issued", "14:05"),), ()),
    ]
    accepted = replace(command, timing_choice=first.options[1].key)
    result = choose_training(accepted, facts, now, scope)
    assert isinstance(result, ConfirmedTraining)
    assert result.start_from.minute == 5 and result.start_before.minute == 30
    assert result.start_before.second == 0 and "reference" in result.evidence
    with pytest.raises(Rejected, match="timing_choice_changed"):
        choose_training(accepted, facts, now, (scope[0], UUID(int=100), scope[2]))
    with pytest.raises(Rejected, match="training_not_permitted"):
        choose_training(replace(command, timing_choice=first.options[0].key), facts, now, scope)


def test_two_events_same_minute_have_distinct_order_and_future_is_rejected() -> None:
    command, facts, now, scope = sample()
    original = facts.passes[0]
    earlier = original.issued_at
    second = earlier + timedelta(seconds=10)
    closed = earlier + timedelta(seconds=5)
    q = replace(
        original,
        id=UUID(int=20),
        issued_at=second,
        payment_type="FIXED_AMOUNT",
        assignment=(HistoryFact(second, "assign2", scope[2]),),
        state=(HistoryFact(second, "open2", False),),
        balance=(HistoryFact(second, "balance2", 5),),
    )
    stopped = replace(
        facts,
        passes=(original, q),
        branch=(
            *facts.branch,
            HistoryFact(closed, "close", False),
            HistoryFact(second + timedelta(seconds=2), "reopen", True),
        ),
    )
    result = choose_training(command, stopped, now, scope)
    assert isinstance(result, TrainingOrderRequired)
    labels = {label for option in result.options for label in (*option.after, *option.before)}
    assert ("branch", "14:05 1번째") in labels and ("branch", "14:05 2번째") in labels
    assert len({(option.after, option.before) for option in result.options}) == len(result.options)
    with pytest.raises(Rejected, match="training_in_future"):
        choose_training(replace(command, start="15:00"), stopped, now, scope)


def test_payment_rounds_rate_once_and_fixed_stays_exact() -> None:
    _, facts, _, _ = sample()
    p = facts.passes[0]
    assert session_payment(p, 50, "10101") == 25000
    assert session_payment(replace(p, price_won=12001, purchased_sessions=1), 100, "10000") == 13000
    assert session_payment(replace(p, payment_type="FIXED_AMOUNT"), 50, "12301") == 12301
    assert session_payment(p, 0, "10101") == 0
    huge = replace(p, price_won=int("9" * 1024), purchased_sessions=1)
    assert len(str(session_payment(huge, 100, "0"))) == 1025
