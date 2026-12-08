# ruff: noqa: F811
"""Authorized monthly preview from actual paid classes, exceptions, and revised performance."""

from contextlib import closing
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.membership_seed import projected
from tests.password_helpers import password_app  # noqa: F401
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import headers
from tests.test_monthly_base_salary import command as base_command
from tests.test_monthly_base_salary import write as base_write
from tests.test_performance_corrections import action, admin, initial
from tests.test_performance_corrections import change as edit
from tests.test_pt_pass_issuance import issue, setup
from tests.test_pt_session_cancellation import cancel, operation
from tests.test_pt_session_registration import activate_trainer, payload, post, preview
from tests.test_support_compensation import body, change, support_class
from tests.test_workforce import scene  # noqa: F401
from tests.test_workforce_compensation import body as rates
from tests.test_workforce_compensation import change as change_rates
from tests.test_workforce_home import body as home_body
from tests.test_workforce_home import destination, move
from y3management.use_cases import Service
from y3management.workforce.public import PerformanceAction

pytestmark = pytest.mark.postgres
BASE = "/api/v1/admin/settlement-components/trainers/"


def get(c: TestClient, t: str, m: str, **query: Any) -> Any:
    return c.get(BASE + t + "/" + m, params=query, headers=headers(c))


def monthly_base(c: TestClient, t: str, m: str, amount: str) -> None:
    assert base_write(c, t, m, base_command(c, t, m, "set", amount)).status_code == 200


@pytest.mark.parametrize("method", ["RATE", "FIXED_AMOUNT"])
def test_only_original_normal_basis_and_whole_month_pages(
    trainer: TrainerScene, method: str
) -> None:
    t, s = trainer, trainer.base
    issued = setup(t, price_won="123001", session_count="5", payment_type=method)
    first = issue(s, issued)
    assert first.status_code == 200
    pass_id = first.json()["pass_record"]["id"]
    assert change_rates(t, rates(t, 50, "12001")).status_code == 200
    activate_trainer(t)
    cmd = payload(t, pass_id, issued["member_id"], s.branch)
    first_cmd = preview(t, cmd)
    assert post(t, first_cmd).status_code == 200
    second_cmd = preview(t, {**cmd, "operation_id": str(uuid4())}, existing=1)
    assert post(t, second_cmd).status_code == 200
    m = cmd["day"][:7]
    monthly_base(s.client, t.trainer, m, "2500000")
    assert change_rates(t, rates(t, 60, "17000")).status_code == 200
    before = projected(s.db)
    response = get(s.client, t.trainer, m, limit=1)
    assert response.status_code == 200
    r = response.json()
    money = "13000" if method == "RATE" else "12001"
    assert r["components"]["ordinary_count"] == 2 and r["components"]["ordinary_won"] == str(
        2 * int(money)
    )
    assert r["components"]["calculated_total_won"] == str(2500000 + 2 * int(money))
    item = r["ordinary_items"][0]
    assert item["paid_won"] == money and item["payment_type"] == method
    basis = (
        {"issued_price_won": "123001", "issued_sessions": "5", "rate_percent": 50}
        if method == "RATE"
        else {"fixed_won": "12001"}
    )
    assert item["basis"] == basis and set(item) == {
        "session_id",
        "slot_start",
        "payment_type",
        "basis",
        "paid_won",
    }
    second = get(s.client, t.trainer, m, limit=1, offset=1, snapshot=r["snapshot"]).json()
    assert second["components"] == r["components"] and second["snapshot"] == r["snapshot"]
    assert second["ordinary_items"][0]["session_id"] != item["session_id"]
    assert get(s.client, t.trainer, m, offset=1).status_code == 422
    assert projected(s.db) == before
    assert cancel(s.client, item["session_id"], operation()).status_code == 200
    assert get(s.client, t.trainer, m, limit=1, offset=1, snapshot=r["snapshot"]).status_code == 409
    assert get(s.client, t.trainer, m).json()["components"]["ordinary_count"] == 1


def test_pending_and_cancellation_and_exact_additional_amounts(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    source = initial(t)
    support, month, _ = support_class(t)
    m = month[:7]
    monthly_base(s.client, t.trainer, m, "2500000")
    changed = edit(
        "edit",
        source_id=source["id"],
        expected_version=0,
        reason="가상 반영",
        description="가상 실적",
        amount_won="300000",
    )
    assert action(s.client, t.trainer, changed).status_code == 200
    c = get(s.client, t.trainer, m).json()["components"]
    assert c["known_subtotal_won"] == "2800000" and c["calculated_total_won"] is None
    assert c["pending_support_count"] == 1 and c["ordinary_count"] == 0
    assert change(s.client, t.trainer, support, body("0", reason="가상 무상")).status_code == 200
    c = get(s.client, t.trainer, m).json()["components"]
    assert c["pending_support_count"] == 0 and c["additional"]["support_count"] == 1
    assert c["calculated_total_won"] == "2800000"
    huge = "9" * 7400
    assert change(s.client, t.trainer, support, body(huge, 1, "가상 수정")).status_code == 200
    assert (
        get(s.client, t.trainer, m).json()["components"]["calculated_total_won"]
        == "1" + "0" * 7393 + "2799999"
    )
    assert cancel(s.client, support, operation()).status_code == 200
    assert get(s.client, t.trainer, m).json()["components"]["calculated_total_won"] == "2800000"
    assert (
        action(
            s.client,
            t.trainer,
            edit("cancel", source_id=source["id"], expected_version=1, reason="가상 취소"),
        ).status_code
        == 200
    )
    assert get(s.client, t.trainer, m).json()["components"]["calculated_total_won"] == "2500000"


def test_no_evidence_explicit_zero_finalized_and_current_scope(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    m = "2090-01"
    before = projected(s.db)
    c = get(s.client, t.trainer, m).json()["components"]
    assert c["base_input"] == "no_evidence" and c["known_subtotal_won"] is None
    assert c["calculated_total_won"] is None and projected(s.db) == before
    monthly_base(s.client, t.trainer, m, "0")
    autre = destination(t)
    with (
        closing(admin(t, s.branch, "review.old")) as old,
        closing(admin(t, autre, "review.new")) as new,
    ):
        assert get(old, t.trainer, m).json()["components"]["calculated_total_won"] == "0"
        assert get(new, t.trainer, m).status_code == 404
        assert move(t, home_body(t, autre)).status_code == 200
        assert get(old, t.trainer, m).status_code == 404
        assert get(new, t.trainer, m).json()["components"]["known_subtotal_won"] == "0"
        with s.db.engine.begin() as db:
            db.execute(
                text("UPDATE settlement_months SET status='FINALIZED' WHERE trainer_id=:t"),
                {"t": t.trainer},
            )
        closed = get(new, t.trainer, m).json()
        assert closed["status"] == "finalized_snapshot_unavailable" and closed["components"] is None
        assert closed["ordinary_items"] == [] and closed["snapshot"] is None


def test_aggregate_can_exceed_numeric_column_precision(trainer: TrainerScene) -> None:
    t, c = trainer, trainer.base.client
    original = [initial(t), initial(t)]
    m = original[0]["month"][:7]
    monthly_base(c, t.trainer, m, "1")
    auth = c.cookies.get("__Host-y3-auth")
    h = headers(c)
    app = c.app
    assert isinstance(app, FastAPI)
    service: Service = app.state.iam_service
    amount = "9" * 131072
    for r in original:
        cmd = PerformanceAction(
            uuid4(),
            "edit",
            source_id=UUID(r["id"]),
            expected_version=0,
            reason="가상 최대 입력",
            description="가상 검증",
            amount_won=amount,
        )
        service.correct_performance(
            auth,
            h["X-CSRF-Token"],
            UUID(t.trainer),
            cmd,
            expected_actor=UUID(h["X-Y3-Expected-Actor"]),
        )
    response = get(c, t.trainer, m)
    assert response.status_code == 200
    totals = response.json()["components"]
    assert totals["additional"]["other_won"] == "1" + "9" * 131071 + "8"
    assert totals["calculated_total_won"] == "1" + "9" * 131072


def test_linked_replacement_moves_one_payment_between_month_reviews(trainer: TrainerScene) -> None:
    from tests.test_performance_corrections import new_trainer

    t, s = trainer, trainer.base
    source = initial(t)
    m = source["month"][:7]
    dest = new_trainer(t, destination(t))
    monthly_base(s.client, t.trainer, m, "10")
    cmd = edit(
        "replace",
        source_id=source["id"],
        expected_version=0,
        reason="가상 대상 정정",
        replacement_trainer=dest,
        occurred_on=source["occurred_on"],
        description="가상 재등록",
        amount_won="90",
    )
    cmd["choice"] = action(s.client, t.trainer, cmd).json()["options"][-1]["key"]
    assert action(s.client, t.trainer, cmd).status_code == 200
    assert action(s.client, t.trainer, cmd).status_code == 200
    old = get(s.client, t.trainer, m).json()["components"]
    new = get(s.client, dest, m).json()["components"]
    assert old["additional"]["other_count"] == 0 and old["known_subtotal_won"] == "10"
    assert new["additional"]["other_count"] == 1 and new["known_subtotal_won"] == "90"
    assert new["base_input"] == "input_required" and new["calculated_total_won"] is None
