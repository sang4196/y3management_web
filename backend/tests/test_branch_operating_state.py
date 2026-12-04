# ruff: noqa: F811
"""Branch operating commands, admission, audit, and real schema compatibility."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event
from typing import cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event as sa_event
from sqlalchemy import text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import (
    PrivateResponse,
    activate,
    call,
    login_password,
    password_app,  # noqa: F401
)
from tests.test_admin_actor_clock import expire_soon
from tests.test_branch_name_edit import create_branch
from tests.test_branch_name_edit import path as name_path
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_trainer import TrainerScene, source, trainer  # noqa: F401
from tests.test_membership import headers
from tests.test_password_transition import migrate
from tests.test_pt_pass_expiration import created
from tests.test_workforce import Scene, activity, scene  # noqa: F401
from tests.test_workforce_integrity import observe_waiter, wait_for_owned_block
from y3management.application import create_app
from y3management.audit.infrastructure import Audit
from y3management.audit.public import BranchStateChanged
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database
from y3management.http import BranchStateEdit

PARENT = "5a9873ba16e25ba58bb0572cd1b6cc510748d523"
OLD_HEAD = "0031_branch_contact"


def path(branch: str, field: str = "state") -> str:
    return f"/api/v1/admin/branches/{branch}/{field}"


def state(version: str, active: bool) -> dict[str, str | bool]:
    return {"expected_version": version, "active": active}


def events(db: Database) -> list[dict[str, object]]:
    with db.session() as connection:
        return [
            dict(row)
            for row in connection.execute(
                text("SELECT * FROM audit_branch_state_events ORDER BY after_version")
            ).mappings()
        ]


def test_branch_state_exact_boolean_and_expected_version() -> None:
    assert BranchStateEdit(expected_version="1", active=False).active is False
    for invalid in (0, 1, "false", None):
        with pytest.raises(ValidationError):
            BranchStateEdit.model_validate({"expected_version": "1", "active": invalid})
    for invalid_version in ("0", "01", 1, None):
        with pytest.raises(ValidationError):
            BranchStateEdit.model_validate({"expected_version": invalid_version, "active": True})
    with pytest.raises(ValidationError):
        BranchStateEdit.model_validate({"expected_version": "1", "active": True, "name": "가상"})


@pytest.mark.postgres
def test_branch_state_and_admin_admission_preserve_existing_business(
    trainer: TrainerScene, password_app: tuple[Settings, Database, str]
) -> None:
    t, password = trainer, password_app[2]
    s = t.base
    master = s.client
    created(t)
    b = create_branch(master, "STATE-B")

    def issue(login: str, branch: str) -> PrivateResponse:
        return cast(
            PrivateResponse,
            call(master, "/admin/accounts", csrf(master), {"login_id": login, "branch_id": branch}),
        )

    a_admin = issue("state.a", s.branch)
    b_admin = issue("state.b", b)
    pending = issue("state.pending", s.branch)
    operator_login = "state.operator"
    operator_issued = call(
        master,
        "/admin/operator-accounts",
        csrf(master),
        {"login_id": operator_login, "branch_id": s.branch},
    )
    assert (
        a_admin.status_code
        == b_admin.status_code
        == pending.status_code
        == operator_issued.status_code
        == 201
    )
    assert t.complete(source(t.issue())).status_code == 204
    assert t.signin().status_code == 204
    with (
        closing(TestClient(master.app, base_url=ORIGIN)) as a,
        closing(TestClient(master.app, base_url=ORIGIN)) as other,
        closing(TestClient(master.app, base_url=ORIGIN)) as pending_client,
        closing(TestClient(master.app, base_url=ORIGIN)) as operator,
    ):
        activate(a, source(a_admin), password)
        login_password(a, password, "state.a")
        activate(other, source(b_admin), password)
        login_password(other, password, "state.b")
        operator_setup = call(
            operator,
            "/auth/operator-credentials/complete",
            csrf(operator),
            {"setup_token": source(operator_issued), "new_password": password},
        )
        assert operator_setup.status_code == 204
        login_password(operator, password, operator_login)
        foreign_org, foreign_branch = uuid4(), uuid4()
        with s.db.engine.begin() as connection:
            connection.execute(
                text("INSERT INTO organization_organizations(id,name) VALUES(:org,'가상 외부')"),
                {"org": foreign_org},
            )
            connection.execute(
                text(
                    "INSERT INTO organization_branches(id,organization_id,code,name) "
                    "VALUES(:id,:org,'STATE-OUT','가상 외부 지점')"
                ),
                {"id": foreign_branch, "org": foreign_org},
            )

        master_headers = headers(master)
        closing_state = state("1", False)
        for unauthorized in (a, operator, t.recipient):
            assert (
                unauthorized.post(
                    path(s.branch), headers=headers(unauthorized), json=closing_state
                ).status_code
                == 403
            )
        assert (
            master.post(
                path(str(foreign_branch)), headers=master_headers, json=closing_state
            ).status_code
            == 404
        )
        assert (
            master.post(
                path(s.branch),
                headers={**master_headers, "X-CSRF-Token": "wrong"},
                json=closing_state,
            ).status_code
            == 403
        )
        forged = {**master_headers, "X-Y3-Expected-Actor": headers(a)["X-Y3-Expected-Actor"]}
        assert master.post(path(s.branch), headers=forged, json=closing_state).status_code == 409
        invalid = master.post(
            path(s.branch), headers=master_headers, json={**closing_state, "active": "false"}
        )
        assert invalid.status_code == 422 and invalid.json() == {"detail": "invalid_request"}

        before = projected(s.db)
        closed = master.post(path(s.branch), headers=master_headers, json=closing_state)
        assert closed.status_code == 200
        assert closed.json() == {"active": False, "version": "2", "changed": True}
        after = projected(s.db)
        exempt = {"organization_branches", "audit_branch_state_events", "iam_sessions"}
        assert {k: v for k, v in before.items() if k not in exempt} == {
            k: v for k, v in after.items() if k not in exempt
        }
        assert a.get("/api/v1/auth/me").status_code == 200
        assert a.get(path(s.branch, "profile"), headers=headers(a)).json()["active"] is False
        assert a.get(path(b, "profile"), headers=headers(a)).status_code == 404
        assert other.get(path(b, "profile"), headers=headers(other)).json()["active"] is True
        activate(pending_client, source(pending), password)
        login_password(pending_client, password, "state.pending")
        assert (
            pending_client.get(path(s.branch, "profile"), headers=headers(pending_client)).json()[
                "active"
            ]
            is False
        )

        current_a = master.get("/api/v1/admin/accounts/" + a_admin.json()["account_id"]).json()
        access_a = "/api/v1/admin/accounts/" + current_a["account_id"] + "/access"
        same = master.patch(
            access_a,
            headers=master_headers,
            json={"expected_version": current_a["version"], "branch_id": s.branch},
        )
        assert same.status_code == 200 and same.json() == current_a
        assert a.get("/api/v1/auth/me").status_code == 200

        current_b = master.get("/api/v1/admin/accounts/" + b_admin.json()["account_id"]).json()
        access_b = "/api/v1/admin/accounts/" + current_b["account_id"] + "/access"
        move_body = {"expected_version": current_b["version"], "branch_id": s.branch}
        blocked_move = master.patch(access_b, headers=master_headers, json=move_body)
        assert blocked_move.status_code == 409 and blocked_move.json() == {
            "detail": "branch_inactive"
        }
        assert other.get("/api/v1/auth/me").status_code == 200
        blocked_issue = issue("state.blocked", s.branch)
        assert blocked_issue.status_code == 409 and blocked_issue.json() == {
            "detail": "branch_inactive"
        }

        current_activity = activity(s.db)
        same_state = master.post(path(s.branch), headers=master_headers, json=state("2", False))
        assert same_state.json() == {"active": False, "version": "2", "changed": False}
        assert activity(s.db) == current_activity and len(events(s.db)) == 1
        assert (
            master.post(path(s.branch), headers=master_headers, json=state("1", True)).status_code
            == 409
        )

        resumed = master.post(path(s.branch), headers=master_headers, json=state("2", True))
        assert resumed.json() == {"active": True, "version": "3", "changed": True}
        moved = master.patch(access_b, headers=master_headers, json=move_body)
        assert moved.status_code == 200 and moved.json()["admin_scope"]["branch_id"] == s.branch
        assert other.get("/api/v1/auth/me").status_code == 401
        assert issue("state.blocked", s.branch).status_code == 201
        assert a.get(path(s.branch, "profile"), headers=headers(a)).json()["active"] is True

        audit = events(s.db)
        assert [(e["before_active"], e["after_active"]) for e in audit] == [
            (True, False),
            (False, True),
        ]
        assert [(e["before_version"], e["after_version"]) for e in audit] == [(1, 2), (2, 3)]
        for event in audit:
            assert str(event["branch_id"]) == s.branch and event["recorded_at"] is not None
            assert str(event["actor_id"]) == master_headers["X-Y3-Expected-Actor"]
            assert event["actor_role"] == "MASTER" and event["actor_branch"] is None
        assert_revision_loss_guard(
            s.db, "0032_branch_operating_state.py", "BRANCH_STATE_HISTORY_PRESENT"
        )


@pytest.mark.postgres
def test_branch_operating_state_and_name_share_cas(scene: Scene) -> None:
    control = scene
    identity = headers(control.client)
    barrier = Barrier(2)

    def run(endpoint: str, body: dict[str, str | bool]) -> int:
        barrier.wait(timeout=5)
        return cast(int, control.client.post(endpoint, headers=identity, json=body).status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        operating = pool.submit(run, path(control.branch), state("1", False))
        name = pool.submit(
            run, name_path(control.branch), {"expected_version": "1", "name": "가상 새 이름"}
        )
        result = operating.result(timeout=12)
        assert sorted((result, name.result(timeout=12))) == [200, 409]
    profile = control.client.get(path(control.branch, "profile"), headers=identity).json()
    assert profile["version"] == "2" and profile["active"] is (result != 200)
    assert len(events(control.db)) == int(result == 200)


@pytest.mark.postgres
@pytest.mark.parametrize("command", ["issue", "move"])
def test_branch_close_serializes_admin_admission(
    scene: Scene,
    password_app: tuple[Settings, Database, str],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    client, db = scene.client, scene.db
    identity = headers(client)
    original_branch = create_branch(client, "RACE-ALT")
    invite = call(
        client,
        "/admin/accounts",
        identity["X-CSRF-Token"],
        {"login_id": "state.racing", "branch_id": original_branch},
    )
    with closing(TestClient(client.app, base_url=ORIGIN)) as recipient:
        activate(recipient, source(invite), password_app[2])
        login_password(recipient, password_app[2], "state.racing")
        account_path = "/api/v1/admin/accounts/" + invite.json()["account_id"]
        before = client.get(account_path).json()
        written, release = Event(), Event()
        holders: list[int] = []
        waiters: list[int] = []
        append = Audit.append_branch_state

        def pause(adapter: Audit, value: BranchStateChanged) -> None:
            append(adapter, value)
            holders.append(adapter.s.execute(text("SELECT pg_backend_pid()")).scalar_one())
            written.set()
            assert release.wait(6)

        def admit() -> tuple[int, object]:
            if command == "issue":
                outcome = client.post(
                    "/api/v1/admin/accounts",
                    headers=identity,
                    json={"login_id": "state.racing.new", "branch_id": scene.branch},
                )
            else:
                outcome = client.patch(
                    account_path + "/access",
                    headers=identity,
                    json={"expected_version": before["version"], "branch_id": scene.branch},
                )
            return outcome.status_code, outcome.json()

        monkeypatch.setattr(Audit, "append_branch_state", pause)
        with ThreadPoolExecutor(max_workers=2) as pool:
            close_result = pool.submit(
                client.post, path(scene.branch), headers=identity, json=state("1", False)
            )
            capture = None
            try:
                assert written.wait(5)
                capture = observe_waiter(db, waiters)
                admission = pool.submit(admit)
                wait_for_owned_block(db, holders[0], waiters)
                assert not admission.done()
            finally:
                if capture is not None:
                    sa_event.remove(db.engine, "before_cursor_execute", capture)
                release.set()
            assert close_result.result(timeout=10).status_code == 200
            assert admission.result(timeout=10) == (409, {"detail": "branch_inactive"})
        assert client.get(account_path).json() == before
        assert recipient.get("/api/v1/auth/me").status_code == 200


@pytest.mark.postgres
@pytest.mark.parametrize("failure", ["audit", "actor_expiry"])
def test_branch_state_required_audit_and_actor_proof_roll_back(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    identity = headers(scene.client)
    if failure == "actor_expiry":
        expire_soon(scene.db, identity["X-Y3-Expected-Actor"], "absolute")
    before = projected(scene.db)
    append = Audit.append_branch_state
    reached = []

    def interrupted(adapter: Audit, event: BranchStateChanged) -> None:
        append(adapter, event)
        reached.append(True)
        if failure == "audit":
            raise Rejected(503, "audit_unavailable")
        adapter.s.execute(text("SELECT pg_sleep(1.6)"))
        adapter.s.execute(text("SELECT pg_sleep(1.6)"))

    monkeypatch.setattr(Audit, "append_branch_state", interrupted)
    failed = scene.client.post(path(scene.branch), headers=identity, json=state("1", False))
    assert reached == [True]
    assert failed.status_code == (503 if failure == "audit" else 401)
    assert projected(scene.db) == before and not events(scene.db)


@pytest.mark.postgres
def test_actual31_branch_state_and_contact_history_survive_lossless_inverse(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    migrate(settings, "downgrade", OLD_HEAD)
    with (
        pytest.raises(ValueError, match="APPLICATION_STARTUP_FAILED"),
        TestClient(create_app(settings)),
    ):
        pytest.fail("Current32 accepted31")
    old = archive_backend(tmp_path, PARENT)
    (old / "seed-input.json").write_text(json.dumps({"password": password}))
    (old / "seed-input.json").chmod(0o600)
    execute_original(
        old,
        settings,
        """import json,os
os.environ['Y3_IAM_MODE']='password'
from pathlib import Path
from fastapi.testclient import TestClient
from tests.password_helpers import call,login_password
from tests.test_iam import ORIGIN,csrf
from tests.test_membership import headers
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 login_password(c,json.loads(Path('seed-input.json').read_text())['password'])
 r=call(c,'/admin/branches',csrf(c),{'code':'STATE-31','name':'가상 이전 원본'})
 assert r.status_code==201
 branch=r.json()['id']
 edited=c.post('/api/v1/admin/branches/'+branch+'/contact',headers=headers(c),
               json={'expected_version':'1','representative_contact':'140000'})
 assert edited.status_code==200 and edited.json()['version']=='2'
""",
    )
    with db.engine.begin() as connection:
        connection.execute(
            text("UPDATE organization_branches SET active=false WHERE code='STATE-31'")
        )
    raw, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert {key: after[key] for key in raw if key != "alembic_version"} == {
        key: value for key, value in raw.items() if key != "alembic_version"
    }
    assert not events(db)
    migrate(settings, "downgrade", OLD_HEAD)
    assert full_shape(db) == shape
    assert projected(db) == raw

    migrate(settings, "upgrade", "head")
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        login_password(client, password)
        initial = next(
            branch
            for branch in client.get("/api/v1/branches").json()["items"]
            if branch["code"] == "STATE-31"
        )
        profile = client.get(path(initial["id"], "profile"), headers=headers(client)).json()
        assert profile["active"] is False and profile["representative_contact"] == "1400-00"
