# ruff: noqa: F811
"""Real monthly salary exceptions, shared locking, and exact audit evidence."""

import json
import random
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import PrivateResponse, password_app  # noqa: F401
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import headers
from tests.test_password_transition import migrate
from tests.test_performance_corrections import admin, initial
from tests.test_workforce import Scene, scene  # noqa: F401
from tests.test_workforce_base import command as schedule
from tests.test_workforce_base import register
from tests.test_workforce_base import send as schedule_send
from tests.test_workforce_home import body as home_body
from tests.test_workforce_home import destination, move
from tests.test_workforce_integrity import observe_waiter, wait_for_owned_block
from y3management.audit.infrastructure import Audit
from y3management.audit.public import MonthlyBaseChanged
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database
from y3management.iam.infrastructure import IAM

pytestmark = pytest.mark.postgres
BASE = "/api/v1/admin/monthly-base/trainers/"


def read(c: TestClient, t: str, m: str) -> dict[str, Any]:
    response = c.get(BASE + t + "/" + m, headers=headers(c))
    assert response.status_code == 200
    return dict(response.json())


def command(c: TestClient, t: str, m: str, kind: str, amount: str | None = None) -> dict[str, Any]:
    state = read(c, t, m)
    return {
        "operation_id": str(uuid4()),
        "expected_revision": state["revision"],
        "expected_basis": state["basis"],
        "kind": kind,
        "amount_won": amount,
        "reason": "가상 대상 월 조정",
    }


def write(c: TestClient, t: str, m: str, body: dict[str, Any]) -> PrivateResponse:
    return PrivateResponse(c.post(BASE + t + "/" + m, headers=headers(c), json=body))


def test_specific_month_zero_release_and_live_schedule(scene: Scene) -> None:
    s, c = scene, scene.client
    t = register(s)
    m = "2090-04"
    initial = read(c, t, m)
    assert (initial["manual_won"], initial["applied_won"], initial["applied_source"]) == (
        None,
        "100",
        "general",
    )
    q = command(c, t, m, "set", "0")
    before = projected(s.db)
    for invalid in [{**q, "amount_won": x} for x in ["-1", "1.1", "1e2", 1, None]] + [
        {**q, "reason": " "},
        {**q, "month": "2090-11"},
    ]:
        assert write(c, t, m, invalid).status_code == 422
    assert projected(s.db) == before
    first = write(c, t, m, q)
    assert first.status_code == 200 and read(c, t, m)["applied_source"] == "manual"
    change = schedule_send(s, t, schedule(s, t, start_month="2090-01", planned_amount_won="175"))
    assert change.status_code == 200
    ident = change.json()["committed_change"]["change_id"]
    assert read(c, t, m)["applied_won"] == "0" and read(c, t, "2090-05")["applied_won"] == "175"
    assert write(c, t, m, q).json() == first.json()
    release = command(c, t, m, "release")
    reset = write(c, t, m, release)
    assert reset.status_code == 200 and reset.json()["applied_after"] == "175"
    assert reset.json()["manual_before"] == "0" and reset.json()["manual_after"] is None
    edit = schedule(s, t, expected_change_revision=1, planned_amount_won="220")
    assert schedule_send(s, t, edit, "/" + ident + "/edit").status_code == 200
    assert read(c, t, m)["applied_won"] == "220" and read(c, t, m)["applied_source"] == "general"
    # Snapshot receipts do not follow subsequent general changes.
    assert write(c, t, m, release).json() == reset.json()
    hist = c.get(BASE + t + "/" + m + "/history", headers=headers(c)).json()
    assert [(e["applied_before"], e["applied_after"]) for e in hist] == [("0", "175"), ("100", "0")]
    assert_revision_loss_guard(s.db, "0038_monthly_base_salary.py", "MONTHLY_BASE_HISTORY_PRESENT")


def test_incompressible_amount_cas_and_history(scene: Scene) -> None:
    s, c = scene, scene.client
    t = register(s)
    m = "2022-02"
    generator = random.Random(38)
    large = "7" + "".join(generator.choices("0123456789", k=7599))
    cmd = command(c, t, m, "set", large)
    r = write(c, t, m, cmd)
    assert r.status_code == 200 and r.json()["applied_after"] == large
    assert read(c, t, m)["manual_won"] == large
    assert write(c, t, m, {**cmd, "operation_id": str(uuid4())}).status_code == 409
    edit = write(c, t, m, command(c, t, m, "edit", "680"))
    assert edit.status_code == 200 and edit.json()["manual_before"] == large
    released = write(c, t, m, command(c, t, m, "release"))
    assert released.status_code == 200 and released.json()["applied_after"] == "100"
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM audit_monthly_base_events")) == 3
    assert read(c, t, "2022-03")["manual_won"] is None


def test_verified_activity_before_anchor_and_scope_after_move(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    m = initial(t)["occurred_on"][:7]
    other = destination(t)
    with (
        closing(admin(t, s.branch, "monthly.old")) as old,
        closing(admin(t, other, "monthly.new")) as new,
    ):
        assert read(old, t.trainer, m)["applied_source"] == "missing"
        cmd = command(old, t.trainer, m, "set", "0")
        settled = write(old, t.trainer, m, cmd)
        assert settled.status_code == 200 and settled.json()["applied_before"] is None
        assert read(old, t.trainer, m)["applied_won"] == "0"
        url = BASE + t.trainer + "/" + m
        receipt = url + "/operations/" + cmd["operation_id"]
        assert new.get(url, headers=headers(new)).status_code == 404
        assert move(t, home_body(t, other)).status_code == 200
        for path in (url, receipt, url + "/history"):
            assert old.get(path, headers=headers(old)).status_code == 404
        assert write(old, t.trainer, m, cmd).status_code == 404
        assert new.get(receipt, headers=headers(new)).status_code == 404
        assert write(new, t.trainer, m, command(new, t.trainer, m, "edit", "65")).status_code == 200
        hist = new.get(url + "/history", headers=headers(new)).json()
        assert [e["home"] for e in hist] == [other, s.branch]


def test_atomic_audit_and_finalized_current_vs_receipt(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, c = scene, scene.client
    t = register(s)
    m = "2090-01"
    q = command(c, t, m, "set", "0")
    before = projected(s.db)
    append = Audit.append_monthly_base

    def fail(a: Audit, e: MonthlyBaseChanged) -> None:
        append(a, e)
        raise Rejected(503, "audit_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Audit, "append_monthly_base", fail)
        assert write(c, t, m, q).status_code == 503
    assert projected(s.db) == before
    result = write(c, t, m, q)
    assert result.status_code == 200
    edit = command(c, t, m, "edit", "15")
    identity = headers(c)
    waiters: list[int] = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        with s.db.engine.begin() as holder:
            pid = holder.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(pid, int)
            holder.execute(
                text("UPDATE settlement_months SET status='FINALIZED' WHERE trainer_id=:t"),
                {"t": t},
            )
            capture = observe_waiter(s.db, waiters)
            try:
                task = pool.submit(c.post, BASE + t + "/" + m, headers=identity, json=edit)
                wait_for_owned_block(s.db, pid, waiters)
            finally:
                event.remove(s.db.engine, "before_cursor_execute", capture)
        assert task.result(timeout=10).json() == {"detail": "settlement_finalized"}
    assert (
        schedule_send(
            s, t, schedule(s, t, start_month="2090-01", planned_amount_won="310")
        ).status_code
        == 200
    )
    state = read(c, t, m)
    assert state["status"] == "FINALIZED" and state["applied_source"] == "finalized"
    assert state["applied_won"] is None and state["general"] is None and state["manual_won"] == "0"
    assert not state["can_set"] and not state["can_release"]
    assert write(c, t, m, q).json() == result.json()
    assert c.get(BASE + t + "/" + m + "/history", headers=headers(c)).json() == [result.json()]


def test_close_pending_owner_scope_and_stale_general_basis(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    c = s.client
    tid = register(s)
    m = "2090-05"
    cmd = command(c, tid, m, "set", "350")
    old_basis = cmd["expected_basis"]
    with closing(admin(t, s.branch, "monthly.close")) as other:
        url = BASE + tid + "/" + m + "/operations/" + cmd["operation_id"]
        assert other.post(url + "/close", headers=headers(other), json={}).json() == {
            "status": "closed"
        }
        assert write(other, tid, m, cmd).status_code == 410
        assert (
            schedule_send(
                s, tid, schedule(s, tid, start_month="2090-01", planned_amount_won="0")
            ).status_code
            == 200
        )
        assert write(c, tid, m, cmd).json() == {"detail": "monthly_base_changed"}
        cmd["expected_basis"] = read(c, tid, m)["basis"]
        assert old_basis != cmd["expected_basis"]
        cmd["amount_won"] = "0"
        result = write(c, tid, m, cmd)
        assert result.status_code == 200 and result.json()["applied_before"] == "0"
        assert read(c, tid, m)["applied_source"] == "manual"
        assert c.post(url + "/close", headers=headers(c), json={}).json() == {
            "status": "recorded",
            "receipt": result.json(),
        }
        assert other.get(url, headers=headers(other)).status_code == 410
        assert other.post(url + "/close", headers=headers(other), json={}).json() == {
            "status": "closed"
        }
        assert write(c, tid, m, command(c, tid, m, "release")).json()["applied_after"] == "0"
        assert read(c, tid, m)["applied_source"] == "general"


def test_populated_0037_corrections_survive_round_trip(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    revision = "0037_performance_corrections"
    migrate(settings, "downgrade", revision)
    archive = archive_backend(tmp_path, "7e94e636ebb4db601154b7a7155ab7a072ab1c31")
    seed = archive / "seed-input.json"
    seed.write_text(json.dumps({"password": password}))
    seed.chmod(0o600)
    execute_original(
        archive,
        settings,
        """import json,os,secrets
os.environ['Y3_IAM_MODE']='password'
from pathlib import Path
from contextlib import closing
from fastapi.testclient import TestClient
from tests.password_helpers import call,login_password
from tests.test_iam import ORIGIN,csrf
from tests.test_iam_trainer import TrainerScene
from tests.test_performance_corrections import initial,action,change
from tests.test_workforce import Scene
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 password=json.loads(Path('seed-input.json').read_text())['password']
 login_password(c,password)
 b=call(c,'/admin/branches',csrf(c),{'code':'HIST37','name':'가상 기존 지점'})
 assert b.status_code==201
 s=Scene(c,c.app.state.database,b.json()['id'])
 r=s.send(s.body()); assert r.status_code==201
 with closing(TestClient(c.app,base_url=ORIGIN)) as rc:
  t=TrainerScene(s,r.json()['trainer']['id'],rc,secrets.token_urlsafe(24),'historical.trainer')
  source=initial(t)
  cmd=change('edit',source_id=source['id'],expected_version=0,reason='가상 정정',
             description='가상 원장',amount_won='29000')
  assert action(c,t.trainer,cmd).status_code==200
""",
    )
    before, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert {k for k in before if before[k] != after[k]} == {"alembic_version"}
    with db.session() as session:
        assert (
            session.scalar(
                text("SELECT amount_won::text FROM workforce_effective_additional_performances")
            )
            == "29000"
        )
        assert session.scalar(text("SELECT count(*) FROM settlement_monthly_base_versions")) == 0
    migrate(settings, "downgrade", revision)
    assert projected(db) == before and full_shape(db) == shape
    migrate(settings, "upgrade", "head")


def test_release_active_month_without_general_and_explicit_zero(trainer: TrainerScene) -> None:
    t, c = trainer, trainer.base.client
    source = initial(t)
    m = source["occurred_on"][:7]
    assert read(c, t.trainer, m)["base_input"] == "input_required"
    assigned = command(c, t.trainer, m, "set", "65")
    assert write(c, t.trainer, m, assigned).status_code == 200
    release = command(c, t.trainer, m, "release")
    before = projected(t.base.db)
    assert write(c, t.trainer, m, {**release, "reason": " "}).status_code == 422
    assert projected(t.base.db) == before
    receipt = write(c, t.trainer, m, release)
    assert receipt.status_code == 200 and receipt.json()["applied_before"] == "65"
    assert receipt.json()["applied_after"] is None and receipt.json()["reason"] == release["reason"]
    state = read(c, t.trainer, m)
    assert state["base_input"] == "input_required" and state["applied_won"] is None
    assert state["can_set"] and not state["can_release"]
    assert write(c, t.trainer, m, release).json() == receipt.json()
    zero = write(c, t.trainer, m, command(c, t.trainer, m, "set", "0"))
    assert zero.status_code == 200 and zero.json()["applied_after"] == "0"
    assert read(c, t.trainer, m)["base_input"] == "provided"
    with t.base.db.session() as db:
        assert (
            db.scalar(
                text("SELECT amount_won::text FROM workforce_effective_additional_performances")
            )
            == "25000"
        )


def test_future_preparation_remains_payable_after_year_boundary_and_release(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, c = scene, scene.client
    t = register(s, "9999-12")
    untouched = register(s, "9999-12")
    m = "2090-01"
    clock = datetime(2089, 12, 31, 14, 59, 59, 999999, tzinfo=UTC)
    # A real authenticated session spanning the Seoul New Year. Requests use a controlled
    # DB clock; grants, audit, locks, revisions and all business endpoints are unchanged.
    actor = headers(c)["X-Y3-Expected-Actor"]
    with s.db.engine.begin() as connection:
        connection.execute(
            text("""WITH shifted AS (UPDATE iam_security_states
            SET expires_at=TIMESTAMPTZ '2089-12-31 16:00:00+00'
            WHERE id IN (SELECT id FROM iam_sessions WHERE account_id=:a) RETURNING id,expires_at)
          UPDATE iam_sessions s SET expires_at=shifted.expires_at,
            created_at=shifted.expires_at-interval '8 hours',
            last_activity=TIMESTAMPTZ '2089-12-31 14:59:00+00'
          FROM shifted WHERE s.id=shifted.id"""),
            {"a": actor},
        )
    monkeypatch.setattr(IAM, "now", lambda _self: clock)
    state = read(c, t, m)
    assert (
        state["base_input"] == "no_evidence" and state["applied_won"] is None and state["can_set"]
    )
    saved = write(c, t, m, command(c, t, m, "set", "90"))
    assert saved.status_code == 200 and read(c, t, m)["base_input"] == "provided"
    stale = command(c, untouched, m, "set", "40")
    append = Audit.append_monthly_base

    def roll(a: Audit, e: MonthlyBaseChanged) -> None:
        nonlocal clock
        append(a, e)
        clock += timedelta(microseconds=1)

    with monkeypatch.context() as patch:
        patch.setattr(Audit, "append_monthly_base", roll)
        assert write(c, untouched, m, stale).json() == {"detail": "settlement_basis_missing"}
    assert read(c, t, m)["applied_won"] == "90"
    assert (
        read(c, untouched, m)["base_input"] == "no_evidence"
        and not read(c, untouched, m)["can_set"]
    )
    assert write(c, untouched, m, stale).status_code == 409
    assert write(c, t, m, command(c, t, m, "edit", "75")).status_code == 200
    assert write(c, t, m, command(c, t, m, "release")).json()["applied_after"] is None
    state = read(c, t, m)
    assert (
        state["base_input"] == "released_without_activity"
        and state["can_set"]
        and state["applied_won"] is None
    )
    assert write(c, t, m, command(c, t, m, "set", "0")).json()["applied_after"] == "0"
    assert (
        read(c, t, m)["base_input"] == "provided"
        and read(c, t, "2090-02")["base_input"] == "no_evidence"
    )
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM settlement_months")) == 1
        assert db.scalar(text("SELECT count(*) FROM audit_monthly_base_events")) == 4
        assert db.scalar(text("SELECT count(*) FROM pt_sessions")) == 0
        assert (
            db.scalar(text("SELECT count(*) FROM workforce_effective_additional_performances")) == 0
        )
