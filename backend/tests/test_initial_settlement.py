# ruff: noqa: F811
"""First close reviews complete payout originals and stores one immutable result."""

import json
from datetime import datetime, time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import password_app  # noqa: F401
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import headers
from tests.test_monthly_settlement_review import BASE, get, monthly_base
from tests.test_password_transition import migrate
from tests.test_performance_corrections import action, change, initial
from tests.test_pt_pass_issuance import issue, setup
from tests.test_pt_session_registration import activate_trainer, payload, post, preview
from tests.test_support_compensation import body, support_class
from tests.test_support_compensation import change as pay
from tests.test_workforce import scene  # noqa: F401
from tests.test_workforce_home import body as home_body
from tests.test_workforce_home import destination, move
from tests.test_workforce_state import change as set_state
from tests.test_workforce_state import request as state_body
from y3management.audit.infrastructure import Audit
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database
from y3management.iam.infrastructure import IAM
from y3management.use_cases import Service
from y3management.workforce.public import PerformanceAction

pytestmark = pytest.mark.postgres
SEOUL = ZoneInfo("Asia/Seoul")


def review(c: TestClient, t: str, m: str) -> Any:
    return c.get(BASE + t + "/" + m + "/closing", headers=headers(c))


def submit(c: TestClient, t: str, m: str, cmd: dict[str, str]) -> Any:
    return c.post(BASE + t + "/" + m + "/closing", json=cmd, headers=headers(c))


def end_month(db: Database, m: str, patch: pytest.MonkeyPatch) -> datetime:
    first = datetime.fromisoformat(m + "-01").date()
    next_month = first.replace(year=first.year + (first.month == 12), month=first.month % 12 + 1)
    end = datetime.combine(next_month, time.min, SEOUL)
    with db.engine.begin() as connection:
        connection.execute(
            text("""WITH shifted AS (UPDATE iam_security_states
          SET expires_at=CAST(:at AS timestamptz)+interval '7 hours'
          WHERE id IN (SELECT id FROM iam_sessions) RETURNING id,expires_at)
          UPDATE iam_sessions s SET expires_at=shifted.expires_at,
            created_at=shifted.expires_at-interval '8 hours',
            last_activity=CAST(:at AS timestamptz)-interval '1 minute'
          FROM shifted WHERE s.id=shifted.id"""),
            {"at": end},
        )
    patch.setattr(IAM, "now", lambda _self: end)
    return end


def test_same_total_edit_needs_new_review_then_idempotent_immutable_original(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    c = s.client
    source = initial(t)
    m = source["month"][:7]
    monthly_base(c, t.trainer, m, "2500000")
    assert review(c, t.trainer, m).json()["reasons"] == ["month_not_ended"]
    end_month(s.db, m, monkeypatch)
    r = review(c, t.trainer, m).json()
    assert r["status"] == "ready" and r["facts"]["total_won"] == "2525000"
    assert any(
        i["id"] == source["id"] and i["cost_branch"] == s.branch for i in r["facts"]["items"]
    )
    cmd = {"operation_id": str(uuid4()), "review_token": r["review_token"]}
    edit = change(
        "edit",
        source_id=source["id"],
        expected_version=0,
        reason="가상 내용 정정",
        amount_won=source["amount_won"],
        description="정정한 보상 내용",
    )
    assert action(c, t.trainer, edit).status_code == 200
    before = projected(s.db)
    assert submit(c, t.trainer, m, cmd).json() == {"detail": "settlement_changed"}
    assert projected(s.db) == before
    updated = review(c, t.trainer, m).json()
    assert (
        updated["facts"]["total_won"] == r["facts"]["total_won"]
        and updated["review_token"] != r["review_token"]
    )
    cmd["review_token"] = updated["review_token"]
    committed = submit(c, t.trainer, m, cmd).json()
    assert committed["status"] == "finalized" and committed["facts"] == updated["facts"]
    assert submit(c, t.trainer, m, cmd).json() == committed == review(c, t.trainer, m).json()
    assert submit(c, t.trainer, m, {**cmd, "operation_id": str(uuid4())}).status_code == 409
    assert get(c, t.trainer, m).json()["status"] == "finalized"
    assert (
        action(
            c, t.trainer, {**edit, "expected_version": 1, "operation_id": str(uuid4())}
        ).status_code
        == 409
    )
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM audit_initial_settlement_events")) == 1
    assert_revision_loss_guard(
        s.db, "0039_initial_monthly_settlement.py", "SETTLEMENT_CONFIRMATION_HISTORY_PRESENT"
    )


def test_support_pending_confirmed_zero_and_atomic_audit(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    c = s.client
    sid, month, branch = support_class(t)
    m = month[:7]
    monthly_base(c, t.trainer, m, "42000")
    end_month(s.db, m, monkeypatch)
    assert review(c, t.trainer, m).json()["reasons"] == ["support_amount_required"]
    assert pay(c, t.trainer, sid, body("0", reason="가상 0원")).status_code == 200
    r = review(c, t.trainer, m).json()
    assert r["facts"]["total_won"] == "42000"
    support = next(i for i in r["facts"]["items"] if i["kind"] == "support")
    assert support["id"] == sid and support["amount_won"] == "0"
    assert support["cost_branch"] != s.branch
    cmd = {"operation_id": str(uuid4()), "review_token": r["review_token"]}
    before = projected(s.db)
    with monkeypatch.context() as patch:

        def reject(*args: object) -> None:
            raise Rejected(503, "unavailable")

        patch.setattr(Audit, "append_settlement", reject)
        assert submit(c, t.trainer, m, cmd).status_code == 503
    assert projected(s.db) == before and review(c, t.trainer, m).json()["status"] == "ready"
    assert submit(c, t.trainer, m, cmd).json()["status"] == "finalized"


def test_session_original_and_changed_cost_home_hold(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    data = setup(t, price_won="123001", session_count="5")
    pid = issue(s, data).json()["pass_record"]["id"]
    activate_trainer(t)
    cmd = payload(t, pid, data["member_id"], s.branch)
    assert post(t, preview(t, cmd)).status_code == 200
    m = cmd["day"][:7]
    monthly_base(s.client, t.trainer, m, "1")
    dest = destination(t)
    change_home = home_body(t, dest)
    end_month(s.db, m, monkeypatch)
    v = review(s.client, t.trainer, m).json()
    assert v["status"] == "ready"
    items = v["facts"]["items"]
    normal = next(i for i in items if i["kind"] == "ordinary")
    assert normal["id"] == cmd["operation_id"] and normal["basis"]["issued_price_won"] == "123001"
    assert normal["cost_branch"] == s.branch and items[0]["cost_branch"] == s.branch
    assert data["member_id"] not in json.dumps(v) and "phone" not in json.dumps(v)
    # Supply the historical timestamp when the move is written. Operation, transition
    # and audit are created together with all existing non-deferrable constraints enabled.
    with s.db.session() as db:
        at = db.scalar(
            text("SELECT start_from FROM pt_sessions WHERE id=:id"), {"id": cmd["operation_id"]}
        )
    app = s.client.app
    assert isinstance(app, FastAPI)
    engine = app.state.database.engine

    def historical_clock(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, executemany: bool
    ) -> tuple[str, Any]:
        if statement.strip().lower() == "select clock_timestamp()":
            return "SELECT CAST(%s AS timestamptz)", (at,)
        return statement, params

    event.listen(engine, "before_cursor_execute", historical_clock, retval=True)
    try:
        assert move(t, change_home).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", historical_clock)
    before = projected(s.db)
    assert review(s.client, t.trainer, m).json()["reasons"] == ["impact_unresolved"]
    assert (
        submit(
            s.client,
            t.trainer,
            m,
            {"operation_id": str(uuid4()), "review_token": v["review_token"]},
        ).status_code
        == 409
    )
    assert projected(s.db) == before


def test_inactive_zero_requires_full_month_evidence_and_old_closed_remains_unknown(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    assert set_state(t, state_body(t, False)).status_code == 200
    m = "2089-09"
    monthly_base(s.client, t.trainer, m, "0")
    end_month(s.db, m, monkeypatch)
    r = review(s.client, t.trainer, m).json()
    assert (
        r["status"] == "not_required"
        and r["facts"]["total_won"] == "0"
        and r["review_token"] is None
    )
    with s.db.engine.begin() as db:
        db.execute(
            text("UPDATE settlement_months SET status='FINALIZED' WHERE trainer_id=:t"),
            {"t": t.trainer},
        )
    before = projected(s.db)
    assert review(s.client, t.trainer, m).json()["status"] == "legacy_finalized"
    assert (
        submit(
            s.client, t.trainer, m, {"operation_id": str(uuid4()), "review_token": "0" * 64}
        ).status_code
        == 409
    )
    assert projected(s.db) == before


def test_largest_total_and_database_original_integrity(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    c = s.client
    originals = [initial(t), initial(t)]
    m = originals[0]["month"][:7]
    monthly_base(c, t.trainer, m, "1")
    app = c.app
    assert isinstance(app, FastAPI)
    service: Service = app.state.iam_service
    h = headers(c)
    huge = "9" * 131072
    for row in originals:
        service.correct_performance(
            c.cookies.get("__Host-y3-auth"),
            h["X-CSRF-Token"],
            UUID(t.trainer),
            PerformanceAction(
                uuid4(),
                "edit",
                source_id=UUID(row["id"]),
                expected_version=0,
                description="가상 검증",
                reason="가상 개정",
                amount_won=huge,
            ),
            expected_actor=UUID(h["X-Y3-Expected-Actor"]),
        )
    end_month(s.db, m, monkeypatch)
    r = review(c, t.trainer, m).json()
    assert r["facts"]["total_won"] == "1" + "9" * 131072
    facts = r["facts"]
    with s.db.session() as db:
        args = {"t": t.trainer, "m": m + "-01"}
        for invalid in [
            {**facts, "total_won": "0"},
            {**facts, "other_won": "0"},
            {k: v for k, v in facts.items() if k != "items"},
            {**facts, "total_won": "0.1"},
            {**facts, "items": []},
        ]:
            assert not db.scalar(
                text("""SELECT settlement_valid_original(CAST(:f AS jsonb),
                CAST(:t AS uuid),CAST(:m AS date))"""),
                {**args, "f": json.dumps(invalid)},
            )
    cmd = {"operation_id": str(uuid4()), "review_token": r["review_token"]}
    result = submit(c, t.trainer, m, cmd).json()
    assert result["facts"] == facts and result["review_token"] is None
    for query in [
        "UPDATE settlement_initial_confirmations SET facts=facts",
        "DELETE FROM audit_initial_settlement_events",
        "UPDATE settlement_months SET status='UNFINALIZED'",
    ]:
        with pytest.raises(IntegrityError), s.db.engine.begin() as conn:
            conn.execute(text(query))
    assert review(c, t.trainer, m).json() == result


def test_populated_0038_base_survives_first_close_upgrade(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    revision = "0038_monthly_base_salary"
    migrate(settings, "downgrade", revision)
    archive = archive_backend(tmp_path, "eb25e09e5f29b62fbe118f55d45f4122b5132283")
    seed = archive / "seed-input.json"
    seed.write_text(json.dumps({"password": password}))
    seed.chmod(0o600)
    execute_original(
        archive,
        settings,
        """import json,os
os.environ['Y3_IAM_MODE']='password'
from pathlib import Path
from fastapi.testclient import TestClient
from tests.password_helpers import call,login_password
from tests.test_iam import ORIGIN,csrf
from tests.test_workforce import Scene
from tests.test_monthly_settlement_review import monthly_base
from y3management.application import create_app
from y3management.config import load_settings
from sqlalchemy import text
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 login_password(c,json.loads(Path('seed-input.json').read_text())['password'])
 b=call(c,'/admin/branches',csrf(c),{'code':'HIST38','name':'가상 기존 지점'})
 assert b.status_code==201
 s=Scene(c,c.app.state.database,b.json()['id'])
 r=s.send(s.body()); assert r.status_code==201
 monthly_base(c,r.json()['trainer']['id'],'2090-01','600')
 with s.db.engine.begin() as connection:
  connection.execute(text("UPDATE settlement_months SET status='FINALIZED'"))
""",
    )
    before, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert {k for k in before if before[k] != after[k]} == {"alembic_version"}
    with db.session() as session:
        assert session.scalar(text("SELECT count(*) FROM settlement_initial_confirmations")) == 0
        assert session.scalar(text("SELECT status FROM settlement_months")) == "FINALIZED"
    migrate(settings, "downgrade", revision)
    assert projected(db) == before and full_shape(db) == shape
    migrate(settings, "upgrade", "head")
