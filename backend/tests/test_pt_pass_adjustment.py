# ruff: noqa: F811
"""Dedicated PG: mutable current stock and immutable issue/expiration/adjustment receipts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from tests.membership_seed import projected
from tests.password_helpers import login_password
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import grant_operator, headers
from tests.test_pt_pass_expiration import (
    body as state_body,
)
from tests.test_pt_pass_expiration import (
    change as expire,
)
from tests.test_pt_pass_expiration import (
    created,
    detail,
)
from tests.test_pt_pass_expiration import (
    receipt as state_receipt,
)
from tests.test_pt_pass_issuance import receipt as issue_receipt
from tests.test_workforce import Scene, activity, scene  # noqa: F401
from tests.test_workforce_integrity import branch_actor, wait_for_owned_block
from y3management.audit.infrastructure import Audit
from y3management.contracts import Rejected
from y3management.pt_operations.adjustment_repository import AdjustmentRepository

pytestmark = pytest.mark.postgres
BASE = "/api/v1/admin/pass-management/passes"


def body(balance: int, state: int, delta: str, reason: str = "가상 수동 조정") -> dict[str, Any]:
    return {
        "operation_id": str(uuid4()),
        "expected_balance_version": balance,
        "expected_state_version": state,
        "delta": delta,
        "reason": reason,
    }


def adjust(s: Scene, ident: str, payload: dict[str, Any], client: Any = None) -> Any:
    c = client or s.client
    return c.post(BASE + "/" + ident + "/adjustments", headers=headers(c), json=payload)


def receipt(s: Scene, operation: str, client: Any = None) -> Any:
    c = client or s.client
    return c.get("/api/v1/admin/pass-adjustment-operations/" + operation, headers=headers(c))


def test_adjustment_exact_zero_above_initial_and_expiration_receipt_snapshots(
    trainer: TrainerScene,
) -> None:
    t = trainer
    s = t.base
    ident, issued, original = created(t)
    old_expire = state_body(1)
    expired = expire(s, ident, old_expire)
    assert expired.status_code == 200
    committed = expired.json()["committed_state"]
    assert committed["remaining_sessions"] == "5"
    command = body(1, 2, "9223372036854775808")
    changed = adjust(s, ident, command)
    assert changed.status_code == 200
    current = changed.json()["current_state"]
    huge = "9223372036854775813"
    assert (
        current["remaining_sessions"] == huge
        and current["manual_expired"]
        and current["balance_version"] == 2
    )
    old = state_receipt(s, old_expire["operation_id"]).json()
    assert (
        old["committed_state"] == committed and old["current_state"]["remaining_sessions"] == huge
    )
    assert expire(s, ident, old_expire).json() == old
    assert issue_receipt(s, issued["operation_id"]).json() == original
    # A new no-op expiration snapshots current balance, independently of its old state version.
    no_expire = state_body(2)
    r = expire(s, ident, no_expire)
    assert not r.json()["changed"]
    assert r.json()["committed_state"]["remaining_sessions"] == huge
    assert (
        adjust(s, ident, body(2, 2, "-" + huge)).json()["current_state"]["remaining_sessions"]
        == "0"
    )
    assert detail(s, ident).json()["manual_expired"]
    assert (
        state_receipt(s, no_expire["operation_id"]).json()["committed_state"]["remaining_sessions"]
        == huge
    )
    # Explicit release at zero retains zero; a later addition does not rewrite its receipt.
    release = state_body(2, False)
    r = expire(s, ident, release)
    assert r.status_code == 200
    assert r.json()["committed_state"]["remaining_sessions"] == "0"
    assert adjust(s, ident, body(3, 3, "2")).status_code == 200
    assert (
        state_receipt(s, release["operation_id"]).json()["committed_state"]["remaining_sessions"]
        == "0"
    )
    assert (
        state_receipt(s, release["operation_id"]).json()["current_state"]["remaining_sessions"]
        == "2"
    )
    before = projected(s.db)
    last_activity = activity(s.db)
    assert (
        receipt(s, command["operation_id"]).json()["committed_balance"]
        == changed.json()["committed_balance"]
    )
    assert adjust(s, ident, command).status_code == 200
    assert projected(s.db) == before and activity(s.db) == last_activity
    zero = body(4, 3, "-000")
    no = adjust(s, ident, zero)
    assert no.status_code == 200 and not no.json()["changed"]
    assert no.json()["current_state"]["balance_version"] == 4 and activity(s.db) == last_activity
    before = projected(s.db)
    assert adjust(s, ident, body(3, 3, "0")).status_code == 409
    assert adjust(s, ident, body(4, 2, "0")).status_code == 409
    assert adjust(s, ident, body(4, 3, "-3")).status_code == 409
    assert adjust(s, ident, {**command, "reason": "다른 명령"}).status_code == 409
    assert projected(s.db) == before


def test_inactive_issued_branch_and_ba_operator_scope_remain_independent(
    trainer: TrainerScene, password_app: Any
) -> None:
    t = trainer
    s = t.base
    pass_b, issued, _ = created(t)
    from tests.test_pt_pass_issuance import issue

    original_a = issue(
        s, {**issued, "operation_id": str(uuid4()), "issued_branch_id": s.branch}
    ).json()
    pass_a = original_a["pass_record"]["id"]
    with closing(branch_actor(s, password_app[2])) as ba:
        grant_operator(s, "workforce.branch", issued["issued_branch_id"])
        login_password(ba, password_app[2], "workforce.branch")
        ba_headers = headers(ba)  # First role_headers /me belongs to fixture preparation.
        before = projected(s.db)
        assert (
            ba.post(
                BASE + "/" + pass_b + "/adjustments", headers=ba_headers, json=body(1, 1, "1")
            ).status_code
            == 404
        )
        assert projected(s.db) == before
        with s.db.engine.begin() as db:
            db.execute(
                text(
                    "UPDATE organization_branches SET "
                    "active=false,row_version=row_version+1 WHERE id=:i"
                ),
                {"i": s.branch},
            )
        command = body(1, 1, "-5")
        assert adjust(s, pass_a, command, ba).status_code == 200
        assert detail(s, pass_a, ba).json()["remaining_sessions"] == "0"
        assert receipt(s, command["operation_id"]).status_code == 404  # other Actor, even Master
        actor = headers(ba)["X-Y3-Expected-Actor"]
        account = s.client.get("/api/v1/admin/accounts/" + actor).json()
        moved = s.client.patch(
            "/api/v1/admin/accounts/" + actor + "/access",
            headers=headers(s.client),
            json={"expected_version": account["version"], "branch_id": issued["issued_branch_id"]},
        )
        assert moved.status_code == 200
        ba.cookies.clear()
        login_password(ba, password_app[2], "workforce.branch")
        ba_headers = headers(ba)
        before = projected(s.db)
        assert (
            ba.get(
                "/api/v1/admin/pass-adjustment-operations/" + command["operation_id"],
                headers=ba_headers,
            ).status_code
            == 404
        )
        assert (
            ba.post(
                BASE + "/" + pass_a + "/adjustments", headers=ba_headers, json=command
            ).status_code
            == 404
        )
        assert projected(s.db) == before


@pytest.mark.parametrize("failure", ["audit", "actor"])
def test_adjustment_audit_and_final_actor_failure_roll_back_all_facts(
    trainer: TrainerScene, monkeypatch: Any, failure: str
) -> None:
    s = trainer.base
    ident, _, _ = created(trainer)
    h = headers(s.client)
    before = projected(s.db)
    original = Audit.append_adjustment

    def fail(self: Any, event: Any) -> None:
        original(self, event)
        if failure == "audit":
            raise Rejected(503, "unavailable")
        self.s.execute(
            text("DELETE FROM iam_admin_grants WHERE account_id=:i"), {"i": event.actor_id}
        )

    monkeypatch.setattr(Audit, "append_adjustment", fail)
    r = s.client.post(BASE + "/" + ident + "/adjustments", headers=h, json=body(1, 1, "1"))
    assert r.status_code == (503 if failure == "audit" else 401) and projected(s.db) == before


def test_database_numeric_limit_is_validation_and_full_rollback(
    trainer: TrainerScene, monkeypatch: Any
) -> None:
    s = trainer.base
    ident, _, _ = created(trainer)
    before = projected(s.db)
    original = AdjustmentRepository.version

    def technical_limit(self: Any, *args: Any) -> Any:
        return replace(original(self, *args), remaining_sessions="9" * 131072)

    monkeypatch.setattr(AdjustmentRepository, "version", technical_limit)
    r = adjust(s, ident, body(1, 1, "1"))
    assert r.status_code == 422 and projected(s.db) == before


@pytest.mark.parametrize(
    "bad",
    [
        {"delta": 1},
        {"delta": "NaN"},
        {"delta": "1.5"},
        {"delta": "1e3"},
        {"reason": " "},
        {"reason": "private-marker" * 30},
        {"expected_balance_version": True},
        {"extra": "private-marker"},
    ],
)
def test_strict_signed_quantity_and_reason_no_echo(
    trainer: TrainerScene, bad: dict[str, Any]
) -> None:
    s = trainer.base
    ident, _, _ = created(trainer)
    before = projected(s.db)
    r = adjust(s, ident, {**body(1, 1, "1"), **bad})
    assert r.status_code == 422 and "private-marker" not in r.text and projected(s.db) == before


@pytest.mark.parametrize("mode", ["duplicate", "operation_conflict", "stale_noop"])
def test_adjustment_installation_gate_serializes_exact_duplicate_or_cas(
    trainer: TrainerScene, monkeypatch: Any, mode: str
) -> None:
    s = trainer.base
    ident, _, _ = created(trainer)
    h = headers(s.client)
    leading = body(1, 1, "1")
    trailing = (
        leading
        if mode == "duplicate"
        else (
            {**leading, "reason": "다른 명령"} if mode == "operation_conflict" else body(1, 1, "0")
        )
    )
    entered, release = Event(), Event()
    holders = []
    waiters = []
    original = Audit.append_adjustment

    def pause(self: Any, e: Any) -> None:
        original(self, e)
        holders.append(self.s.execute(text("SELECT pg_backend_pid()")).scalar_one())
        entered.set()
        assert release.wait(10)

    def observe(conn: Any, _cursor: Any, sql: str, *args: Any) -> None:
        pid = conn.connection.driver_connection.info.backend_pid
        if (
            entered.is_set()
            and not release.is_set()
            and pid not in holders
            and "pg_blocking_pids" not in sql
        ):
            waiters.append(pid)

    monkeypatch.setattr(Audit, "append_adjustment", pause)
    event.listen(s.db.engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                s.client.post, BASE + "/" + ident + "/adjustments", headers=h, json=leading
            )
            try:
                assert entered.wait(5)
                second = pool.submit(
                    s.client.post, BASE + "/" + ident + "/adjustments", headers=h, json=trailing
                )
                wait_for_owned_block(s.db, holders[0], waiters)
            finally:
                release.set()
            a, b = first.result(timeout=10), second.result(timeout=10)
            assert a.status_code == 200 and b.status_code == (200 if mode == "duplicate" else 409)
            if mode == "duplicate":
                assert a.json() == b.json()
    finally:
        event.remove(s.db.engine, "before_cursor_execute", observe)
    assert detail(s, ident).json()["balance_version"] == 2
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_pass_balance_versions")) == 2
        assert db.scalar(text("SELECT count(*) FROM pt_pass_adjustment_operations")) == 1
        assert db.scalar(text("SELECT count(*) FROM audit_pass_adjustment_events")) == 1


@pytest.mark.parametrize("absolute", [False, True])
def test_adjustment_original_deadline_crossing_rolls_back_without_touch_rescue(
    trainer: TrainerScene, monkeypatch: Any, absolute: bool
) -> None:
    t = trainer
    s = t.base
    ident, _, _ = created(t)
    payload = body(1, 1, "1")
    actor = headers(s.client)["X-Y3-Expected-Actor"]
    nonce = csrf(s.client)
    with s.db.session() as db:
        if absolute:
            db.execute(
                text("""WITH shifted AS (UPDATE iam_security_states
              SET expires_at=clock_timestamp()+interval '2 seconds'
              WHERE id IN (SELECT id FROM iam_sessions WHERE account_id=:a) RETURNING id,expires_at)
              UPDATE iam_sessions s SET expires_at=shifted.expires_at,
                created_at=shifted.expires_at-interval '8 hours',
                last_activity=shifted.expires_at-interval '1 minute'
              FROM shifted WHERE s.id=shifted.id"""),
                {"a": actor},
            )
        else:
            db.execute(
                text("""UPDATE iam_sessions SET created_at=clock_timestamp()-interval '31 minutes',

              last_activity=clock_timestamp()-interval '29 minutes 58 seconds'
              WHERE account_id=:a"""),
                {"a": actor},
            )
        db.commit()
    before = projected(s.db)
    observed = []
    original = Audit.append_adjustment

    def delay(self: Any, e: Any) -> None:
        original(self, e)
        q = text("""SELECT last_activity+interval '30 minutes'>clock_timestamp(),
          expires_at>clock_timestamp()
          FROM iam_sessions WHERE account_id=:a""")
        observed.append(tuple(self.s.execute(q, {"a": actor}).one()))
        self.s.execute(text("SELECT pg_sleep(1.1)"))
        self.s.execute(text("SELECT pg_sleep(1.1)"))
        observed.append(tuple(self.s.execute(q, {"a": actor}).one()))

    monkeypatch.setattr(Audit, "append_adjustment", delay)
    r = s.client.post(
        BASE + "/" + ident + "/adjustments",
        headers={"X-Y3-Expected-Actor": actor, "Origin": ORIGIN, "X-CSRF-Token": nonce},
        json=payload,
    )
    assert r.status_code == 401 and observed[0] == (True, True)
    assert observed[1][int(absolute)] is False
    assert projected(s.db) == before
