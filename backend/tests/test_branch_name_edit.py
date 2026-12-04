# ruff: noqa: F811
"""R2 Branch name command, scope, transaction, and real predecessor compatibility."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import call, login_password, password_app  # noqa: F401
from tests.test_admin_actor_clock import expire_soon
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_trainer import TrainerScene, source, trainer  # noqa: F401
from tests.test_membership import grant_operator, headers
from tests.test_password_transition import migrate
from tests.test_pt_pass_expiration import created
from tests.test_workforce import Scene, activity, scene  # noqa: F401
from tests.test_workforce_integrity import branch_actor
from y3management.application import create_app
from y3management.audit.infrastructure import Audit
from y3management.audit.public import BranchNameChanged
from y3management.config import Settings
from y3management.database import Database
from y3management.http import BranchNameEdit, NewBranch

PARENT = "96448eccdb73a004aa943849bd1cdfe684d18750"
OLD_HEAD = "0029_individual_support"


def path(ident: str) -> str:
    return "/api/v1/admin/branches/" + ident + "/name"


def create_branch(master: TestClient, code: str) -> str:
    response = call(master, "/admin/branches", csrf(master), {"code": code, "name": code})
    assert response.status_code == 201
    return str(response.json()["id"])


def edits(db: Database) -> list[dict[str, object]]:
    with db.session() as connection:
        return [
            dict(row)
            for row in connection.execute(
                text("SELECT * FROM audit_branch_name_events ORDER BY after_version")
            ).mappings()
        ]


def test_branch_name_input_matches_creation_and_keeps_exact_version() -> None:
    name = " " + "가" * 127
    assert NewBranch(code="A", name=name).name == name
    assert BranchNameEdit(name=name, expected_version="9223372036854775807").name == name
    for bad_name in ("", "가" * 129):
        with pytest.raises(ValidationError):
            NewBranch(code="A", name=bad_name)
        with pytest.raises(ValidationError):
            BranchNameEdit(name=bad_name, expected_version="1")
    for invalid in ("0", "-1", "01", "1e1", 1, True):
        with pytest.raises(ValidationError):
            BranchNameEdit.model_validate({"name": name, "expected_version": invalid})


@pytest.mark.postgres
def test_branch_name_current_admin_scope_preserves_existing_business(
    trainer: TrainerScene, password_app: tuple[Settings, Database, str]
) -> None:
    t = trainer
    s = t.base
    master = s.client
    _, issued, _ = created(t)
    b = create_branch(master, "NAME-B")
    assert t.complete(source(t.issue())).status_code == 204
    assert t.signin().status_code == 204
    operator_login = "branch.name.operator"
    issued_operator = call(
        master,
        "/admin/operator-accounts",
        csrf(master),
        {"login_id": operator_login, "branch_id": s.branch},
    )
    with (
        closing(branch_actor(s, password_app[2])) as admin,
        closing(TestClient(master.app, base_url=ORIGIN)) as operator,
    ):
        complete = call(
            operator,
            "/auth/operator-credentials/complete",
            csrf(operator),
            {"setup_token": source(issued_operator), "new_password": password_app[2]},
        )
        assert complete.status_code == 204
        assert "__Host-y3-auth" not in operator.cookies
        login_password(operator, password_app[2], operator_login)
        grant_operator(s, "workforce.branch", b)
        login_password(admin, password_app[2], "workforce.branch")
        with s.db.engine.begin() as connection:
            connection.execute(
                text("UPDATE organization_branches SET active=false,row_version=2 WHERE id=:id"),
                {"id": s.branch},
            )
        admin_headers, master_headers = headers(admin), headers(master)
        current = admin.get(path(s.branch), headers=admin_headers).json()
        assert current["version"] == "2"
        assert set(current) == {"id", "code", "name", "version"}
        old_shape = master.get("/api/v1/branches/" + s.branch).json()
        assert old_shape == {key: current[key] for key in ("id", "code", "name")}
        command = {"name": "  수정한 지점 ", "expected_version": "2"}
        for unauthorized in (operator, t.recipient):
            other_headers = headers(unauthorized)
            assert unauthorized.get("/branches").status_code == 403
            assert unauthorized.get(path(s.branch), headers=other_headers).status_code == 403
            assert (
                unauthorized.post(path(s.branch), headers=other_headers, json=command).status_code
                == 403
            )
        assert admin.get(path(b), headers=admin_headers).status_code == 404
        assert admin.post(path(b), headers=admin_headers, json=command).status_code == 404
        assert master.get(path(str(issued["member_id"])), headers=master_headers).status_code == 404
        forged = {**master_headers, "X-Y3-Expected-Actor": admin_headers["X-Y3-Expected-Actor"]}
        assert master.post(path(s.branch), headers=forged, json=command).status_code == 409
        invalid_csrf = {**admin_headers, "X-CSRF-Token": "wrong"}
        assert admin.post(path(s.branch), headers=invalid_csrf, json=command).status_code == 403
        for forbidden in ("code", "active", "phone"):
            extra = {**command, forbidden: "새 입력"}
            rejected = admin.post(path(s.branch), headers=admin_headers, json=extra)
            assert rejected.status_code == 422
            assert rejected.json() == {"detail": "invalid_request"}
        assert (
            admin.post(
                path(s.branch), headers=admin_headers, json={**command, "name": "\u0000"}
            ).status_code
            == 422
        )
        assert not edits(s.db)

        before = projected(s.db)
        result = admin.post(path(s.branch), headers=admin_headers, json=command)
        assert result.status_code == 200
        assert result.json() == {
            **current,
            "name": command["name"],
            "version": "3",
            "changed": True,
        }
        after = projected(s.db)
        exempt = {"iam_sessions", "organization_branches", "audit_branch_name_events"}
        assert {key: val for key, val in after.items() if key not in exempt} == {
            key: val for key, val in before.items() if key not in exempt
        }
        with s.db.session() as connection:
            assert connection.execute(
                text("SELECT active,code,row_version FROM organization_branches WHERE id=:id"),
                {"id": s.branch},
            ).one() == (False, current["code"], 3)
        audit = edits(s.db)
        assert len(audit) == 1
        event = audit[0]
        assert event["actor_role"] == "BRANCH_ADMIN"
        assert str(event["actor_id"]) == admin_headers["X-Y3-Expected-Actor"]
        assert str(event["actor_branch"]) == str(event["branch_id"]) == s.branch
        assert (event["before_name"], event["after_name"]) == (current["name"], command["name"])
        assert (event["before_version"], event["after_version"]) == (2, 3)
        assert event["recorded_at"] is not None
        before_activity = activity(s.db)
        assert admin.post(path(s.branch), headers=admin_headers, json=command).status_code == 409
        noop = admin.post(
            path(s.branch), headers=admin_headers, json={**command, "expected_version": "3"}
        )
        assert noop.json() == {**result.json(), "changed": False}
        assert edits(s.db) == audit and activity(s.db) == before_activity
        assert master.get("/api/v1/branches/" + s.branch).json() == {
            **old_shape,
            "name": command["name"],
        }
        assert (
            master.post(
                path(b),
                headers=master_headers,
                json={"expected_version": "1", "name": command["name"]},
            ).status_code
            == 200
        )
        master_event = next(row for row in edits(s.db) if row["actor_role"] == "MASTER")
        assert master_event["actor_branch"] is None and str(master_event["branch_id"]) == b


@pytest.mark.postgres
def test_branch_name_two_actors_same_cas_has_one_audit(
    scene: Scene, password_app: tuple[Settings, Database, str]
) -> None:
    s = scene
    with closing(branch_actor(s, password_app[2])) as admin:
        first, second = headers(s.client), headers(admin)
        simultaneous = Barrier(2)

        def submit(client: TestClient, identity: dict[str, str], name: str) -> int:
            simultaneous.wait(timeout=5)
            result = client.post(
                path(s.branch), headers=identity, json={"expected_version": "1", "name": name}
            )
            return int(result.status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(submit, s.client, first, "가상 첫 이름")
            b = pool.submit(submit, admin, second, "가상 둘째 이름")
            assert sorted((a.result(timeout=12), b.result(timeout=12))) == [200, 409]
        audit = edits(s.db)
        assert len(audit) == 1
        assert s.client.get(path(s.branch), headers=first).json()["name"] == audit[0]["after_name"]


@pytest.mark.postgres
def test_branch_name_original_clock_rolls_back_required_audit(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = scene
    identity = headers(s.client)
    expire_soon(s.db, identity["X-Y3-Expected-Actor"], "absolute")
    before = projected(s.db)
    original = Audit.append_branch_name
    reached = []

    def delayed(adapter: Audit, event: BranchNameChanged) -> None:
        original(adapter, event)
        reached.append(True)
        adapter.s.execute(text("SELECT pg_sleep(1.6)"))
        adapter.s.execute(text("SELECT pg_sleep(1.6)"))

    monkeypatch.setattr(Audit, "append_branch_name", delayed)
    response = s.client.post(
        path(s.branch), headers=identity, json={"expected_version": "1", "name": "가상 실패"}
    )
    assert reached == [True] and response.status_code == 401
    assert projected(s.db) == before and not edits(s.db)


@pytest.mark.postgres
def test_branch_name_exact_bigint_and_history_blocks_lossy_inverse(scene: Scene) -> None:
    s = scene
    actor = headers(s.client)
    with s.db.engine.begin() as connection:
        connection.execute(
            text("UPDATE organization_branches SET row_version=9223372036854775806 WHERE id=:id"),
            {"id": s.branch},
        )
    assert s.client.get(path(s.branch), headers=actor).json()["version"] == "9223372036854775806"

    def post(version: str, name: str) -> int:
        result = s.client.post(
            path(s.branch), headers=actor, json={"expected_version": version, "name": name}
        )
        return int(result.status_code)

    assert post("9223372036854775808", "가상 범위 초과") == 422
    assert post("9223372036854775806", "가상 최대") == 200
    assert post("9223372036854775807", "가상 다른 이름") == 409
    assert post("9223372036854775807", "가상 최대") == 200
    before, shape = projected(s.db), full_shape(s.db)
    assert_revision_loss_guard(s.db, "0030_branch_name_edit.py", "BRANCH_NAME_HISTORY_PRESENT")
    assert projected(s.db) == before and full_shape(s.db) == shape
    assert edits(s.db)[0]["after_version"] == 9223372036854775807


@pytest.mark.postgres
def test_actual29_branch_data_and_lossless_30_inverse(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    migrate(settings, "downgrade", OLD_HEAD)
    with (
        pytest.raises(ValueError, match="APPLICATION_STARTUP_FAILED"),
        TestClient(create_app(settings)),
    ):
        pytest.fail("Current30 accepted29")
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
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as client:
 login_password(client,json.loads(Path('seed-input.json').read_text())['password'])
 result=call(client,'/admin/branches',csrf(client),{'code':'NAME29','name':'가상 이전 이름'})
 assert result.status_code==201
 assert client.get('/api/v1/branches').json()['items']==[result.json()]
""",
    )
    before, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert all(after[key] == val for key, val in before.items() if key != "alembic_version")
    for previous, current in zip(shape, full_shape(db), strict=True):
        assert isinstance(previous, list) and isinstance(current, list)
        assert set(previous) <= set(current)
    assert not edits(db)
    migrate(settings, "downgrade", OLD_HEAD)
    assert projected(db) == before and full_shape(db) == shape
    migrate(settings, "upgrade", "head")
