# ruff: noqa: F811
"""Real PostgreSQL cancellation preserves the source, original Pass and settlement facts."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import (  # noqa: F401
    PrivateResponse,
    activate,
    call,
    link_token,
    login_password,
    password_app,
)
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import grant_operator, headers
from tests.test_password_transition import migrate
from tests.test_pt_pass_adjustment import adjust
from tests.test_pt_pass_adjustment import body as adjustment
from tests.test_pt_pass_expiration import body as state_change
from tests.test_pt_pass_expiration import change as expire
from tests.test_pt_pass_expiration import created, detail
from tests.test_pt_pass_issuance import issue
from tests.test_pt_session_registration import (
    activate_trainer,
    confirm_existing,
    payload,
    post,
    preview,
)
from tests.test_workforce import Scene, scene  # noqa: F401
from tests.test_workforce_integrity import branch_actor, observe_waiter, wait_for_owned_block
from y3management.audit.infrastructure import Audit
from y3management.audit.public import CancelledTraining
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database

pytestmark = pytest.mark.postgres
BASE = "/api/v1/admin/training-cancellations"


def operation() -> dict[str, str]:
    return {"operation_id": str(uuid4()), "reason": "  가상 수업 중복 입력  "}


def cancel(client: TestClient, ident: str, command: dict[str, str]) -> PrivateResponse:
    return PrivateResponse(
        client.post(BASE + "/sessions/" + ident, headers=headers(client), json=command)
    )


def listed(client: TestClient, branch: str, day: str) -> PrivateResponse:
    return PrivateResponse(
        client.get(
            BASE + "/sessions", params={"branch": branch, "day": day}, headers=headers(client)
        )
    )


def test_restore_original_current_expired_pass_and_preserve_raw_reread(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    command = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    session = command["operation_id"]
    original = post(t, command)
    assert original.status_code == 200 and original.json()["status"] == "recorded"
    secondary = issue(s, {**issued, "operation_id": str(uuid4())})
    assert secondary.status_code == 200
    second = secondary.json()["pass_record"]["id"]
    assert expire(s, pass_id, state_change(1)).status_code == 200
    assert adjust(s, pass_id, adjustment(2, 2, "-4")).status_code == 200
    old = projected(s.db)
    before = listed(s.client, s.branch, command["day"])
    assert before.status_code == 200 and len(before.json()) == 1
    assert set(before.json()[0]) == {
        "id",
        "member_id",
        "trainer_id",
        "slot_start",
        "recorded_at",
        "cancelled",
    }
    assert not before.json()[0]["cancelled"]
    action = operation()
    receipt = cancel(s.client, session, action)
    assert receipt.status_code == 200
    ack = receipt.json()
    assert set(ack) == {"operation_id", "session_id", "performed_branch", "cancelled_at"}
    assert ack["operation_id"] == action["operation_id"] and ack["session_id"] == session
    assert ack["cancelled_at"].endswith("+09:00")
    result = detail(s, pass_id).json()
    assert result["manual_expired"] and result["remaining_sessions"] == "1"
    assert detail(s, second).json()["remaining_sessions"] == "5"
    assert listed(s.client, s.branch, command["day"]).json()[0]["cancelled"]
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_effective_session_payments")) == 0
        assert db.scalar(text("SELECT count(*) FROM pt_effective_sessions")) == 0
        row = db.execute(
            text("""SELECT b.before_version,b.version,b.before_remaining,b.remaining,
          b.manual_expired,b.delta,a.reason,a.actor_role,c.consume_version
          FROM pt_pass_balance_versions b
          JOIN pt_session_cancellations c ON c.operation_id=b.source_cancellation_id
          JOIN audit_pt_cancellation_events a ON a.operation_id=c.operation_id""")
        ).one()
        assert tuple(row) == (3, 4, 0, 1, True, 1, action["reason"].strip(), "MASTER", 2)
    with s.db.engine.begin() as db:
        db.execute(text("UPDATE settlement_months SET status='FINALIZED'"))
    before_replay = projected(s.db)
    assert cancel(s.client, session, action).json() == ack
    assert cancel(s.client, session, {**action, "reason": "다른 사유"}).status_code == 409
    assert cancel(s.client, session, operation()).status_code == 409
    assert (
        s.client.get(
            BASE + "/operations/" + action["operation_id"], headers=headers(s.client)
        ).json()
        == ack
    )
    assert post(t, command).json() == original.json()
    assert projected(s.db) == before_replay
    for table in (
        "pt_sessions",
        "pt_session_payments",
        "pt_pass_state_versions",
        "audit_pt_session_events",
    ):
        assert old[table] == before_replay[table]
    assert_revision_loss_guard(
        s.db, "0034_pt_session_cancellation.py", "PT_CANCELLATION_HISTORY_PRESENT"
    )


def test_support_performed_branch_scope_and_only_active_prior(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t, issued_source=True)
    # Home and issue are both the base branch. Perform at the other registered branch.
    with s.db.session() as db:
        other = str(
            db.scalar(
                text("SELECT id FROM organization_branches WHERE id<>:base"), {"base": s.branch}
            )
        )
    activate_trainer(t)
    base = payload(t, pass_id, issued["member_id"], other)
    first = preview(t, base)
    assert post(t, first).json()["status"] == "recorded"
    second = preview(t, {**base, "operation_id": str(uuid4())}, existing=1)
    assert post(t, second).json()["status"] == "recorded"
    candidate = {**base, "operation_id": str(uuid4())}
    stale = confirm_existing(t, candidate, 2)

    admin = call(
        s.client,
        "/admin/accounts",
        csrf(s.client),
        {"login_id": "performed.admin", "branch_id": other},
    )
    assert admin.status_code == 201
    changed = s.client.post(
        "/api/v1/admin/branches/" + other + "/state",
        headers=headers(s.client),
        json={"expected_version": "1", "active": False},
    )
    assert changed.status_code == 200
    with closing(branch_actor(s, t.password)) as wrong:
        args = operation()
        assert listed(wrong, other, base["day"]).status_code == 404
        assert cancel(wrong, first["operation_id"], args).status_code == 404
        assert cancel(t.recipient, first["operation_id"], args).status_code in (401, 403)
    grant_operator(s, t.login, s.branch)
    assert t.signin().status_code == 204
    denied_before = projected(s.db)
    assert t.recipient.get("/training-cancellations").status_code == 403
    assert t.recipient.get(BASE + "/branches", headers=headers(t.recipient)).status_code == 403
    assert cancel(t.recipient, first["operation_id"], args).status_code == 403
    assert projected(s.db) == denied_before
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_pending_support_sessions")) == 2
    with closing(TestClient(s.client.app, base_url=ORIGIN)) as performed:
        activate(performed, link_token(admin.json()["setup_link"]), t.password)
        login_password(performed, t.password, "performed.admin")
        assert listed(performed, other, base["day"]).status_code == 200
        ack = cancel(performed, first["operation_id"], args)
        assert ack.status_code == 200
        assert (
            s.client.get(
                BASE + "/operations/" + args["operation_id"], headers=headers(s.client)
            ).status_code
            == 404
        )
    fresh = confirm_existing(t, stale, 1)
    assert fresh["separate_confirmation"] != stale["separate_confirmation"]
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_sessions WHERE support_pending")) == 2
        assert db.scalar(text("SELECT count(*) FROM pt_pending_support_sessions")) == 1
        assert db.scalar(text("SELECT count(*) FROM pt_session_payments")) == 0


def test_cancellation_requires_reason_without_writes(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    cmd = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    assert post(t, cmd).json()["status"] == "recorded"
    session_id = cmd["operation_id"]
    op = {"operation_id": str(uuid4())}
    original = projected(s.db)
    for invalid in (op, {**op, "reason": ""}, {**op, "reason": "  "}, {**op, "reason": "\t"}):
        result = cancel(s.client, session_id, invalid)
        assert result.status_code == 422 and result.json() == {"detail": "invalid_request"}
        assert projected(s.db) == original
    assert cancel(s.client, session_id, {**op, "reason": "  오등록  "}).status_code == 200
    with s.db.session() as db:
        reasons = db.execute(
            text("""SELECT c.reason,a.reason FROM pt_session_cancellations c
          JOIN audit_pt_cancellation_events a USING(organization_id,operation_id)
          WHERE c.operation_id=:op"""),
            {"op": op["operation_id"]},
        ).one()
        assert tuple(reasons) == ("오등록", "오등록")


def test_month_lock_and_audit_rollback(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    source = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    assert post(t, source).json()["status"] == "recorded"
    ident = source["operation_id"]
    command = operation()
    old = projected(s.db)
    append = Audit.append_cancellation
    reached = []

    def fail(adapter: Audit, value: CancelledTraining) -> None:
        append(adapter, value)
        reached.append(True)
        raise Rejected(503, "audit_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Audit, "append_cancellation", fail)
        assert cancel(s.client, ident, command).status_code == 503
    assert reached == [True] and projected(s.db) == old
    identity = headers(s.client)
    waiters: list[int] = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        with s.db.engine.begin() as finalize:
            holder = finalize.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(holder, int)
            finalize.execute(text("UPDATE settlement_months SET status='FINALIZED'"))
            capture = observe_waiter(s.db, waiters)
            try:
                pending = pool.submit(
                    s.client.post, BASE + "/sessions/" + ident, headers=identity, json=command
                )
                wait_for_owned_block(s.db, holder, waiters)
                assert not pending.done()
            finally:
                event.remove(s.db.engine, "before_cursor_execute", capture)
        outcome = pending.result(timeout=10)
    assert outcome.status_code == 409 and outcome.json() == {"detail": "settlement_finalized"}
    new = projected(s.db)
    assert {k for k in old if new[k] != old[k]} == {"settlement_months"}
    with s.db.engine.begin() as db:
        db.execute(text("UPDATE settlement_months SET status='UNFINALIZED'"))
    assert cancel(s.client, ident, command).status_code == 200


def test_simultaneous_distinct_administrators_restore_only_once(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    cmd = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    assert post(t, cmd).json()["status"] == "recorded"
    gate = Barrier(2)

    def attempt(c: TestClient, h: dict[str, str], args: dict[str, str]) -> int:
        gate.wait(timeout=5)
        return int(
            c.post(BASE + "/sessions/" + cmd["operation_id"], json=args, headers=h).status_code
        )

    with closing(branch_actor(s, t.password)) as branch:
        identities = [headers(c) for c in (s.client, branch)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [
                pool.submit(attempt, c, h, operation())
                for c, h in zip((s.client, branch), identities, strict=True)
            ]
            assert sorted(p.result(timeout=10) for p in pending) == [200, 409]
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_session_cancellations")) == 1
        assert db.scalar(text("SELECT count(*) FROM audit_pt_cancellation_events")) == 1
        assert (
            db.scalar(text("SELECT count(*) FROM pt_pass_balance_versions WHERE kind='restore'"))
            == 1
        )


def test_populated_0033_round_trip_keeps_sources_payments_and_constraint_history(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    old_head = "0033_pt_session_registration"
    migrate(settings, "downgrade", old_head)
    archive = archive_backend(tmp_path, "ba32731afdd0d4a86e7fa0764e5a8a3485e5d5a1")
    secret_input = archive / "seed-input.json"
    secret_input.write_text(json.dumps({"password": password}))
    secret_input.chmod(0o600)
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
from tests.test_pt_pass_expiration import created
from tests.test_pt_session_registration import activate_trainer,payload,post,preview
from tests.test_workforce import Scene
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 password=json.loads(Path('seed-input.json').read_text())['password']
 login_password(c,password)
 branch=call(c,'/admin/branches',csrf(c),{'code':'PT33','name':'가상 기존 지점'})
 assert branch.status_code==201
 s=Scene(c,c.app.state.database,branch.json()['id'])
 r=s.send({**s.body(),'rate_percent':50})
 assert r.status_code==201
 with closing(TestClient(c.app,base_url=ORIGIN)) as recipient:
  t=TrainerScene(s,r.json()['trainer']['id'],recipient,secrets.token_urlsafe(24),'historical.trainer')
  pass_id,issued,_=created(t)
  activate_trainer(t)
  for b in (s.branch,issued['issued_branch_id']):
   cmd=preview(t,payload(t,pass_id,issued['member_id'],b))
   assert post(t,cmd).json()['status']=='recorded'
""",
    )
    original, shape = projected(db), full_shape(db)
    note = text("""SELECT obj_description(oid,'pg_constraint') FROM pg_constraint
      WHERE conname='balance_recording_shape' AND conrelid='pt_pass_balance_versions'::regclass""")
    with db.session() as conn:
        comment = conn.scalar(note)
        assert comment
    migrate(settings, "upgrade", "head")
    upgraded = projected(db)
    with db.session() as conn:
        upgraded["pt_pass_balance_versions"] = conn.execute(
            text("""SELECT md5(
          coalesce(string_agg(legacy,',' ORDER BY legacy),'')) FROM
          (SELECT (to_jsonb(v)-'source_cancellation_id')::text AS legacy
           FROM pt_pass_balance_versions v) rows""")
        ).scalar_one()
        assert conn.scalar(text("SELECT count(*) FROM pt_effective_sessions")) == 2
        assert conn.scalar(text("SELECT count(*) FROM pt_effective_session_payments")) == 1
        assert conn.scalar(text("SELECT count(*) FROM pt_pending_support_sessions")) == 1
        assert (
            conn.scalar(text("SELECT count(source_cancellation_id) FROM pt_pass_balance_versions"))
            == 0
        )
    assert {k for k in original if original[k] != upgraded[k]} == {"alembic_version"}
    migrate(settings, "downgrade", old_head)
    assert original == projected(db) and shape == full_shape(db)
    with db.session() as conn:
        assert conn.scalar(note) == comment
    migrate(settings, "upgrade", "head")
