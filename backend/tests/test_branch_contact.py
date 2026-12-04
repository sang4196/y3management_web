# ruff: noqa: F811
"""Branch contact format, current authority, shared version, audit, and predecessor data."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import call, login_password, password_app  # noqa: F401
from tests.test_branch_name_edit import path as name_path
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_trainer import TrainerScene, source, trainer  # noqa: F401
from tests.test_membership import grant_operator, headers
from tests.test_password_transition import migrate
from tests.test_pt_pass_expiration import created
from tests.test_workforce import Scene, activity, scene  # noqa: F401
from tests.test_workforce_integrity import branch_actor
from y3management.application import create_app
from y3management.audit.infrastructure import Audit
from y3management.audit.public import BranchContactChanged
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database
from y3management.http import BranchContactEdit
from y3management.organization.application import normalize_branch_contact

PARENT = "bbc1a06a66c111d45a472451739b89c385b8b459"
OLD_HEAD = "0030_branch_name_edit"
AREA_CODES = (
    "02",
    "031",
    "032",
    "033",
    "041",
    "042",
    "043",
    "044",
    "051",
    "052",
    "053",
    "054",
    "055",
    "061",
    "062",
    "063",
    "064",
)


def path(branch: str, field: str = "contact") -> str:
    return "/api/v1/admin/branches/" + branch + "/" + field


def body(version: str, contact: str | None) -> dict[str, str | None]:
    return {"expected_version": version, "representative_contact": contact}


def events(db: Database) -> list[dict[str, object]]:
    with db.session() as s:
        return [
            dict(row)
            for row in s.execute(
                text("SELECT * FROM audit_branch_contact_events ORDER BY after_version")
            ).mappings()
        ]


def test_branch_contact_canonical_domestic_numbers_and_explicit_null() -> None:
    valid = (
        *(area + "-000-0000" for area in AREA_CODES),
        *(area + "-0000-0000" for area in AREA_CODES),
        "010-0000-0000",
        "1400-00",
        "1500-0000",
        "1600-0000",
        "1800-0000",
    )
    for canonical in valid:
        assert normalize_branch_contact(canonical) == canonical
        assert normalize_branch_contact(canonical.replace("-", "")) == canonical
    assert normalize_branch_contact(None) is None
    assert BranchContactEdit.model_validate(body("1", None)).representative_contact is None
    with pytest.raises(ValidationError):
        BranchContactEdit.model_validate({"expected_version": "1"})
    with pytest.raises(ValidationError):
        BranchContactEdit.model_validate(
            {"expected_version": "1", "representative_contact": 140000}
        )


@pytest.mark.parametrize(
    "wrong",
    [
        "",
        " 02-000-0000",
        "02 000 0000",
        "02-000-0000 ",
        "02--000-0000",
        "02000-0000",
        "02-00-00000",
        "02-0000-000",
        "034-0000-0000",
        "065-0000-0000",
        "070-0000-0000",
        "011-000-0000",
        "+82-2-000-0000",
        "０１０-0000-0000",
        "010-000-0000",
        "14-0000",
        "1400-0000",
        "1700-0000",
        "1588",
        "01234567890123",
    ],
)
def test_branch_contact_invalid_number_formats(wrong: str) -> None:
    with pytest.raises(Rejected) as error:
        normalize_branch_contact(wrong)
    assert (error.value.status, error.value.detail) == (422, "invalid_request")


@pytest.mark.postgres
def test_branch_contact_current_scope_cas_nullable_and_legacy_shape(
    trainer: TrainerScene, password_app: tuple[Settings, Database, str]
) -> None:
    t = trainer
    s = t.base
    master = s.client
    created(t)
    new_branch = call(
        master, "/admin/branches", csrf(master), {"code": "CONTACT-B", "name": "가상 지점"}
    )
    assert new_branch.status_code == 201
    assert set(new_branch.json()) == {"id", "code", "name"}
    foreign = str(new_branch.json()["id"])
    operator_login = "branch.contact.operator"
    issued = call(
        master,
        "/admin/operator-accounts",
        csrf(master),
        {"login_id": operator_login, "branch_id": s.branch},
    )
    assert t.complete(source(t.issue())).status_code == 204
    assert t.signin().status_code == 204
    with (
        closing(branch_actor(s, password_app[2])) as admin,
        closing(TestClient(master.app, base_url=ORIGIN)) as operator,
    ):
        setup = call(
            operator,
            "/auth/operator-credentials/complete",
            csrf(operator),
            {"setup_token": source(issued), "new_password": password_app[2]},
        )
        assert setup.status_code == 204 and "__Host-y3-auth" not in operator.cookies
        login_password(operator, password_app[2], operator_login)
        grant_operator(s, "workforce.branch", foreign)
        with s.db.engine.begin() as db:
            db.execute(
                text("UPDATE organization_branches SET active=false,row_version=2 WHERE id=:id"),
                {"id": s.branch},
            )
        login_password(admin, password_app[2], "workforce.branch")
        ba, ma = headers(admin), headers(master)
        initial_profile = admin.get(path(s.branch, "profile"), headers=ba)
        assert initial_profile.status_code == 200
        initial = initial_profile.json()
        assert set(initial) == {"id", "code", "name", "version", "representative_contact", "active"}
        assert initial["active"] is False
        assert initial["representative_contact"] is None and initial["version"] == "2"
        master_inactive = master.get(path(s.branch, "profile"), headers=ma)
        assert master_inactive.status_code == 200 and master_inactive.json() == initial
        master_active = master.get(path(foreign, "profile"), headers=ma)
        assert master_active.status_code == 200 and master_active.json()["active"] is True
        contact_fields = {key: value for key, value in initial.items() if key != "active"}
        for denied in (operator, t.recipient):
            denied_headers = headers(denied)
            assert denied.get(path(s.branch, "profile"), headers=denied_headers).status_code == 403
            assert (
                denied.post(
                    path(s.branch), headers=denied_headers, json=body("2", None)
                ).status_code
                == 403
            )
        assert admin.get(path(foreign, "profile"), headers=ba).status_code == 404
        assert admin.post(path(foreign), headers=ba, json=body("1", "020000000")).status_code == 404
        assert (
            master.get(
                path("00000000-0000-0000-0000-000000000000", "profile"), headers=ma
            ).status_code
            == 404
        )
        assert (
            admin.post(
                path(s.branch),
                headers={**ba, "X-Y3-Expected-Actor": ma["X-Y3-Expected-Actor"]},
                json=body("2", None),
            ).status_code
            == 409
        )
        assert (
            admin.post(
                path(s.branch), headers={**ba, "X-CSRF-Token": "invalid"}, json=body("2", None)
            ).status_code
            == 403
        )
        for invalid in (
            {"expected_version": "2"},
            body("2", "070-0000-0000"),
            {**body("2", None), "name": "가상"},
        ):
            rejected = admin.post(path(s.branch), headers=ba, json=invalid)
            assert rejected.status_code == 422 and rejected.json() == {"detail": "invalid_request"}
        assert not events(s.db)

        before = projected(s.db)
        edited = admin.post(path(s.branch), headers=ba, json=body("2", "020000000"))
        assert edited.status_code == 200
        assert edited.json() == {
            **contact_fields,
            "version": "3",
            "representative_contact": "02-000-0000",
            "changed": True,
        }
        after = projected(s.db)
        exempt = {
            "iam_sessions",
            "organization_branches",
            "organization_branch_contacts",
            "audit_branch_contact_events",
        }
        assert {k: v for k, v in after.items() if k not in exempt} == {
            k: v for k, v in before.items() if k not in exempt
        }
        original_activity = activity(s.db)
        audit = events(s.db)
        assert len(audit) == 1
        event = audit[0]
        assert (event["actor_role"], str(event["actor_branch"]), str(event["actor_id"])) == (
            "BRANCH_ADMIN",
            s.branch,
            ba["X-Y3-Expected-Actor"],
        )
        assert (event["before_contact"], event["after_contact"]) == (None, "02-000-0000")
        assert (event["before_version"], event["after_version"]) == (2, 3)
        assert event["recorded_at"] is not None and str(event["branch_id"]) == s.branch
        assert admin.post(path(s.branch), headers=ba, json=body("2", None)).status_code == 409
        same = admin.post(path(s.branch), headers=ba, json=body("3", "02-000-0000"))
        assert same.json() == {**edited.json(), "changed": False}
        assert events(s.db) == audit and activity(s.db) == original_activity
        assert (
            master.post(path(foreign), headers=ma, json=body("1", "020000000")).json()[
                "representative_contact"
            ]
            == "02-000-0000"
        )

        renamed = master.post(
            name_path(s.branch),
            headers=ma,
            json={"expected_version": "3", "name": "가상 지점 수정"},
        )
        assert renamed.status_code == 200 and renamed.json()["version"] == "4"
        assert set(renamed.json()) == {"id", "code", "name", "version", "changed"}
        assert admin.post(path(s.branch), headers=ba, json=body("3", None)).status_code == 409
        cleared = admin.post(path(s.branch), headers=ba, json=body("4", None))
        assert cleared.status_code == 200
        assert cleared.json() == {
            **contact_fields,
            "name": "가상 지점 수정",
            "version": "5",
            "representative_contact": None,
            "changed": True,
        }
        assert admin.post(path(s.branch), headers=ba, json=body("5", None)).json() == {
            **cleared.json(),
            "changed": False,
        }
        latest = admin.get(path(s.branch, "profile"), headers=ba).json()
        expected_profile = {key: value for key, value in cleared.json().items() if key != "changed"}
        assert latest == {**expected_profile, "active": False}
        expected_public = {key: latest[key] for key in ("id", "code", "name")}
        assert master.get("/api/v1/branches/" + s.branch).json() == expected_public
        assert all(
            set(row) == set(expected_public)
            for row in master.get("/api/v1/branches").json()["items"]
        )
        with s.db.session() as db:
            assert db.execute(
                text("SELECT active,code,row_version FROM organization_branches WHERE id=:id"),
                {"id": s.branch},
            ).one() == (False, initial["code"], 5)
            assert db.scalar(text("SELECT count(*) FROM organization_branch_contacts")) == 1
        assert (events(s.db)[-1]["before_contact"], events(s.db)[-1]["after_contact"]) == (
            "02-000-0000",
            None,
        )


@pytest.mark.postgres
def test_branch_contact_and_name_concurrent_writers_share_cas(
    scene: Scene, password_app: tuple[Settings, Database, str]
) -> None:
    s = scene
    with closing(branch_actor(s, password_app[2])) as admin:
        first, second = headers(s.client), headers(admin)
        barrier = Barrier(2)

        def submit(
            client: TestClient, endpoint: str, h: dict[str, str], command: dict[str, str | None]
        ) -> int:
            barrier.wait(timeout=5)
            return int(client.post(endpoint, headers=h, json=command).status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(submit, s.client, path(s.branch), first, body("1", "140000"))
            b = pool.submit(
                submit,
                admin,
                name_path(s.branch),
                second,
                {"expected_version": "1", "name": "가상 새 이름"},
            )
            contact_result, name_result = a.result(timeout=12), b.result(timeout=12)
        assert sorted((contact_result, name_result)) == [200, 409]
        profile = s.client.get(path(s.branch, "profile"), headers=first).json()
        assert profile["version"] == "2"
        assert profile["representative_contact"] == ("1400-00" if contact_result == 200 else None)
        with s.db.session() as db:
            assert db.scalar(text("SELECT count(*) FROM audit_branch_contact_events")) == int(
                contact_result == 200
            )
            assert db.scalar(text("SELECT count(*) FROM audit_branch_name_events")) == int(
                name_result == 200
            )


@pytest.mark.postgres
def test_branch_contact_required_audit_failure_rolls_back(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = scene
    identity = headers(s.client)
    before = projected(s.db)
    append = Audit.append_branch_contact
    reached = []

    def rejected(adapter: Audit, event: BranchContactChanged) -> None:
        append(adapter, event)
        reached.append(True)
        raise Rejected(503, "audit_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Audit, "append_branch_contact", rejected)
        failed = s.client.post(path(s.branch), headers=identity, json=body("1", "15000000"))
    assert reached == [True] and failed.status_code == 503
    assert projected(s.db) == before
    assert (
        s.client.post(path(s.branch), headers=identity, json=body("1", "15000000")).status_code
        == 200
    )
    assert len(events(s.db)) == 1


@pytest.mark.postgres
@pytest.mark.parametrize("keep", ["current", "history_after_clear"])
def test_branch_contact_data_blocks_lossy_inverse(scene: Scene, keep: str) -> None:
    s = scene
    identity = headers(s.client)
    insert = text(
        "INSERT INTO organization_branch_contacts "
        "(organization_id,branch_id,representative_contact) "
        "SELECT organization_id,id,:contact FROM organization_branches WHERE id=:id"
    )
    if keep == "current":
        with pytest.raises(IntegrityError), s.db.engine.begin() as db:
            db.execute(insert, {"id": s.branch, "contact": "070-0000-0000"})
        with s.db.engine.begin() as db:
            db.execute(insert, {"id": s.branch, "contact": "1400-00"})
        assert not events(s.db)
    else:
        assert (
            s.client.post(path(s.branch), headers=identity, json=body("1", "140000")).status_code
            == 200
        )
        assert (
            s.client.post(path(s.branch), headers=identity, json=body("2", None)).status_code == 200
        )
        with s.db.session() as db:
            assert db.scalar(text("SELECT count(*) FROM organization_branch_contacts")) == 0
        assert len(events(s.db)) == 2
    before, shape = projected(s.db), full_shape(s.db)
    assert_revision_loss_guard(s.db, "0031_branch_contact.py", "BRANCH_CONTACT_HISTORY_PRESENT")
    assert projected(s.db) == before and full_shape(s.db) == shape


@pytest.mark.postgres
def test_actual30_branch_and_name_history_preserved_without_contact_backfill(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    migrate(settings, "downgrade", OLD_HEAD)
    with (
        pytest.raises(ValueError, match="APPLICATION_STARTUP_FAILED"),
        TestClient(create_app(settings)),
    ):
        pytest.fail("Current31 accepted30")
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
 original=call(c,'/admin/branches',csrf(c),{'code':'CONTACT30','name':'가상 원본'})
 assert original.status_code==201
 branch=original.json()['id']
 result=c.post('/api/v1/admin/branches/'+branch+'/name',headers=headers(c),
               json={'expected_version':'1','name':'가상 이름 이력'})
 assert result.status_code==200
 assert result.json()['version']=='2'
""",
    )
    before, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert all(after[k] == v for k, v in before.items() if k != "alembic_version")
    for previous, current in zip(shape, full_shape(db), strict=True):
        assert isinstance(previous, list) and isinstance(current, list)
        assert set(previous) <= set(current)
    with db.session() as connection:
        assert connection.scalar(text("SELECT count(*) FROM organization_branch_contacts")) == 0
        assert connection.scalar(text("SELECT count(*) FROM audit_branch_name_events")) == 1
    assert not events(db)
    migrate(settings, "downgrade", OLD_HEAD)
    assert projected(db) == before and full_shape(db) == shape
    migrate(settings, "upgrade", "head")
