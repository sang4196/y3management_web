# ruff: noqa: F811
"""Real PostgreSQL edits, joined replacements and branch-scoped transfer routing."""

import json
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import (  # noqa: F401
    PrivateResponse,
    activate,
    call,
    login_password,
    password_app,
)
from tests.test_additional_performance import BASE, command, post
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import headers
from tests.test_password_transition import migrate
from tests.test_workforce import scene  # noqa: F401
from tests.test_workforce_home import body as home_body
from tests.test_workforce_home import destination, move
from y3management.config import Settings
from y3management.database import Database

pytestmark = pytest.mark.postgres
OFFERS = "/api/v1/admin/additional-performances/offers"


def action(client: TestClient, t: str, data: dict[str, Any]) -> PrivateResponse:
    return PrivateResponse(client.post(BASE + t + "/actions", headers=headers(client), json=data))


def initial(t: TrainerScene) -> dict[str, Any]:
    c = t.base.client
    cmd = command()
    cmd["choice"] = post(c, t.trainer, cmd).json()["options"][0]["key"]
    result = post(c, t.trainer, cmd)
    assert result.status_code == 200
    return dict(result.json()["receipt"])


def change(kind: str, **fields: Any) -> dict[str, Any]:
    return {"operation_id": str(uuid4()), "kind": kind, **fields}


def detail(c: TestClient, t: str, record: str) -> dict[str, Any]:
    r = c.get(BASE + t + "/management/" + record, headers=headers(c))
    assert r.status_code == 200
    return dict(r.json())


def admin(t: TrainerScene, branch: str, login: str) -> TestClient:
    c = t.base.client
    issued = call(c, "/admin/accounts", csrf(c), {"login_id": login, "branch_id": branch})
    assert issued.status_code == 201
    client = TestClient(c.app, base_url=ORIGIN)
    activate(client, issued.json()["setup_link"].split("#token=")[1], t.password)
    login_password(client, t.password, login)
    return client


def new_trainer(t: TrainerScene, branch: str) -> str:
    r = t.base.send({**t.base.body(), "home_branch_id": branch, "name": "가상 새 대상"})
    assert r.status_code == 201
    return str(r.json()["trainer"]["id"])


def effective(db: Database) -> list[tuple[str, str]]:
    with db.session() as s:
        return [
            (str(r.source_id), r.won)
            for r in s.execute(
                text("""SELECT source_id,
                amount_won::text AS won FROM workforce_effective_additional_performances
                WHERE source_kind='OTHER' ORDER BY source_id""")
            )
        ]


def test_edit_cancel_history_receipt_and_cas(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    c = s.client
    old = initial(t)
    ident = old["id"]
    money = "9" * 4500
    cmd = change(
        "edit",
        source_id=ident,
        expected_version=0,
        reason="가상 정정",
        description="가상 수정",
        amount_won=money,
    )
    before = projected(s.db)
    for invalid in (
        {**cmd, "reason": "  "},
        {**cmd, "amount_won": "0"},
        {**cmd, "destination": s.branch},
    ):
        assert action(c, t.trainer, invalid).status_code == 422
    assert projected(s.db) == before
    ack = action(c, t.trainer, cmd)
    assert ack.status_code == 200 and ack.json()["status"] == "recorded"
    snapshot = projected(s.db)
    assert action(c, t.trainer, cmd).json() == ack.json()
    assert action(c, t.trainer, {**cmd, "operation_id": str(uuid4())}).status_code == 409
    assert c.get(BASE + t.trainer + "/operations/" + ident, headers=headers(c)).json() == old
    d = detail(c, t.trainer, ident)
    assert d["original"] == old and d["state"]["record"]["amount_won"] == money
    ev = d["events"][0]
    assert (ev["before_won"], ev["after_won"], ev["reason"]) == ("25000", money, "가상 정정")
    assert projected(s.db) == snapshot and effective(s.db) == [(ident, money)]
    cancel = change("cancel", source_id=ident, expected_version=1, reason="가상 취소")
    assert action(c, t.trainer, cancel).status_code == 200
    assert action(c, t.trainer, cancel).status_code == 200
    assert (
        action(
            c, t.trainer, {**cmd, "operation_id": str(uuid4()), "expected_version": 2}
        ).status_code
        == 409
    )
    assert effective(s.db) == [] and detail(c, t.trainer, ident)["state"]["kind"] == "cancel"
    assert_revision_loss_guard(
        s.db, "0037_performance_corrections.py", "PERFORMANCE_CORRECTION_HISTORY_PRESENT"
    )


def test_replace_same_day_window_preserves_original_and_distinct_effect(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    c = s.client
    old = initial(t)
    b = destination(t)
    assert move(t, home_body(t, b)).status_code == 200
    assert move(t, home_body(t, s.branch)).status_code == 200
    cmd = change(
        "replace",
        source_id=old["id"],
        expected_version=0,
        reason="가상 발생 구간 정정",
        replacement_trainer=t.trainer,
        occurred_on=old["occurred_on"],
        description=old["description"],
        amount_won=old["amount_won"],
    )
    before = projected(s.db)
    opts = action(c, t.trainer, cmd).json()["options"]
    assert [r["branch"] for r in opts] == [s.branch, b, s.branch]
    assert action(c, t.trainer, {**cmd, "choice": opts[0]["key"]}).status_code == 409
    assert projected(s.db) == before
    cmd["choice"] = opts[2]["key"]
    ack = action(c, t.trainer, cmd)
    assert ack.status_code == 200
    assert action(c, t.trainer, cmd).json() == ack.json()
    assert effective(s.db) == [(cmd["operation_id"], "25000")]
    origin = detail(c, t.trainer, old["id"])
    new = detail(c, t.trainer, cmd["operation_id"])
    assert (
        origin["replacement_status"] == "replaced"
        and origin["linked"][0]["record"] == cmd["operation_id"]
    )
    assert new["replacement_status"] == "replacement" and new["linked"][0]["record"] == old["id"]
    assert origin["original"] == old and new["state"]["record"]["cost_branch"] == s.branch
    assert origin["state"]["source_version"] != new["state"]["source_version"]


def test_handoff_redirect_after_source_finalized_current_scope_and_single_claim(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    master = s.client
    a, b = s.branch, destination(t)
    made = call(
        master, "/admin/branches", csrf(master), {"code": "THIRD", "name": "가상 새 수신 지점"}
    )
    assert made.status_code == 201
    c = made.json()["id"]
    old = initial(t)
    dest_b, dest_c = new_trainer(t, b), new_trainer(t, c)
    with (
        closing(admin(t, a, "handoff.origin")) as aa,
        closing(admin(t, b, "handoff.b")) as ab,
        closing(admin(t, c, "handoff.c")) as ac,
    ):
        offer = change(
            "offer", source_id=old["id"], expected_version=0, reason="가상 대상 오류", destination=b
        )
        assert action(aa, t.trainer, offer).status_code == 200 and effective(s.db) == []

        def inbox(client: TestClient) -> list[dict[str, Any]]:
            return list(client.get(OFFERS, headers=headers(client)).json())

        assert inbox(ab) == [{"id": offer["operation_id"], "destination": b}] and inbox(ac) == []
        claim = change(
            "claim",
            offer_id=offer["operation_id"],
            occurred_on=old["occurred_on"],
            amount_won="200",
            description="가상 수신 지급",
        )
        prior = action(ab, dest_b, claim)
        assert prior.status_code == 200 and prior.json()["status"] == "home_choice_required"
        claim["choice"] = prior.json()["options"][0]["key"]
        with s.db.engine.begin() as db:
            db.execute(
                text("UPDATE settlement_months SET status='FINALIZED' WHERE trainer_id=:t"),
                {"t": t.trainer},
            )
        redirect = change(
            "redirect",
            source_id=old["id"],
            offer_id=offer["operation_id"],
            destination=c,
            reason="가상 수신 지점 정정",
        )
        assert action(ab, t.trainer, redirect).status_code == 404
        assert action(aa, t.trainer, redirect).status_code == 200
        assert inbox(ab) == [] and inbox(ac) == [{"id": redirect["operation_id"], "destination": c}]
        assert action(ab, dest_b, claim).status_code == 404
        assert (
            master.get(
                BASE + t.trainer + "/management/" + old["id"], headers=headers(master)
            ).status_code
            == 200
        )
        current = detail(aa, t.trainer, old["id"])
        assert (
            current["events"][0]["reason"] == redirect["reason"]
            and current["open_offer"]["id"] == redirect["operation_id"]
        )
        # Moving the origin's Trainer revokes the former origin administrator's routing authority.
        assert move(t, home_body(t, b)).status_code == 200
        assert action(aa, t.trainer, redirect).status_code == 404
        new = change(
            "claim",
            offer_id=redirect["operation_id"],
            occurred_on=old["occurred_on"],
            amount_won="200",
            description="가상 수신 지급",
        )
        assert action(ac, dest_b, new).status_code == 404
        new["choice"] = action(ac, dest_c, new).json()["options"][0]["key"]
        denied = {**new, "operation_id": str(uuid4())}
        assert action(ac, dest_c, new).status_code == 200
        assert action(ac, dest_c, new).status_code == 200
        assert action(ac, dest_c, denied).status_code == 404 and inbox(ac) == []
        assert effective(s.db) == [(new["operation_id"], "200")]
        assert detail(ac, dest_c, new["operation_id"])["linked"] == []
        kept = detail(ab, t.trainer, old["id"])
        assert kept["replacement_status"] == "replaced" and kept["linked"] == []
        assert (
            master.get(
                BASE + dest_c + "/actions/" + new["operation_id"], headers=headers(master)
            ).status_code
            == 404
        )
        assert (
            ac.get(BASE + t.trainer + "/management/" + old["id"], headers=headers(ac)).status_code
            == 404
        )


def test_atomic_master_rollback_history_duplicate_id_and_target_month(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    from y3management.audit.infrastructure import Audit
    from y3management.audit.public import PerformanceCorrected
    from y3management.contracts import Rejected

    t, s = trainer, trainer.base
    c = s.client
    source = initial(t)
    target = new_trainer(t, destination(t))
    cmd = change(
        "replace",
        source_id=source["id"],
        expected_version=0,
        reason="가상 대상 정정",
        replacement_trainer=target,
        occurred_on=source["occurred_on"],
        amount_won="15",
        description="가상 새 대상 실적",
    )
    cmd["choice"] = action(c, t.trainer, cmd).json()["options"][0]["key"]
    with s.db.engine.begin() as db:
        db.execute(
            text("""INSERT INTO settlement_months(organization_id,trainer_id,month,status)
             SELECT organization_id,id,:m,'FINALIZED' FROM workforce_trainers WHERE id=:t"""),
            {"m": source["month"], "t": target},
        )
    assert action(c, t.trainer, cmd).json() == {"detail": "settlement_finalized"}
    with s.db.engine.begin() as db:
        db.execute(
            text("UPDATE settlement_months SET status='UNFINALIZED' WHERE trainer_id=:t"),
            {"t": target},
        )
    before = projected(s.db)
    append = Audit.append_performance_correction

    def fail(a: Audit, e: PerformanceCorrected) -> None:
        append(a, e)
        raise Rejected(503, "audit_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Audit, "append_performance_correction", fail)
        assert action(c, t.trainer, cmd).status_code == 503
    assert projected(s.db) == before and effective(s.db) == [(source["id"], "25000")]
    # A previously committed ordinary registration cannot be claimed by reusing its UUID.
    reused = {**cmd, "operation_id": source["id"], "choice": None}
    reused["choice"] = action(c, t.trainer, reused).json()["options"][0]["key"]
    assert action(c, t.trainer, reused).status_code == 404 and projected(s.db) == before
    assert action(c, t.trainer, cmd).status_code == 200
    assert effective(s.db) == [(cmd["operation_id"], "15")]
    src = detail(c, t.trainer, source["id"])
    new = detail(c, target, cmd["operation_id"])
    assert src["linked"][0]["trainer"] == target and new["linked"][0]["trainer"] == t.trainer


def test_pending_correction_close_rollback_and_actor_receipt(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    c = s.client
    old = initial(t)
    with closing(admin(t, s.branch, "correction.other")) as other:
        op = str(uuid4())
        url = BASE + t.trainer + "/actions/" + op
        assert other.post(url + "/close", headers=headers(other), json={}).json() == {
            "status": "closed"
        }
        cmd = change(
            "cancel", operation_id=op, source_id=old["id"], expected_version=0, reason="가상 취소"
        )
        assert action(other, t.trainer, cmd).status_code == 410
        assert action(c, t.trainer, cmd).status_code == 200
        assert other.get(url, headers=headers(other)).status_code == 410
        assert c.get(url, headers=headers(c)).json() == {"kind": "cancel", "operation_id": op}
        assert c.post(url + "/close", headers=headers(c), json={}).json()["status"] == "recorded"
        assert other.post(url + "/close", headers=headers(other), json={}).json() == {
            "status": "closed"
        }


def test_populated_0036_sources_survive_upgrade_and_clean_downgrade(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    revision = "0036_additional_performance"
    migrate(settings, "downgrade", revision)
    archive = archive_backend(tmp_path, "05805070a296f51391d6f08193426212ca97103c")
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
from tests.test_additional_performance import command,post
from tests.test_support_compensation import support_class,change,body
from tests.test_workforce import Scene
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 password=json.loads(Path('seed-input.json').read_text())['password']
 login_password(c,password)
 b=call(c,'/admin/branches',csrf(c),{'code':'HIST36','name':'가상 기존 지점'})
 assert b.status_code==201
 s=Scene(c,c.app.state.database,b.json()['id'])
 r=s.send(s.body())
 assert r.status_code==201
 with closing(TestClient(c.app,base_url=ORIGIN)) as rc:
  t=TrainerScene(s,r.json()['trainer']['id'],rc,secrets.token_urlsafe(24),'historical.trainer')
  cmd=command(amount_won='17000')
  cmd['choice']=post(c,t.trainer,cmd).json()['options'][0]['key']
  assert post(c,t.trainer,cmd).json()['status']=='registered'
  session,_,_=support_class(t)
  assert change(c,t.trainer,session,body('27000')).status_code==200
""",
    )
    before, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert {k for k in before if before[k] != after[k]} == {"alembic_version"}
    with db.session() as reading:
        assert set(
            reading.execute(
                text("""SELECT source_kind,amount_won::text FROM
                    workforce_effective_additional_performances""")
            )
        ) == {("OTHER", "17000"), ("SUPPORT", "27000")}
        assert reading.scalar(text("SELECT count(*) FROM workforce_performance_actions")) == 0
    migrate(settings, "downgrade", revision)
    assert projected(db) == before and full_shape(db) == shape
    migrate(settings, "upgrade", "head")
