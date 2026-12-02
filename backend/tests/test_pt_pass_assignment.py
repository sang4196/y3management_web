# ruff: noqa: F811
"""Dedicated PG: current Home authority and independent target eligibility."""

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
from tests.test_iam_trainer import TrainerScene, source, trainer  # noqa: F401
from tests.test_iam_trainer_roles import body as role_body
from tests.test_iam_trainer_roles import change as role_change
from tests.test_membership import get as member_get
from tests.test_membership import grant_operator, headers
from tests.test_membership import send as member_send
from tests.test_membership_home import command as home_command
from tests.test_membership_home import move as member_move
from tests.test_pt_pass_adjustment import adjust
from tests.test_pt_pass_adjustment import body as balance_body
from tests.test_pt_pass_expiration import body as state_body
from tests.test_pt_pass_expiration import change as expire
from tests.test_pt_pass_expiration import created
from tests.test_pt_pass_issuance import receipt as issue_receipt
from tests.test_workforce import Scene, activity, scene  # noqa: F401
from tests.test_workforce_integrity import branch_actor, wait_for_owned_block
from y3management.audit.infrastructure import Audit
from y3management.contracts import Rejected

pytestmark = pytest.mark.postgres
BASE = "/api/v1/admin/members/"


def target(t: TrainerScene, home: str | None = None) -> TrainerScene:
    s = t.base
    r = s.send({**s.body(), "name": "가상 새 담당", "home_branch_id": home or s.branch})
    assert r.status_code == 201
    return TrainerScene(s, r.json()["trainer"]["id"], t.recipient, t.password, t.login)


def body(
    target_id: str, assigned: int = 1, member: int = 1, trainer_version: int = 1
) -> dict[str, Any]:
    return {
        "operation_id": str(uuid4()),
        "expected_assignment_version": assigned,
        "expected_member_version": member,
        "trainer_id": target_id,
        "expected_trainer_version": trainer_version,
    }


def assign(s: Scene, member: str, ident: str, payload: dict[str, Any], client: Any = None) -> Any:
    c = client or s.client
    return c.post(BASE + member + "/passes/" + ident + "/trainer", headers=headers(c), json=payload)


def detail(s: Scene, member: str, ident: str, client: Any = None) -> Any:
    c = client or s.client
    return c.get(BASE + member + "/passes/" + ident, headers=headers(c))


def receipt(s: Scene, operation: str, client: Any = None) -> Any:
    c = client or s.client
    return c.get("/api/v1/admin/pass-assignment-operations/" + operation, headers=headers(c))


def preserved(s: Scene) -> dict[str, str]:
    return {
        k: v
        for k, v in projected(s.db).items()
        if not k.startswith("pt_pass_assignment_")
        and k not in {"audit_pass_assignment_events", "iam_sessions"}
    }


@pytest.mark.parametrize("home_active", [False, True])
@pytest.mark.parametrize(
    "login_state", ["none", "pending", "active", "blocked", "recovery", "revoked"]
)
def test_active_target_home_and_login_eligibility_are_independent(
    trainer: TrainerScene, home_active: bool, login_state: str
) -> None:
    t = trainer
    s = t.base
    ident, issued, _ = created(t)
    home = call(
        s.client, "/admin/branches", csrf(s.client), {"code": "TARGET", "name": "가상 대상 소속"}
    ).json()["id"]
    new = target(t, home)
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
                    " id=:i"
                ),
                {"i": home},
            )
    candidates = s.client.get(
        BASE + issued["member_id"] + "/assignment-trainers", headers=headers(s.client)
    )
    assert candidates.status_code == 200 and new.trainer in {
        x["id"] for x in candidates.json()["items"]
    }
    before = preserved(s)
    r = assign(s, issued["member_id"], ident, body(new.trainer))
    assert r.status_code == 200
    assert r.json()["current_assignment"]["trainer_id"] == new.trainer and preserved(s) == before
    assert new.signin().status_code == (204 if login_state == "active" else 401)


def test_zero_expired_inactive_member_home_old_trainer_preserve_originals(
    trainer: TrainerScene, password_app: Any
) -> None:
    t = trainer
    s = t.base
    ident, issued, original = created(t)
    new = target(t)
    with closing(branch_actor(s, password_app[2])) as ba:
        assert adjust(s, ident, balance_body(1, 1, "-5")).status_code == 200
        assert expire(s, ident, state_body(1)).status_code == 200
        assert (
            member_send(
                s,
                {"operation_id": str(uuid4()), "expected_member_version": 1},
                "/" + issued["member_id"] + "/deactivate",
            ).status_code
            == 200
        )
        t.active(False)
        with s.db.engine.begin() as db:
            db.execute(
                text(
                    "UPDATE organization_branches SET active=false,row_version=row_version+1 WHERE"
                    " id=:i"
                ),
                {"i": s.branch},
            )
        h = headers(ba)
        before = preserved(s)
        current = detail(s, issued["member_id"], ident, ba).json()["pass_record"]
        assert (
            not current["trainer_active"]
            and current["remaining_sessions"] == "0"
            and current["manual_expired"]
        )
        c = body(new.trainer, member=2)
        r = ba.post(BASE + issued["member_id"] + "/passes/" + ident + "/trainer", headers=h, json=c)
        assert (
            r.status_code == 200 and r.json()["committed_assignment"]["trainer_id"] == new.trainer
        )
        assert (
            preserved(s) == before and issue_receipt(s, issued["operation_id"]).json() == original
        )
        last_activity = activity(s.db)
        before = projected(s.db)
        assert receipt(s, c["operation_id"], ba).json() == r.json()
        assert assign(s, issued["member_id"], ident, c, ba).json() == r.json()
        assert projected(s.db) == before and activity(s.db) == last_activity
        noop = assign(s, issued["member_id"], ident, body(new.trainer, assigned=2, member=2), ba)
        assert noop.status_code == 200 and not noop.json()["changed"]
        assert activity(s.db) == last_activity
        before = projected(s.db)
        assert (
            assign(
                s, issued["member_id"], ident, body(new.trainer, assigned=1, member=2), ba
            ).status_code
            == 409
        )
        assert (
            assign(s, issued["member_id"], ident, {**c, "trainer_id": t.trainer}, ba).status_code
            == 409
        )
        assert projected(s.db) == before


def test_current_member_home_and_original_actor_for_receipt_not_issued_or_operator(
    trainer: TrainerScene, password_app: Any
) -> None:
    t = trainer
    s = t.base
    ident, issued, _ = created(t)
    new = target(t)
    member = issued["member_id"]
    with closing(branch_actor(s, password_app[2])) as ba:
        grant_operator(s, "workforce.branch", issued["issued_branch_id"])
        login_password(ba, password_app[2], "workforce.branch")
        h = headers(ba)
        assert ba.get(BASE + member + "/passes", headers=h).status_code == 200
        c = body(new.trainer)
        assert assign(s, member, ident, c, ba).status_code == 200
        assert receipt(s, c["operation_id"]).status_code == 404
        actor = h["X-Y3-Expected-Actor"]

        def change_scope(branch: str) -> None:
            current = s.client.get("/api/v1/admin/accounts/" + actor).json()
            r = s.client.patch(
                "/api/v1/admin/accounts/" + actor + "/access",
                headers=headers(s.client),
                json={"expected_version": current["version"], "branch_id": branch},
            )
            assert r.status_code == 200
            ba.cookies.clear()
            login_password(ba, password_app[2], "workforce.branch")

        change_scope(issued["issued_branch_id"])
        h = headers(ba)
        before = projected(s.db)
        assert ba.get(BASE + member + "/passes", headers=h).status_code == 404
        assert (
            ba.get(
                "/api/v1/admin/pass-assignment-operations/" + c["operation_id"], headers=h
            ).status_code
            == 404
        )
        assert (
            ba.post(BASE + member + "/passes/" + ident + "/trainer", headers=h, json=c).status_code
            == 404
        )
        assert projected(s.db) == before
        change_scope(s.branch)
        assert member_move(s, member, home_command(issued["issued_branch_id"])).status_code == 200
        h = headers(ba)
        assert (
            member_get(s, "/" + member, ba).status_code == 200
        )  # Operator(B) still edits the Member.
        before = projected(s.db)
        assert ba.get(BASE + member + "/passes", headers=h).status_code == 404
        assert ba.get(BASE + member + "/assignment-trainers", headers=h).status_code == 404
        assert (
            ba.get(
                "/api/v1/admin/pass-assignment-operations/" + c["operation_id"], headers=h
            ).status_code
            == 404
        )
        assert (
            ba.post(BASE + member + "/passes/" + ident + "/trainer", headers=h, json=c).status_code
            == 404
        )
        assert projected(s.db) == before


@pytest.mark.parametrize(
    "damage",
    [
        "stale_member",
        "stale_assignment",
        "stale_trainer",
        "inactive_target",
        "foreign_target",
        "wrong_member",
    ],
)
def test_actual_relation_current_facts_and_cas_rejections_preserve_rows(
    trainer: TrainerScene, damage: str
) -> None:
    t = trainer
    s = t.base
    ident, issued, _ = created(t)
    new = target(t)
    member = issued["member_id"]
    c = body(new.trainer)
    if damage == "stale_member":
        c["expected_member_version"] = 2
    if damage == "stale_assignment":
        c["expected_assignment_version"] = 2
    if damage == "stale_trainer":
        c["expected_trainer_version"] = 2
    if damage == "inactive_target":
        new.active(False)
    if damage == "foreign_target":
        c["trainer_id"] = str(uuid4())
    if damage == "wrong_member":
        from tests.test_membership import body as member_body

        member = member_send(s, member_body(s)).json()["committed_member"]["id"]
    before = projected(s.db)
    assert assign(s, member, ident, c).status_code == (
        404 if damage in {"foreign_target", "wrong_member"} else 409
    )
    assert projected(s.db) == before


@pytest.mark.parametrize("failure", ["audit", "actor", "target"])
def test_assignment_audit_final_actor_and_target_failure_rollback(
    trainer: TrainerScene, monkeypatch: Any, failure: str
) -> None:
    t = trainer
    s = t.base
    ident, issued, _ = created(t)
    new = target(t)
    h = headers(s.client)
    before = projected(s.db)
    original = Audit.append_assignment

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
                {"i": new.trainer},
            )

    monkeypatch.setattr(Audit, "append_assignment", fail)
    r = s.client.post(
        BASE + issued["member_id"] + "/passes/" + ident + "/trainer",
        headers=h,
        json=body(new.trainer),
    )
    assert (
        r.status_code == {"audit": 503, "actor": 401, "target": 409}[failure]
        and projected(s.db) == before
    )


@pytest.mark.parametrize("mode", ["duplicate", "operation_conflict", "stale_noop"])
def test_assignment_installation_gate_serializes_exact_duplicate_or_cas(
    trainer: TrainerScene, monkeypatch: Any, mode: str
) -> None:
    s = trainer.base
    ident, issued, _ = created(trainer)
    new = target(trainer)
    path = BASE + issued["member_id"] + "/passes/" + ident + "/trainer"
    h = headers(s.client)
    leading = body(new.trainer)
    trailing = (
        leading
        if mode == "duplicate"
        else (
            {**leading, "trainer_id": trainer.trainer}
            if mode == "operation_conflict"
            else body(new.trainer)
        )
    )
    entered, release = Event(), Event()
    holders = []
    waiters = []
    original = Audit.append_assignment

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

    monkeypatch.setattr(Audit, "append_assignment", pause)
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
    assert detail(s, issued["member_id"], ident).json()["pass_record"]["assignment"]["version"] == 2
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_pass_assignment_versions")) == 2
        assert db.scalar(text("SELECT count(*) FROM pt_pass_assignment_operations")) == 1
        assert db.scalar(text("SELECT count(*) FROM audit_pass_assignment_events")) == 1


@pytest.mark.parametrize("absolute", [False, True])
def test_assignment_original_deadline_crossing_rolls_back_without_touch_rescue(
    trainer: TrainerScene, monkeypatch: Any, absolute: bool
) -> None:
    t = trainer
    s = t.base
    ident, issued, _ = created(t)
    new = target(t)
    path = BASE + issued["member_id"] + "/passes/" + ident + "/trainer"
    payload = body(new.trainer)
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
    original = Audit.append_assignment

    def delay(self: Any, e: Any) -> None:
        original(self, e)
        q = text("""SELECT last_activity+interval '30 minutes'>clock_timestamp(),
          expires_at>clock_timestamp()
          FROM iam_sessions WHERE account_id=:a""")
        observed.append(tuple(self.s.execute(q, {"a": actor}).one()))
        self.s.execute(text("SELECT pg_sleep(1.1)"))
        self.s.execute(text("SELECT pg_sleep(1.1)"))
        observed.append(tuple(self.s.execute(q, {"a": actor}).one()))

    monkeypatch.setattr(Audit, "append_assignment", delay)
    r = s.client.post(
        path,
        headers={"X-Y3-Expected-Actor": actor, "Origin": ORIGIN, "X-CSRF-Token": nonce},
        json=payload,
    )
    assert r.status_code == 401 and observed[0] == (True, True)
    assert observed[1][int(absolute)] is False
    assert projected(s.db) == before
