# ruff: noqa: F811
"""Actual support class input, revision, and cancellation on a real database."""

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import PrivateResponse, password_app  # noqa: F401
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_membership import headers
from tests.test_password_transition import migrate
from tests.test_pt_pass_expiration import created
from tests.test_pt_session_cancellation import cancel, operation
from tests.test_pt_session_registration import activate_trainer, payload, post, preview
from tests.test_workforce import scene  # noqa: F401
from tests.test_workforce_home import body as home_body
from tests.test_workforce_home import move
from tests.test_workforce_integrity import branch_actor, observe_waiter, wait_for_owned_block
from y3management.audit.infrastructure import Audit
from y3management.audit.public import CancelledTraining, SupportAmountSaved
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database
from y3management.use_cases import Service
from y3management.workforce.public import SupportAmount, SupportAmountChange
from y3management.workforce.support_amounts import SupportAmounts

pytestmark = pytest.mark.postgres
BASE = "/api/v1/admin/support-pay/trainers"


def support_class(t: TrainerScene) -> tuple[str, str, str]:
    ident, issued, _ = created(t)
    activate_trainer(t)
    branch = issued["issued_branch_id"]
    cmd = preview(t, payload(t, ident, issued["member_id"], branch))
    assert post(t, cmd).json()["status"] == "recorded"
    return cmd["operation_id"], cmd["day"][:7] + "-01", branch


def body(won: str, version: int = 0, reason: str = "") -> dict[str, Any]:
    return {
        "operation_id": str(uuid4()),
        "expected_version": version,
        "amount_won": won,
        "reason": reason,
    }


def change(client: TestClient, t: str, s: str, data: dict[str, Any]) -> PrivateResponse:
    return PrivateResponse(
        client.post(BASE + "/" + t + "/sessions/" + s, headers=headers(client), json=data)
    )


def rows(client: TestClient, t: str, month: str) -> PrivateResponse:
    return PrivateResponse(
        client.get(BASE + "/" + t + "/sessions", params={"month": month}, headers=headers(client))
    )


def test_exact_large_won_ordered_history_zero_and_source_cancellation(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    session, month, branch = support_class(t)
    url = BASE + "/" + t.trainer

    def current() -> dict[str, Any]:
        return dict(rows(s.client, t.trainer, month).json()[0])

    assert current()["status"] == "pending" and current()["amount_won"] is None
    initial = projected(s.db)
    huge = "9" * 4500
    zero = body("0", reason="  가상 무상 지원  ")
    for invalid in (
        body("0"),
        body("-1"),
        body("3.2"),
        body("1e2"),
        body("12", reason="\t"),
        {**body("1"), "amount_won": 1},
    ):
        assert change(s.client, t.trainer, session, invalid).status_code == 422
    assert projected(s.db) == initial
    ack = change(s.client, t.trainer, session, zero)
    assert ack.status_code == 200 and ack.json()["amount_won"] == "0"
    assert current()["status"] == "entered" and current()["amount_won"] == "0"
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_pending_support_sessions")) == 0
    saved = projected(s.db)
    assert change(s.client, t.trainer, session, zero).json() == ack.json()
    assert (
        change(s.client, t.trainer, session, {**zero, "reason": "가상 다른 사유"}).status_code
        == 409
    )
    assert change(s.client, t.trainer, session, body(huge, 1)).status_code == 422
    assert change(s.client, t.trainer, session, body("1", 0)).status_code == 409
    assert projected(s.db) == saved
    corrected = body(huge, 1, "가상 정정")
    result = change(s.client, t.trainer, session, corrected)
    assert (
        result.status_code == 200
        and result.json()["amount_won"] == huge
        and current()["amount_won"] == huge
    )
    history = s.client.get(
        url + "/sessions/" + session + "/history", headers=headers(s.client)
    ).json()
    assert [(r["before_won"], r["amount_won"], r["reason"]) for r in history] == [
        ("0", huge, "가상 정정"),
        (None, "0", "가상 무상 지원"),
    ]
    with s.db.session() as db:
        item = db.execute(
            text("""SELECT trainer_id,month,performed_branch,amount_won::text
            FROM workforce_effective_support_amounts""")
        ).one()
        assert tuple(map(str, item)) == (t.trainer, month, branch, huge)
    assert cancel(s.client, session, operation()).status_code == 200
    assert current()["status"] == "cancelled" and current()["amount_won"] is None
    after = projected(s.db)
    assert change(s.client, t.trainer, session, body("30000", 2, "뒤늦은 정정")).status_code == 409
    assert change(s.client, t.trainer, session, corrected).json() == result.json()
    assert rows(t.recipient, t.trainer, month).status_code in (401, 403)
    assert after == projected(s.db)
    with s.db.session() as db:
        for table in (
            "pt_session_payments",
            "pt_pending_support_sessions",
            "workforce_effective_support_amounts",
        ):
            assert db.scalar(text("SELECT count(*) FROM " + table)) == 0
        assert db.scalar(text("SELECT count(*) FROM workforce_support_amount_versions")) == 2
        assert db.scalar(text("SELECT version FROM workforce_support_amount_voids")) == 2
        assert db.scalar(text("SELECT count(*) FROM audit_support_amount_events")) == 2
    assert_revision_loss_guard(
        s.db, "0035_support_compensation.py", "SUPPORT_COMPENSATION_HISTORY_PRESENT"
    )


def test_payment_required_audit_finalized_month_and_performed_only_admin(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    session, month, branch = support_class(t)
    from tests.test_workforce import Scene

    with closing(branch_actor(Scene(s.client, s.db, branch), t.password)) as performed:
        assert rows(performed, t.trainer, month).status_code == 404
        cmd = body("9007199254740993")
        assert change(performed, t.trainer, session, cmd).status_code == 404
        snap = projected(s.db)
        append = Audit.append_support_amount

        def fail(a: Audit, e: SupportAmountSaved) -> None:
            append(a, e)
            raise Rejected(503, "audit_unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(Audit, "append_support_amount", fail)
            assert change(s.client, t.trainer, session, cmd).status_code == 503
        assert projected(s.db) == snap
        identity = headers(s.client)
        waiters: list[int] = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            with s.db.engine.begin() as final:
                holder = final.scalar(text("SELECT pg_backend_pid()"))
                assert isinstance(holder, int)
                final.execute(text("UPDATE settlement_months SET status='FINALIZED'"))
                capture = observe_waiter(s.db, waiters)
                try:
                    pending = pool.submit(
                        s.client.post,
                        BASE + "/" + t.trainer + "/sessions/" + session,
                        headers=identity,
                        json=cmd,
                    )
                    wait_for_owned_block(s.db, holder, waiters)
                finally:
                    event.remove(s.db.engine, "before_cursor_execute", capture)
            outcome = pending.result(timeout=10)
        assert outcome.status_code == 409 and outcome.json() == {"detail": "settlement_finalized"}
        with s.db.engine.begin() as db:
            db.execute(text("UPDATE settlement_months SET status='UNFINALIZED'"))
        assert projected(s.db) == snap
        result = change(s.client, t.trainer, session, cmd)
        assert result.status_code == 200
        receipt_url = BASE + "/" + t.trainer + "/operations/" + cmd["operation_id"]
        assert performed.get(receipt_url, headers=headers(performed)).status_code == 404
        ack = cancel(performed, session, operation())
        assert (
            ack.status_code == 200
            and "amount" not in str(ack.json())
            and "reason" not in ack.json()
        )
        with s.db.session() as reading:
            assert reading.scalar(text("SELECT count(*) FROM workforce_support_amount_voids")) == 1
            assert (
                reading.scalar(text("SELECT count(*) FROM workforce_effective_support_amounts"))
                == 0
            )


def test_cas_recovery_superseded_and_current_home_revocation(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    session, month, branch = support_class(t)
    url = BASE + "/" + t.trainer

    def status(c: TestClient, op: dict[str, Any]) -> PrivateResponse:
        return PrivateResponse(
            c.get(
                url + "/operations/" + op["operation_id"] + "/status",
                params={"session_id": session, "expected_version": op["expected_version"]},
                headers=headers(c),
            )
        )

    with closing(branch_actor(s, t.password)) as home:
        delayed = body("1")
        assert status(home, delayed).json() == {"status": "pending"}
        first = body("27")
        assert change(home, t.trainer, session, first).status_code == 200
        assert status(home, first).json() == {"status": "recorded"}
        old = projected(s.db)
        assert status(home, delayed).json() == {"status": "superseded"}
        assert change(home, t.trainer, session, delayed).status_code == 409
        assert old == projected(s.db)
        assert move(t, home_body(t, branch)).status_code == 200
        old = projected(s.db)
        assert status(home, first).status_code == 404
        assert rows(home, t.trainer, month).status_code == 404
        receipt = url + "/operations/" + first["operation_id"]
        assert home.get(receipt, headers=headers(home)).status_code == 404
        assert change(home, t.trainer, session, first).status_code == 404
        assert old == projected(s.db)
        assert rows(s.client, t.trainer, month).json()[0]["amount_won"] == "27"


def test_clock_conflicts_restore_every_change(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    ident, _, _ = support_class(t)
    original: Callable[..., SupportAmount] = SupportAmounts.save
    command = body("13000")
    before = projected(s.db)

    def early(adapter: SupportAmounts, *args: Any) -> Any:
        return original(adapter, *args[:-1], args[5] - timedelta(seconds=1))

    def late(adapter: SupportAmounts, *args: Any) -> Any:
        return original(adapter, *args[:-1], args[-1] + timedelta(days=1))

    with monkeypatch.context() as patch:
        patch.setattr(SupportAmounts, "save", early)
        assert change(s.client, t.trainer, ident, command).json() == {"detail": "clock_conflict"}
    assert projected(s.db) == before
    with monkeypatch.context() as patch:
        patch.setattr(SupportAmounts, "save", late)
        assert change(s.client, t.trainer, ident, command).status_code == 200
    before = projected(s.db)
    assert cancel(s.client, ident, operation()).json() == {"detail": "clock_conflict"}
    assert projected(s.db) == before


def test_technical_numeric_storage_limit_and_http_body_limit(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    session, _, _ = support_class(t)
    owner = UUID(headers(s.client)["X-Y3-Expected-Actor"])
    auth = s.client.cookies.get("__Host-y3-auth")
    nonce = headers(s.client)["X-CSRF-Token"]
    app = s.client.app
    assert isinstance(app, FastAPI)
    service: Service = app.state.iam_service
    amount = "7" * 131072
    command = SupportAmountChange(uuid4(), 0, amount, "")
    before = projected(s.db)
    too_long = replace(command, amount_won=amount + "1")
    with pytest.raises(Rejected) as failure:
        service.save_support_pay(
            auth, nonce, UUID(t.trainer), UUID(session), too_long, expected_actor=owner
        )
    assert failure.value.status == 422
    assert change(s.client, t.trainer, session, body("9" * 8192)).status_code == 413
    assert projected(s.db) == before
    result = service.save_support_pay(
        auth, nonce, UUID(t.trainer), UUID(session), command, expected_actor=owner
    )
    assert len(result.amount_won) == 131072 and result.amount_won == amount
    with s.db.session() as db:
        assert (
            db.scalar(
                text("SELECT length(amount_won::text) FROM workforce_effective_support_amounts")
            )
            == 131072
        )


@pytest.mark.parametrize("payment_first", [False, True])
def test_cancellation_and_entry_lock_the_same_original(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch, payment_first: bool
) -> None:
    t, s = trainer, trainer.base
    ident, _, _ = support_class(t)
    pay_path = BASE + "/" + t.trainer + "/sessions/" + ident
    cancel_path = "/api/v1/admin/training-cancellations/sessions/" + ident
    entered, release = Event(), Event()
    holders: list[int] = []
    waiters: list[int] = []
    old_pay = Audit.append_support_amount
    old_cancel = Audit.append_cancellation

    def pause(adapter: Audit) -> None:
        holders.append(adapter.s.execute(text("SELECT pg_backend_pid()")).scalar_one())
        entered.set()
        assert release.wait(8)

    def pause_pay(adapter: Audit, value: SupportAmountSaved) -> None:
        old_pay(adapter, value)
        pause(adapter)

    def pause_cancel(adapter: Audit, value: CancelledTraining) -> None:
        old_cancel(adapter, value)
        pause(adapter)

    if payment_first:
        monkeypatch.setattr(Audit, "append_support_amount", pause_pay)
    else:
        monkeypatch.setattr(Audit, "append_cancellation", pause_cancel)
    with closing(branch_actor(s, t.password)) as other:
        identity = headers(s.client)
        second_identity = headers(other)
        pay_command = body("12500")
        cancel_command = operation()
        # Both administrators can write in the appropriate scope: Master cancels the foreign
        # performed class and the Trainer's Home administrator enters the amount.
        jobs = [
            (other, pay_path, pay_command, second_identity),
            (s.client, cancel_path, cancel_command, identity),
        ]
        if not payment_first:
            jobs.reverse()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(jobs[0][0].post, jobs[0][1], headers=jobs[0][3], json=jobs[0][2])
            capture = None
            try:
                assert entered.wait(6)
                capture = observe_waiter(s.db, waiters)
                second = pool.submit(
                    jobs[1][0].post, jobs[1][1], headers=jobs[1][3], json=jobs[1][2]
                )
                wait_for_owned_block(s.db, holders[0], waiters)
            finally:
                if capture is not None:
                    event.remove(s.db.engine, "before_cursor_execute", capture)
                release.set()
            assert first.result(timeout=12).status_code == 200
            assert second.result(timeout=12).status_code == (200 if payment_first else 409)
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM workforce_effective_support_amounts")) == 0
        assert db.scalar(text("SELECT count(*) FROM pt_pending_support_sessions")) == 0
        assert db.scalar(text("SELECT count(*) FROM workforce_support_amount_voids")) == int(
            payment_first
        )
        assert db.scalar(text("SELECT count(*) FROM workforce_support_amount_versions")) == int(
            payment_first
        )
        assert (
            db.scalar(text("SELECT count(*) FROM pt_pass_balance_versions WHERE kind='restore'"))
            == 1
        )


def test_actual_0034_class_payment_and_cancellation_survive_round_trip(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    old_revision = "0034_pt_session_cancellation"
    migrate(settings, "downgrade", old_revision)
    archive = archive_backend(tmp_path, "700fdfe7a3e692b23facea194ce4331efe4d6853")
    entry = archive / "seed-input.json"
    entry.write_text(json.dumps({"password": password}))
    entry.chmod(0o600)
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
from tests.test_pt_session_cancellation import cancel,operation
from tests.test_workforce import Scene
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 password=json.loads(Path('seed-input.json').read_text())['password']
 login_password(c,password)
 branch=call(c,'/admin/branches',csrf(c),{'code':'PT34','name':'가상 지점'})
 assert branch.status_code==201
 s=Scene(c,c.app.state.database,branch.json()['id'])
 r=s.send({**s.body(),'rate_percent':50})
 assert r.status_code==201
 with closing(TestClient(c.app,base_url=ORIGIN)) as recipient:
  t=TrainerScene(s,r.json()['trainer']['id'],recipient,secrets.token_urlsafe(24),'historical.trainer')
  pass_id,issued,_=created(t);activate_trainer(t)
  for b in (s.branch,issued['issued_branch_id']):
   cmd=preview(t,payload(t,pass_id,issued['member_id'],b))
   assert post(t,cmd).json()['status']=='recorded'
   if b==s.branch:assert cancel(c,cmd['operation_id'],operation()).status_code==200
""",
    )
    original, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    upgraded = projected(db)
    assert {k for k in original if original[k] != upgraded[k]} == {"alembic_version"}
    with db.session() as conn:
        assert conn.scalar(text("SELECT count(*) FROM pt_pending_support_sessions")) == 1
        assert conn.scalar(text("SELECT count(*) FROM workforce_effective_support_amounts")) == 0
        assert conn.scalar(text("SELECT count(*) FROM pt_session_cancellations")) == 1
        assert conn.scalar(text("SELECT count(*) FROM pt_session_payments")) == 1
    migrate(settings, "downgrade", old_revision)
    assert projected(db) == original and full_shape(db) == shape
    migrate(settings, "upgrade", "head")
