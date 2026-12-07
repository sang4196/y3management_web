# ruff: noqa: F811
"""Real dated additional performance, source provenance and current management scope."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import PrivateResponse, password_app  # noqa: F401
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import headers
from tests.test_password_transition import migrate
from tests.test_workforce import Scene, scene  # noqa: F401
from tests.test_workforce_home import body as home_body
from tests.test_workforce_home import destination, move
from tests.test_workforce_integrity import branch_actor, observe_waiter, wait_for_owned_block
from y3management.audit.infrastructure import Audit
from y3management.audit.public import PerformanceSaved
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database

pytestmark = pytest.mark.postgres
SEOUL = ZoneInfo("Asia/Seoul")
BASE = "/api/v1/admin/additional-performances/trainers/"


def command(**fields: Any) -> dict[str, Any]:
    return {
        "operation_id": str(uuid4()),
        "occurred_on": datetime.now(SEOUL).date().isoformat(),
        "description": "가상 회원 유지",
        "amount_won": "25000",
        **fields,
    }


def post(client: TestClient, trainer_id: str, cmd: dict[str, Any]) -> PrivateResponse:
    return PrivateResponse(
        client.post(BASE + trainer_id + "/records", headers=headers(client), json=cmd)
    )


def test_registration_day_no_write_and_exact_recovery(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    c = s.client
    before = projected(s.db)
    day = datetime.now(SEOUL).date()
    for invalid in [command(amount_won=v) for v in ["0", "-3", "1.5", "1e5", "0001", 3]] + [
        command(description="   "),
        command(description="a\nb"),
        command(occurred_on=day.toordinal()),
        command(occurred_on=day.isoformat() + "T00:00:00"),
        command(cost_branch=s.branch),
        command(occurred_on=(day + timedelta(days=1)).isoformat()),
    ]:
        assert post(c, t.trainer, invalid).status_code == 422
    assert (
        post(c, t.trainer, command(occurred_on=(day - timedelta(days=1)).isoformat())).status_code
        == 409
    )
    cmd = command(amount_won="9" * 4500, description="  가상 회원 유지  ")
    prompt = post(c, t.trainer, cmd)
    assert prompt.status_code == 200 and prompt.json()["status"] == "home_choice_required"
    opts = prompt.json()["options"]
    assert (
        len(opts) == 1 and opts[0]["branch"] == s.branch and opts[0]["start_kind"] == "registered"
    )
    assert projected(s.db) == before
    cmd["choice"] = opts[0]["key"]
    response = post(c, t.trainer, cmd)
    assert response.status_code == 200 and response.json()["status"] == "registered"
    receipt = response.json()["receipt"]
    assert receipt["cost_branch"] == s.branch and receipt["description"] == "가상 회원 유지"
    assert receipt["amount_won"] == cmd["amount_won"]
    snap = projected(s.db)
    assert post(c, t.trainer, cmd).json() == response.json()
    assert post(c, t.trainer, {**cmd, "amount_won": "1"}).status_code == 409
    path = BASE + t.trainer + "/operations/" + cmd["operation_id"]
    assert c.get(path, headers=headers(c)).json() == receipt
    assert c.post(path + "/close", headers=headers(c), json={}).json() == response.json()
    assert projected(s.db) == snap
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM audit_additional_performance_events")) == 1
        assert (
            db.scalar(
                text("SELECT amount_won::text FROM workforce_effective_additional_performances")
            )
            == cmd["amount_won"]
        )
    assert_revision_loss_guard(
        s.db, "0036_additional_performance.py", "ADDITIONAL_PERFORMANCE_HISTORY_PRESENT"
    )


def test_return_to_home_intervals_revalidated_and_current_authority(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    a, b = s.branch, destination(t)
    with closing(branch_actor(s, t.password)) as admin:
        cmd = command()
        early = post(admin, t.trainer, cmd).json()["options"][0]["key"]
        assert move(t, home_body(t, b)).status_code == 200
        assert post(admin, t.trainer, {**cmd, "choice": early}).status_code == 404
        assert move(t, home_body(t, a)).status_code == 200
        snapshot = projected(s.db)
        again = post(admin, t.trainer, {**cmd, "choice": early})
        opts = again.json()["options"]
        assert [o["branch"] for o in opts] == [a, b, a] and len({o["key"] for o in opts}) == 3
        assert opts[0]["end"] == opts[1]["begin"] and opts[1]["end"] == opts[2]["begin"]
        for different in [
            {**cmd, "operation_id": str(uuid4())},
            {**cmd, "description": "별도 사유"},
        ]:
            assert (
                post(admin, t.trainer, {**different, "choice": opts[1]["key"]}).json()["status"]
                == "home_choice_required"
            )
        assert projected(s.db) == snapshot
        cmd["choice"] = opts[1]["key"]
        saved = post(admin, t.trainer, cmd)
        assert saved.status_code == 200 and saved.json()["receipt"]["cost_branch"] == b
        path = BASE + t.trainer + "/operations/" + cmd["operation_id"]
        assert s.client.get(path, headers=headers(s.client)).status_code == 404
        q = {"month": cmd["occurred_on"][:7] + "-01"}
        assert s.client.get(
            BASE + t.trainer + "/records", params=q, headers=headers(s.client)
        ).json() == [saved.json()["receipt"]]
        assert move(t, home_body(t, b)).status_code == 200
        assert admin.get(path, headers=headers(admin)).status_code == 404
        assert post(admin, t.trainer, cmd).status_code == 404
        with s.db.session() as db:
            row = db.execute(
                text(
                    "SELECT actor_role,current_home,cost_branch,explicit_choice,source_move,"
                    "end_move FROM workforce_additional_performances"
                )
            ).one()
            assert (
                row.actor_role == "BRANCH_ADMIN"
                and str(row.current_home) == a
                and str(row.cost_branch) == b
            )
            assert row.explicit_choice and row.source_move and row.end_move


def test_legacy_proven_day_unlimited_backdate_and_missing_history(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    observed = datetime(2020, 2, 15, 12, 0, tzinfo=SEOUL)
    created = observed - timedelta(days=100)
    # Build an observed legacy Home as produced by 0019 for an already registered Trainer.
    with s.db.engine.begin() as db:
        for table in (
            "workforce_trainers",
            "workforce_initial_snapshots",
            "workforce_registration_operations",
            "audit_workforce_initial_events",
        ):
            db.execute(text("UPDATE " + table + " SET created_at=:at"), {"at": created})
        db.execute(
            text("""UPDATE workforce_trainer_home_origins SET origin='legacy_observation',
             registration_operation_id=NULL,recorded_at=:at"""),
            {"at": observed},
        )
    before = projected(s.db)
    assert post(s.client, t.trainer, command(occurred_on="2020-02-14")).status_code == 409
    ask = post(s.client, t.trainer, command(occurred_on="2020-02-15")).json()
    assert ask["status"] == "home_choice_required" and len(ask["options"]) == 1
    assert (
        ask["options"][0]["begin"] == observed.isoformat()
        and ask["options"][0]["start_kind"] == "legacy_observation"
    )
    assert projected(s.db) == before
    cmd = command(occurred_on="2020-02-16")
    saved = post(s.client, t.trainer, cmd)
    assert saved.status_code == 200 and saved.json()["receipt"]["month"] == "2020-02-01"
    with s.db.engine.begin() as db:
        db.execute(text("UPDATE workforce_trainers SET row_version=row_version+2"))
    before = projected(s.db)
    assert post(s.client, t.trainer, command(occurred_on="2020-02-17")).json() == {
        "detail": "history_unconfirmed"
    }
    assert projected(s.db) == before
    assert post(s.client, t.trainer, cmd).json() == saved.json()


def test_required_audit_month_lock_and_closed_request(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    cmd = command()
    cmd["choice"] = post(s.client, t.trainer, cmd).json()["options"][0]["key"]
    baseline = projected(s.db)
    append = Audit.append_performance

    def fail(a: Audit, e: PerformanceSaved) -> None:
        append(a, e)
        raise Rejected(503, "audit_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Audit, "append_performance", fail)
        assert post(s.client, t.trainer, cmd).status_code == 503
    assert projected(s.db) == baseline
    with s.db.engine.begin() as db:
        db.execute(
            text("""INSERT INTO settlement_months(organization_id,trainer_id,month,status)
             SELECT organization_id,id,:m,'UNFINALIZED' FROM workforce_trainers"""),
            {"m": cmd["occurred_on"][:7] + "-01"},
        )
    who = headers(s.client)
    waiters: list[int] = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        with s.db.engine.begin() as final:
            holder = final.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(holder, int)
            final.execute(text("UPDATE settlement_months SET status='FINALIZED'"))
            capture = observe_waiter(s.db, waiters)
            try:
                pending = pool.submit(
                    s.client.post, BASE + t.trainer + "/records", headers=who, json=cmd
                )
                wait_for_owned_block(s.db, holder, waiters)
            finally:
                event.remove(s.db.engine, "before_cursor_execute", capture)
        result = pending.result(timeout=10)
    assert result.status_code == 409 and result.json() == {"detail": "settlement_finalized"}
    assert post(s.client, t.trainer, command()).json() == {"detail": "settlement_finalized"}
    with s.db.engine.begin() as db:
        assert db.scalar(text("SELECT count(*) FROM workforce_additional_performances")) == 0
        assert db.scalar(text("SELECT count(*) FROM audit_additional_performance_events")) == 0
        db.execute(text("UPDATE settlement_months SET status='UNFINALIZED'"))
    path = BASE + t.trainer + "/operations/" + cmd["operation_id"]
    assert s.client.get(path, headers=who).status_code == 404
    for _ in range(2):
        assert s.client.post(path + "/close", headers=who, json={}).json() == {"status": "closed"}
    assert s.client.get(path, headers=who).status_code == 410
    assert post(s.client, t.trainer, cmd).status_code == 410
    assert_revision_loss_guard(
        s.db, "0036_additional_performance.py", "ADDITIONAL_PERFORMANCE_HISTORY_PRESENT"
    )


def test_populated_0035_support_amount_and_prior_sources_survive_round_trip(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    original_revision = "0035_support_compensation"
    migrate(settings, "downgrade", original_revision)
    archive = archive_backend(tmp_path, "81c05c086d9222d44b2fbaa67731aad176707ac0")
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
from tests.test_support_compensation import support_class,change,body
from tests.test_workforce import Scene
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 password=json.loads(Path('seed-input.json').read_text())['password']
 login_password(c,password)
 b=call(c,'/admin/branches',csrf(c),{'code':'HIST35','name':'가상 기존 지점'})
 assert b.status_code==201
 s=Scene(c,c.app.state.database,b.json()['id'])
 r=s.send(s.body())
 assert r.status_code==201
 with closing(TestClient(c.app,base_url=ORIGIN)) as rc:
  t=TrainerScene(s,r.json()['trainer']['id'],rc,secrets.token_urlsafe(24),'historical.trainer')
  session,month,branch=support_class(t)
  assert change(c,t.trainer,session,body('31000')).status_code==200
  assert change(c,t.trainer,session,body('35000',1,'가상 수정')).status_code==200
""",
    )
    original, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert {k for k in original if original[k] != after[k]} == {"alembic_version"}
    with db.session() as conn:
        assert conn.scalar(text("SELECT count(*) FROM workforce_support_amount_versions")) == 2
        row = conn.execute(
            text("""SELECT source_kind,amount_won::text AS won
                                FROM workforce_effective_additional_performances""")
        ).one()
        assert tuple(row) == ("SUPPORT", "35000")
    migrate(settings, "downgrade", original_revision)
    assert projected(db) == original and full_shape(db) == shape
    migrate(settings, "upgrade", "head")


def test_seoul_midnight_empty_intervals_and_current_day(trainer: TrainerScene) -> None:
    from dataclasses import replace
    from uuid import UUID

    from y3management.iam.public import Caller
    from y3management.workforce.performances import Performances
    from y3management.workforce.public import (
        HomeEvidence,
        PerformanceChoiceRequired,
        PerformanceCommand,
        PerformanceInterval,
    )

    t = trainer
    a, b, c = uuid4(), uuid4(), uuid4()
    day = datetime(2025, 12, 1, tzinfo=SEOUL)
    midnight = day + timedelta(days=1)
    # An instantaneous double change at Seoul midnight has no elapsed local interval.
    facts = (
        HomeEvidence(day - timedelta(hours=3), 1, a, "registered", None),
        HomeEvidence(midnight, 2, c, None, uuid4()),
        HomeEvidence(midnight, 3, b, None, uuid4()),
    )
    cmd = PerformanceCommand(uuid4(), day.date(), "가상", "1")
    caller = Caller(uuid4(), uuid4(), None, True)
    with t.base.db.session() as db:
        port = Performances(db, b"qa-only")
        args = (caller, UUID(t.trainer))
        names = {a: "가상 A", b: "가상 B", c: "가상 C"}
        prev = port.decide(*args, cmd, facts, names, midnight + timedelta(hours=3))
        assert isinstance(prev, PerformanceInterval) and prev.source.branch == a
        assert prev.end == midnight and not prev.explicit and prev.end_move is None
        today = replace(cmd, occurred_on=midnight.date())
        with pytest.raises(Rejected, match="history_unconfirmed"):
            port.decide(*args, today, facts, names, midnight)
        now = midnight + timedelta(seconds=20)
        current = port.decide(*args, today, facts, names, now)
        assert (
            isinstance(current, PerformanceInterval)
            and current.begin == midnight
            and current.end == now
        )
        assert current.source.branch == b and not current.explicit
        partial = port.decide(
            *args,
            today,
            (HomeEvidence(now - timedelta(seconds=1), 3, b, "legacy_observation", None),),
            names,
            now,
        )
        assert isinstance(partial, PerformanceChoiceRequired) and len(partial.options) == 1
        assert partial.options[0].end == now


def test_conflicting_registration_audit_is_private_and_held(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    other = destination(t)
    with s.db.engine.begin() as db:
        db.execute(
            text("""UPDATE audit_workforce_initial_events SET target_home=:other
           WHERE event_kind='trainer_registered'"""),
            {"other": other},
        )
    snap = projected(s.db)
    assert post(s.client, t.trainer, command()).json() == {"detail": "history_unconfirmed"}
    assert projected(s.db) == snap
