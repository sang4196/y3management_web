"""No DB: Member Home authority and complete assignment command identity."""

from dataclasses import replace
from uuid import uuid4

import pytest

from y3management.contracts import Rejected
from y3management.http import PassAssignmentInput
from y3management.iam.public import Caller, OperatorScope
from y3management.pt_operations.assignments import assignment_role, fingerprint
from y3management.pt_operations.public import AssignmentCommand


def test_assignment_scope_is_current_home_admin_not_operator_union() -> None:
    a, b = uuid4(), uuid4()
    caller = Caller(uuid4(), uuid4(), a, False, OperatorScope(b, 1))
    assert assignment_role(caller, a) == ("BRANCH_ADMIN", a)
    with pytest.raises(Rejected) as e:
        assignment_role(caller, b)
    assert e.value.status == 404
    with pytest.raises(Rejected) as e:
        assignment_role(replace(caller, branch_id=None))
    assert e.value.status == 403


def test_assignment_command_cas_actor_binding_and_no_new_reason() -> None:
    caller = Caller(uuid4(), uuid4(), None, True)
    c = AssignmentCommand(uuid4(), uuid4(), uuid4(), 1, 1, uuid4(), 1)
    initial = fingerprint(caller, c)
    for changed in [
        replace(c, expected_member_version=2),
        replace(c, trainer_id=uuid4()),
        replace(c, expected_assignment_version=2),
        replace(c, expected_trainer_version=2),
    ]:
        assert fingerprint(caller, changed) != initial
    assert fingerprint(replace(caller, account_id=uuid4()), c) != initial
    with pytest.raises(Rejected):
        fingerprint(caller, replace(c, expected_member_version=True))
    PassAssignmentInput(
        operation_id=c.operation_id,
        expected_member_version=1,
        expected_assignment_version=1,
        trainer_id=c.trainer_id,
        expected_trainer_version=1,
    )
    assert "reason" not in PassAssignmentInput.model_fields
