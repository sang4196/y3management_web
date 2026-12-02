# ruff: noqa: F811
"""Admin support pair commands: preserved business data and independent activity/login facts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from tests.membership_seed import projected
from tests.password_helpers import call, login_password, reset_request
from tests.test_account_lifecycle import mutate
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_trainer import TrainerScene, source, trainer  # noqa:F401
from tests.test_iam_trainer_roles import body as role_body
from tests.test_iam_trainer_roles import change as role_change
from tests.test_membership import grant_operator, headers
from tests.test_membership import send as member_send
from tests.test_membership_home import command as home_body
from tests.test_membership_home import move
from tests.test_pt_pass_assignment import target
from tests.test_pt_pass_expiration import created
from tests.test_workforce import Scene, activity, scene  # noqa:F401
from tests.test_workforce_integrity import branch_actor, wait_for_owned_block
from y3management.audit.infrastructure import Audit
from y3management.contracts import Rejected

pytestmark = pytest.mark.postgres
BASE = "/api/v1/admin/members/"


def body(
    version: int = 0, member: int = 1, granted: bool = True, trainer_version: int | None = 1
) -> dict[str, Any]:
    return {
        "operation_id": str(uuid4()),
        "expected_support_version": version,
        "expected_member_version": member,
        "desired_granted": granted,
        "expected_trainer_version": trainer_version if granted else None,
    }


def change(s: Scene, member: str, trainer: str, payload: dict[str, Any], client: Any = None) -> Any:
    c = client or s.client
    return c.post(BASE + member + "/supports/" + trainer, headers=headers(c), json=payload)


def detail(s: Scene, member: str, trainer: str, client: Any = None) -> Any:
    c = client or s.client
    return c.get(BASE + member + "/supports/" + trainer, headers=headers(c))


def receipt(s: Scene, operation: str, client: Any = None) -> Any:
    c = client or s.client
    return c.get("/api/v1/admin/member-support-operations/" + operation, headers=headers(c))


def old_rows(s: Scene) -> dict[str, str]:
    return {
        k: v
        for k, v in projected(s.db).items()
        if not k.startswith("pt_member_support_")
        and k not in {"audit_member_support_events", "iam_sessions"}
    }


def test_support_grant_release_regrant_exact_receipts_clock_audit_and_business_preservation(
    trainer: TrainerScene,
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    member = issued["member_id"]
    h = headers(s.client)
    baseline = projected(s.db)
    assert detail(s, member, t.trainer).json()["entry"]["support"]["version"] == 0
    assert change(s, member, t.trainer, body(granted=False)).status_code == 404
    assert projected(s.db) == baseline  # no empty pair/head/receipt or read-side write
    before = old_rows(s)
    c = body()
    first = change(s, member, t.trainer, c)
    assert first.status_code == 200 and first.json()["committed_support"]["granted"]
    assert old_rows(s) == before
    assert change(s, member, t.trainer, body(1, granted=False)).status_code == 200
    assert change(s, member, t.trainer, body(2)).status_code == 200
    historical = receipt(s, c["operation_id"]).json()
    assert historical["committed_support"] == first.json()["committed_support"]
    assert (
        historical["current_support"]["version"] == 3 and historical["current_support"]["granted"]
    )
    before = projected(s.db)
    active = activity(s.db)
    assert change(s, member, t.trainer, c).json() == historical
    assert projected(s.db) == before and activity(s.db) == active
    noop = change(s, member, t.trainer, body(3))
    assert noop.status_code == 200 and not noop.json()["changed"]
    assert activity(s.db) == active
    before = projected(s.db)
    assert change(s, member, t.trainer, body(0)).status_code == 409
    assert (
        change(
            s, member, t.trainer, {**c, "desired_granted": False, "expected_trainer_version": None}
        ).status_code
        == 409
    )
    assert projected(s.db) == before
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM audit_member_support_events")) == 3
        assert db.scalar(text("SELECT count(*) FROM pt_member_support_versions")) == 4
        assert db.scalar(
            text(
                "SELECT bool_and(v.recorded_at=o.recorded_at AND o.recorded_at=a.recorded_at AND "
                "o.recorded_at=o.validated_at) FROM pt_member_support_versions v JOIN "
                "pt_member_support_operations o ON o.operation_id=v.source_operation_id JOIN "
                "audit_member_support_events a ON a.operation_id=o.operation_id"
            )
        )
    assert first.json()["committed_support"]["recorded_at"].endswith(("Z", "+00:00"))
    assert h["X-Y3-Expected-Actor"]


@pytest.mark.parametrize("home_active", [False, True])
@pytest.mark.parametrize(
    "login_state", ["none", "pending", "active", "blocked", "recovery", "revoked"]
)
def test_support_active_parties_home_and_login_are_independent(
    trainer: TrainerScene, home_active: bool, login_state: str
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    member = issued["member_id"]
    other = call(
        s.client, "/admin/branches", csrf(s.client), {"code": "SUPPORT", "name": "가상 지원 소속"}
    ).json()["id"]
    new = target(t, other)
    if login_state != "none":
        token = source(new.issue())
        if login_state != "pending":
            assert new.complete(token).status_code == 204
        if login_state == "blocked":
            account = call(
                s.client, "/admin/account-lifecycle/lookup", csrf(s.client), {"login_id": new.login}
            ).json()
            assert mutate(new, account, "status", status="DISABLED").status_code == 200
        if login_state == "recovery":
            assert reset_request(s.client, new.state()["account_id"]).status_code == 201
        if login_state == "revoked":
            assert role_change(new, role_body(new, False)).status_code == 200
    if not home_active:
        with s.db.engine.begin() as db:
            db.execute(
                text(
                    "UPDATE organization_branches SET active=false,row_version=row_version+1 WHERE"
                    " id IN (:a,:b)"
                ),
                {"a": s.branch, "b": other},
            )
    before = old_rows(s)
    r = change(s, member, new.trainer, body())
    assert r.status_code == 200 and old_rows(s) == before
    assert new.signin().status_code == (204 if login_state == "active" else 401)


def test_support_relation_survives_business_home_login_changes_and_release_needs_no_activity(
    trainer: TrainerScene,
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    member = issued["member_id"]
    c = body()
    assert change(s, member, t.trainer, c).status_code == 200
    token = source(t.issue())
    assert t.complete(token).status_code == 204
    t.active(False)
    assert detail(s, member, t.trainer).json()["entry"]["support"]["granted"]
    t.active(True)
    assert detail(s, member, t.trainer).json()["entry"]["support"]["granted"]
    t.active(False)
    # Account transitions preserve an existing relation independently of business activity.
    account = call(
        s.client, "/admin/account-lifecycle/lookup", csrf(s.client), {"login_id": t.login}
    ).json()
    blocked = mutate(t, account, "status", status="DISABLED")
    assert (
        blocked.status_code == 200
        and detail(s, member, t.trainer).json()["entry"]["support"]["granted"]
    )
    assert mutate(t, blocked.json(), "restore").status_code == 200
    assert detail(s, member, t.trainer).json()["entry"]["support"]["granted"]
    assert (
        member_send(
            s,
            {"operation_id": str(uuid4()), "expected_member_version": 1},
            "/" + member + "/deactivate",
        ).status_code
        == 200
    )
    assert move(s, member, home_body(issued["issued_branch_id"], 2)).status_code == 200
    with s.db.engine.begin() as db:
        db.execute(text("UPDATE organization_branches SET active=false,row_version=row_version+1"))
    assert detail(s, member, t.trainer).json()["entry"]["support"]["granted"]
    assert receipt(s, c["operation_id"]).json()["committed_support"]["granted"]
    before = old_rows(s)
    assert change(s, member, t.trainer, body(1, member=3, granted=False)).status_code == 200
    assert old_rows(s) == before
    assert change(s, member, t.trainer, body(2, member=3)).status_code == 409
    assert not detail(s, member, t.trainer).json()["entry"]["support"]["granted"]
    t.active(True)
    assert not detail(s, member, t.trainer).json()["entry"]["support"]["granted"]


@pytest.mark.parametrize("inactive", ["member", "trainer"])
def test_support_new_grant_requires_both_business_active_no_partial_pair(
    trainer: TrainerScene, inactive: str
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    member = issued["member_id"]
    if inactive == "trainer":
        t.active(False)
    else:
        assert (
            member_send(
                s,
                {"operation_id": str(uuid4()), "expected_member_version": 1},
                "/" + member + "/deactivate",
            ).status_code
            == 200
        )
    before = projected(s.db)
    c = body(
        member=2 if inactive == "member" else 1, trainer_version=2 if inactive == "trainer" else 1
    )
    assert change(s, member, t.trainer, c).status_code == 409 and projected(s.db) == before


def test_support_current_home_admin_not_issued_operator_and_original_actor_receipt(
    trainer: TrainerScene, password_app: Any
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    member = issued["member_id"]
    with closing(branch_actor(s, password_app[2])) as ba:
        grant_operator(s, "workforce.branch", issued["issued_branch_id"])
        login_password(ba, password_app[2], "workforce.branch")
        h = headers(ba)
        c = body()
        assert change(s, member, t.trainer, c, ba).status_code == 200
        assert receipt(s, c["operation_id"]).status_code == 404
        assert move(s, member, home_body(issued["issued_branch_id"])).status_code == 200
        before = projected(s.db)
        for suffix in ["/supports", "/support-trainers", "/supports/" + t.trainer]:
            assert ba.get(BASE + member + suffix, headers=h).status_code == 404
        assert (
            ba.post(
                BASE + member + "/supports/" + t.trainer,
                headers=h,
                json=body(1, member=2, granted=False),
            ).status_code
            == 404
        )
        assert (
            ba.get(
                "/api/v1/admin/member-support-operations/" + c["operation_id"], headers=h
            ).status_code
            == 404
        )
        assert projected(s.db) == before


@pytest.mark.parametrize("failure", ["audit", "actor", "target"])
def test_support_audit_actor_target_failure_rolls_back_initial_pair(
    trainer: TrainerScene, monkeypatch: Any, failure: str
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    h = headers(s.client)
    before = projected(s.db)
    original = Audit.append_support

    def fail(self: Any, event: Any) -> None:
        original(self, event)
        if failure == "audit":
            raise Rejected(503, "unavailable")
        if failure == "actor":
            self.s.execute(
                text("DELETE FROM iam_admin_grants WHERE account_id=:i"), {"i": event.actor_id}
            )
        else:
            self.s.execute(
                text(
                    "UPDATE workforce_trainers SET active=false,row_version=row_version+1 WHERE "
                    "id=:i"
                ),
                {"i": t.trainer},
            )

    monkeypatch.setattr(Audit, "append_support", fail)
    r = s.client.post(BASE + issued["member_id"] + "/supports/" + t.trainer, headers=h, json=body())
    assert (
        r.status_code == {"audit": 503, "actor": 401, "target": 409}[failure]
        and projected(s.db) == before
    )


@pytest.mark.parametrize("mode", ["duplicate", "operation_conflict", "stale_noop"])
def test_support_installation_gate_serializes_exact_duplicate_or_cas(
    trainer: TrainerScene, monkeypatch: Any, mode: str
) -> None:
    s = trainer.base
    ident, issued, _ = created(trainer)
    new = trainer
    path = BASE + issued["member_id"] + "/supports/" + new.trainer
    h = headers(s.client)
    leading = body()
    trailing = (
        leading
        if mode == "duplicate"
        else (
            {**leading, "desired_granted": False, "expected_trainer_version": None}
            if mode == "operation_conflict"
            else body()
        )
    )
    entered, release = Event(), Event()
    holders = []
    waiters = []
    original = Audit.append_support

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

    monkeypatch.setattr(Audit, "append_support", pause)
    event.listen(s.db.engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(s.client.post, path, headers=h, json=leading)
            try:
                assert entered.wait(5)
                second = pool.submit(s.client.post, path, headers=h, json=trailing)
                wait_for_owned_block(s.db, holders[0], waiters)
            finally:
                release.set()
            a, b = first.result(timeout=10), second.result(timeout=10)
            assert a.status_code == 200 and b.status_code == (200 if mode == "duplicate" else 409)
            if mode == "duplicate":
                assert a.json() == b.json()
    finally:
        event.remove(s.db.engine, "before_cursor_execute", observe)
    assert detail(s, issued["member_id"], new.trainer).json()["entry"]["support"]["version"] == 1
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_member_support_versions")) == 2
        assert db.scalar(text("SELECT count(*) FROM pt_member_support_operations")) == 1
        assert db.scalar(text("SELECT count(*) FROM audit_member_support_events")) == 1


@pytest.mark.parametrize("absolute", [False, True])
def test_support_original_deadline_crossing_rolls_back_without_touch_rescue(
    trainer: TrainerScene, monkeypatch: Any, absolute: bool
) -> None:
    t = trainer
    s = t.base
    ident, issued, _ = created(t)
    new = t
    path = BASE + issued["member_id"] + "/supports/" + new.trainer
    payload = body()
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
    original = Audit.append_support

    def delay(self: Any, e: Any) -> None:
        original(self, e)
        q = text("""SELECT last_activity+interval '30 minutes'>clock_timestamp(),
          expires_at>clock_timestamp()
          FROM iam_sessions WHERE account_id=:a""")
        observed.append(tuple(self.s.execute(q, {"a": actor}).one()))
        self.s.execute(text("SELECT pg_sleep(1.1)"))
        self.s.execute(text("SELECT pg_sleep(1.1)"))
        observed.append(tuple(self.s.execute(q, {"a": actor}).one()))

    monkeypatch.setattr(Audit, "append_support", delay)
    r = s.client.post(
        path,
        headers={"X-Y3-Expected-Actor": actor, "Origin": ORIGIN, "X-CSRF-Token": nonce},
        json=payload,
    )
    assert r.status_code == 401 and observed[0] == (True, True)
    assert observed[1][int(absolute)] is False
    assert projected(s.db) == before
