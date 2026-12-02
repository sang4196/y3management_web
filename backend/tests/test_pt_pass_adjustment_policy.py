"""Exact signed string contract without JS/JSON/Python integer precision ceilings."""

from dataclasses import replace
from uuid import uuid4

import pytest

from y3management.contracts import Rejected
from y3management.http import PassAdjustmentInput
from y3management.iam.public import Caller
from y3management.pt_operations.adjustments import canonical, canonical_delta, fingerprint
from y3management.pt_operations.public import AdjustmentCommand


@pytest.mark.parametrize(
    "source,expected",
    [
        ("+0002", "2"),
        ("-0002", "-2"),
        ("-0", "0"),
        ("+0", "0"),
        ("000", "0"),
        ("9" * 5000, "9" * 5000),
    ],
)
def test_signed_canonical_text_does_not_use_int_digit_limit(source: str, expected: str) -> None:
    assert canonical_delta(source) == expected


@pytest.mark.parametrize("source", ["", " ", "1.0", "1e3", "NaN", "Infinity", "--1", "１"])
def test_noninteger_notations_are_rejected(source: str) -> None:
    with pytest.raises(Rejected):
        canonical_delta(source)


def test_reason_private_and_complete_command_binding() -> None:
    c = AdjustmentCommand(uuid4(), uuid4(), 1, 1, "+0001", " 가상 사유 ")
    actor = Caller(uuid4(), uuid4(), None, True)
    assert canonical(c).delta == "1" and canonical(c).reason == "가상 사유"
    assert fingerprint(actor, canonical(c)) != fingerprint(
        actor, canonical(replace(c, expected_state_version=2))
    )
    body = PassAdjustmentInput(
        operation_id=c.operation_id,
        expected_balance_version=1,
        expected_state_version=1,
        delta=c.delta,
        reason=c.reason,
    )
    assert c.reason not in repr(body) and c.reason not in repr(c)
