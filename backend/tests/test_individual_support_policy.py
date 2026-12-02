"""No DB: support pair CAS and exact whole-command Actor identity."""

from dataclasses import replace
from uuid import uuid4

import pytest

from y3management.contracts import Rejected
from y3management.http import SupportInput
from y3management.iam.public import Caller
from y3management.pt_operations.public import SupportCommand
from y3management.pt_operations.supports import fingerprint


def test_support_fingerprint_binds_pair_cas_direction_actor_and_trainer_fact() -> None:
    caller = Caller(uuid4(), uuid4(), None, True)
    c = SupportCommand(uuid4(), uuid4(), uuid4(), 0, 1, True, 1)
    original = fingerprint(caller, c)
    for altered in [
        replace(c, member_id=uuid4()),
        replace(c, trainer_id=uuid4()),
        replace(c, expected_support_version=1),
        replace(c, expected_member_version=2),
        replace(c, desired_granted=False),
        replace(c, expected_trainer_version=2),
    ]:
        assert fingerprint(caller, altered) != original
    assert fingerprint(replace(caller, account_id=uuid4()), c) != original
    with pytest.raises(Rejected):
        fingerprint(caller, replace(c, expected_support_version=True))
    with pytest.raises(Rejected):
        fingerprint(caller, replace(c, expected_trainer_version=None))
    assert fingerprint(caller, replace(c, desired_granted=False, expected_trainer_version=None))
    assert not {"name", "phone", "reason", "home_branch_id", "role"} & set(
        SupportInput.model_fields
    )
