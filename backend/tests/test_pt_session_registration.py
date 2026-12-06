# ruff: noqa: F811
"""Completed training against actual PostgreSQL history and settlement state."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy import text

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import PrivateResponse, login_password, password_app  # noqa: F401
from tests.test_branch_name_edit import create_branch
from tests.test_iam import ORIGIN
from tests.test_iam_trainer import TrainerScene, source, trainer  # noqa: F401
from tests.test_individual_support import body as support_body
from tests.test_individual_support import change as support
from tests.test_membership import headers
from tests.test_password_transition import migrate
from tests.test_pt_pass_adjustment import adjust
from tests.test_pt_pass_adjustment import body as adjustment_body
from tests.test_pt_pass_assignment import target
from tests.test_pt_pass_expiration import created
from tests.test_pt_pass_issuance import issue, setup
from tests.test_workforce import scene  # noqa: F401
from tests.test_workforce_integrity import observe_waiter, wait_for_owned_block
from y3management.application import create_app
from y3management.audit.infrastructure import Audit
from y3management.audit.public import RecordedTraining
from y3management.config import Settings
from y3management.contracts import Rejected
from y3management.database import Database
from y3management.pt_recording import SEOUL

pytestmark = pytest.mark.postgres
BASE = "/api/v1/trainer/training"


def activate_trainer(t: TrainerScene) -> None:
    assert t.complete(source(t.issue())).status_code == 204
    assert t.signin().status_code == 204


def payload(t: TrainerScene, pass_id: str, member: str, branch: str) -> dict[str, Any]:
    with t.base.db.session() as db:
        issued = (
            db.execute(text("SELECT issued_at FROM pt_passes WHERE id=:i"), {"i": pass_id})
            .scalar_one()
            .astimezone(SEOUL)
        )
    return {
        "operation_id": str(uuid4()),
        "member_id": member,
        "performed_branch": branch,
        "day": issued.date().isoformat(),
        "start": f"{issued.hour:02}:{issued.minute // 30 * 30:02}",
    }


def post(t: TrainerScene, command: dict[str, Any]) -> PrivateResponse:
    return PrivateResponse(t.recipient.post(BASE, headers=headers(t.recipient), json=command))


def confirm_existing(t: TrainerScene, command: dict[str, Any], count: int) -> dict[str, Any]:
    response = post(t, command)
    assert response.status_code == 200
    result = response.json()
    assert set(result) == {"status", "existing_count", "latest_recorded_at", "confirmation"}
    assert (
        result["status"] == "separate_confirmation_required" and result["existing_count"] == count
    )
    assert datetime.fromisoformat(result["latest_recorded_at"]).utcoffset() == timedelta(hours=9)
    assert len(result["confirmation"]) == 64
    return {**command, "separate_confirmation": result["confirmation"]}


def preview(t: TrainerScene, command: dict[str, Any], *, existing: int = 0) -> dict[str, Any]:
    if existing:
        command = confirm_existing(t, command, existing)
    response = post(t, command)
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "order_required"
    allowed = [option for option in result["options"] if option["allowed"]]
    assert len(allowed) == 1
    return {**command, "timing_choice": allowed[0]["key"]}


def test_f1_confirmed_issue_before_close_consumes_once_and_preserves_adjustment(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t, issued_source=True)
    assert adjust(s, pass_id, adjustment_body(1, 1, "-1")).status_code == 200
    activate_trainer(t)
    command = payload(t, pass_id, issued["member_id"], s.branch)
    closing = s.client.post(
        "/api/v1/admin/branches/" + s.branch + "/state",
        headers=headers(s.client),
        json={"expected_version": "1", "active": False},
    )
    assert closing.status_code == 200
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_sessions")) == 0

    before = projected(s.db)
    command = preview(t, command)
    assert projected(s.db) == before
    result = post(t, command)
    assert result.status_code == 200 and result.json()["status"] == "recorded"
    receipt = result.json()["receipt"]
    assert set(receipt) == {"id", "slot_start", "performed_branch"}
    assert receipt["id"] == command["operation_id"]
    assert receipt["slot_start"] == f"{command['day']}T{command['start']}:00+09:00"
    assert post(t, command).json() == result.json()
    replay = t.recipient.get(BASE + "/receipts/" + receipt["id"], headers=headers(t.recipient))
    assert replay.status_code == 200 and replay.json() == receipt
    confirmed_before = projected(s.db)
    already_recorded = t.recipient.post(
        BASE + "/receipts/" + receipt["id"] + "/close", headers=headers(t.recipient), json={}
    )
    assert already_recorded.status_code == 200 and already_recorded.json() == result.json()
    assert projected(s.db) == confirmed_before
    assert post(t, {**command, "timing_choice": None}).status_code == 409

    with s.db.session() as db:
        recorded = db.execute(
            text("""SELECT slot_start,start_from,start_before,timing_evidence,
           support_pending,balance_after_version FROM pt_sessions""")
        ).one()
        assert (
            recorded.start_from >= recorded.slot_start
            and recorded.start_before > recorded.start_from
        )
        assert recorded.support_pending is False and recorded.balance_after_version == 3
        assert {e["position"] for e in recorded.timing_evidence} == {"before", "after"}
        assert db.scalar(text("SELECT count(*) FROM audit_pt_session_events")) == 1
        assert db.scalar(text("SELECT count(*) FROM pt_session_payments")) == 1
        versions = db.execute(
            text("""SELECT kind,remaining,source_pt_session_id
            FROM pt_pass_balance_versions ORDER BY version""")
        ).all()
        assert [row.kind for row in versions] == ["issued", "adjust", "consume"]
        assert [int(row.remaining) for row in versions] == [5, 4, 3]
        assert str(versions[-1].source_pt_session_id) == receipt["id"]
        month = db.execute(text("SELECT status FROM settlement_months")).scalar_one()
        assert month == "UNFINALIZED"
    assert adjust(s, pass_id, adjustment_body(3, 1, "-1")).status_code == 200
    with s.db.engine.begin() as db:
        db.execute(text("UPDATE settlement_months SET status='FINALIZED'"))
    another = preview(
        t, {**command, "operation_id": str(uuid4()), "timing_choice": None}, existing=1
    )
    before = projected(s.db)
    assert post(t, another).json() == {"detail": "settlement_finalized"}
    assert projected(s.db) == before
    assert_revision_loss_guard(
        s.db, "0033_pt_session_registration.py", "PT_RECORDING_HISTORY_PRESENT"
    )


def test_past_support_training_does_not_restore_contact_or_create_normal_payment(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    other = target(t)
    staged = setup(t, session_count="5")
    p = issue(s, {**staged, "trainer_id": other.trainer})
    assert p.status_code == 200
    pass_id = p.json()["pass_record"]["id"]
    member = staged["member_id"]
    assert support(s, member, t.trainer, support_body()).status_code == 200
    activate_trainer(t)
    assert support(s, member, t.trainer, support_body(1, granted=False)).status_code == 200
    assert (
        t.recipient.get(
            "/api/v1/trainer/members/" + member, headers=headers(t.recipient)
        ).status_code
        == 404
    )
    command = preview(t, payload(t, pass_id, member, staged["issued_branch_id"]))
    result = post(t, command)
    assert result.status_code == 200 and result.json()["status"] == "recorded"
    assert (
        t.recipient.get(
            "/api/v1/trainer/members/" + member, headers=headers(t.recipient)
        ).status_code
        == 404
    )
    with s.db.session() as db:
        assert db.scalar(text("SELECT support_pending FROM pt_sessions")) is True
        assert db.scalar(text("SELECT count(*) FROM pt_session_payments")) == 0


def test_training_required_audit_failure_and_unknown_origin_leave_no_rows(
    trainer: TrainerScene,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    command = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    before = projected(s.db)
    append = Audit.append_training
    reached = []

    def reject(adapter: Audit, event: RecordedTraining) -> None:
        append(adapter, event)
        reached.append(True)
        raise Rejected(503, "audit_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Audit, "append_training", reject)
        assert post(t, command).status_code == 503
    assert reached == [True] and projected(s.db) == before
    tomorrow = command["day"]
    with s.db.session() as db:
        tomorrow = (
            (db.scalar(text("SELECT clock_timestamp()")).astimezone(SEOUL) + timedelta(days=1))
            .date()
            .isoformat()
        )
    assert post(t, {**command, "day": tomorrow}).json() == {"detail": "training_in_future"}
    with s.db.engine.begin() as connection:
        incomplete = uuid4()
        connection.execute(
            text("""INSERT INTO organization_branches(id,organization_id,code,name)
            SELECT :id,organization_id,'MISSING-HISTORY','가상 근거 없음'
            FROM iam_installation WHERE id=1"""),
            {"id": incomplete},
        )
    before = projected(s.db)
    failed = post(t, {**command, "timing_choice": None, "performed_branch": str(incomplete)})
    assert failed.status_code == 409 and failed.json() == {"detail": "history_unconfirmed"}
    assert projected(s.db) == before


def test_real_month_lock_prevents_registration_after_finalize(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    command = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    identity = headers(t.recipient)
    month = date.fromisoformat(command["day"]).replace(day=1)
    waiters: list[int] = []
    with s.db.engine.begin() as db:
        params = {"trainer": t.trainer, "m": month}
        db.execute(
            text("""INSERT INTO settlement_months
          SELECT organization_id,id,:m,'UNFINALIZED' FROM workforce_trainers WHERE id=:trainer"""),
            params,
        )
    before = projected(s.db)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with s.db.engine.begin() as finalize:
            holder = finalize.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(holder, int)
            finalize.execute(text("UPDATE settlement_months SET status='FINALIZED'"))
            capture = observe_waiter(s.db, waiters)
            try:
                pending = pool.submit(t.recipient.post, BASE, headers=identity, json=command)
                wait_for_owned_block(s.db, holder, waiters)
                assert not pending.done()
            finally:
                sa_event.remove(s.db.engine, "before_cursor_execute", capture)
        outcome = pending.result(timeout=10)
    assert outcome.status_code == 409 and outcome.json() == {"detail": "settlement_finalized"}
    assert {k: v for k, v in projected(s.db).items() if k != "settlement_months"} == {
        k: v for k, v in before.items() if k != "settlement_months"
    }


def test_last_pass_unit_is_consumed_by_only_one_training(
    trainer: TrainerScene,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    assert adjust(s, pass_id, adjustment_body(1, 1, "-4")).status_code == 200
    activate_trainer(t)
    first = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    second = preview(t, {**first, "operation_id": str(uuid4()), "timing_choice": None})
    identity = headers(t.recipient)
    written, release = Event(), Event()
    holders: list[int] = []
    waiters: list[int] = []
    append = Audit.append_training

    def pause(adapter: Audit, event: RecordedTraining) -> None:
        append(adapter, event)
        holders.append(adapter.s.execute(text("SELECT pg_backend_pid()")).scalar_one())
        written.set()
        assert release.wait(6)

    monkeypatch.setattr(Audit, "append_training", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        recording = pool.submit(t.recipient.post, BASE, headers=identity, json=first)
        capture = None
        try:
            assert written.wait(5)
            capture = observe_waiter(s.db, waiters)
            following = pool.submit(t.recipient.post, BASE, headers=identity, json=second)
            wait_for_owned_block(s.db, holders[0], waiters)
            assert not following.done()
        finally:
            if capture is not None:
                sa_event.remove(s.db.engine, "before_cursor_execute", capture)
            release.set()
        assert recording.result(timeout=10).status_code == 200
        blocked = following.result(timeout=10)
        assert (
            blocked.status_code == 200
            and blocked.json()["status"] == "separate_confirmation_required"
        )
        assert blocked.json()["existing_count"] == 1
    before = projected(s.db)
    confirmation = confirm_existing(t, second, 1)
    assert post(t, confirmation).status_code == 409
    assert projected(s.db) == before
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_sessions")) == 1
        assert (
            db.scalar(
                text("""SELECT b.remaining FROM pt_pass_balance_versions b
          JOIN pt_pass_balance_heads h ON (h.organization_id,h.pass_id,h.current_version)=
            (b.organization_id,b.pass_id,b.version)""")
            )
            == 0
        )


def test_same_slot_confirmations_bind_operation_and_latest_set_under_race(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    original = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    first = post(t, original)
    assert first.status_code == 200 and first.json()["status"] == "recorded"
    base = {**original, "operation_id": str(uuid4()), "timing_choice": None}
    before = projected(s.db)
    a = preview(t, base, existing=1)
    b = preview(t, {**base, "operation_id": str(uuid4())}, existing=1)
    foreign = confirm_existing(t, {**a, "separate_confirmation": b["separate_confirmation"]}, 1)
    assert foreign["separate_confirmation"] == a["separate_confirmation"]
    other_branch = {
        **base,
        "operation_id": str(uuid4()),
        "performed_branch": issued["issued_branch_id"],
    }
    assert post(t, other_branch).json()["status"] == "order_required"
    assert (
        post(t, {**other_branch, "separate_confirmation": a["separate_confirmation"]}).status_code
        == 409
    )
    for changed in ({"member_id": str(uuid4())}, {"day": "2020-01-01"}):
        assert post(t, {**base, **changed}).json().get("status") != "separate_confirmation_required"
    assert projected(s.db) == before

    with closing(TestClient(s.client.app, base_url=ORIGIN)) as second_device:
        assert t.signin(second_device).status_code == 204
        devices = (t.recipient, second_device)
        identities = [headers(device) for device in devices]
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [
                pool.submit(device.post, BASE, json=c, headers=h)
                for device, c, h in zip(devices, (a, b), identities, strict=True)
            ]
            results = [task.result(timeout=15) for task in pending]
    assert [r.status_code for r in results] == [200, 200]
    saved, waiting = sorted(
        zip((a, b), results, strict=True), key=lambda pair: pair[1].json()["status"]
    )
    assert saved[1].json()["status"] == "recorded"
    renewed = waiting[1].json()
    assert renewed["status"] == "separate_confirmation_required" and renewed["existing_count"] == 2
    assert renewed["confirmation"] != waiting[0]["separate_confirmation"]
    before = projected(s.db)
    assert post(t, waiting[0]).json() == renewed
    assert projected(s.db) == before
    assert (
        post(t, {**waiting[0], "separate_confirmation": renewed["confirmation"]}).json()["status"]
        == "recorded"
    )
    assert post(t, original).json() == first.json()
    assert post(t, saved[0]).json() == saved[1].json()
    with s.db.session() as db:
        rows = db.execute(
            text("""SELECT confirmed_prior_count,octet_length(confirmed_prior_digest)
            FROM pt_sessions ORDER BY confirmed_prior_count""")
        ).all()
        assert [tuple(row) for row in rows] == [(0, None), (1, 32), (2, 32)]
        assert db.scalar(text("SELECT count(*) FROM pt_session_payments")) == 3
        assert db.scalar(text("SELECT count(*) FROM audit_pt_session_events")) == 3
        assert (
            db.scalar(text("SELECT count(*) FROM pt_pass_balance_versions WHERE kind='consume'"))
            == 3
        )


def test_actual32_issued_adjusted_data_and_branch_origin_survive_reversible_upgrade(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    old_head = "0032_branch_operating_state"
    migrate(settings, "downgrade", old_head)
    archive = archive_backend(tmp_path, "1dcc8473d4928a7be2bd51330b77abaf2ebb6ae5")
    (archive / "seed-input.json").write_text(json.dumps({"password": password}))
    (archive / "seed-input.json").chmod(0o600)
    execute_original(
        archive,
        settings,
        """import json,os
os.environ['Y3_IAM_MODE']='password'
from pathlib import Path
from fastapi.testclient import TestClient
from tests.password_helpers import call,login_password
from tests.test_iam import ORIGIN,csrf
from tests.test_iam_trainer import TrainerScene
from tests.test_pt_pass_adjustment import adjust,body
from tests.test_pt_pass_expiration import created
from tests.test_workforce import Scene
from y3management.application import create_app
from y3management.config import load_settings
with TestClient(create_app(load_settings()),base_url=ORIGIN) as c:
 password=json.loads(Path('seed-input.json').read_text())['password']
 login_password(c,password)
 branch=call(c,'/admin/branches',csrf(c),{'code':'PT32','name':'가상 기존 지점'})
 assert branch.status_code==201
 s=Scene(c,c.app.state.database,branch.json()['id'])
 r=s.send(s.body())
 assert r.status_code==201
 t=TrainerScene(s,r.json()['trainer']['id'],c,password,'unused.test')
 pass_id,_,_=created(t,issued_source=True)
 assert adjust(s,pass_id,body(1,1,'-1')).status_code==200
""",
    )
    original, shape = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    migrated = projected(db)
    with db.session() as session:
        # Compare all 0032 columns and separately prove that no legacy debit points at a PT.
        migrated["pt_pass_balance_versions"] = session.execute(
            text("""SELECT md5(coalesce(string_agg(legacy_row,',' ORDER BY legacy_row),''))
              FROM (SELECT (to_jsonb(v)-'source_pt_session_id'-'source_cancellation_id')::text
                   AS legacy_row
                FROM pt_pass_balance_versions v) AS versions""")
        ).scalar_one()
        assert (
            session.scalar(
                text("""SELECT count(*) FROM pt_pass_balance_versions
              WHERE source_pt_session_id IS NOT NULL OR source_cancellation_id IS NOT NULL""")
            )
            == 0
        )
    assert {k for k, v in original.items() if k != "alembic_version" and migrated[k] != v} == set()
    migrate(settings, "downgrade", old_head)
    assert projected(db) == original and full_shape(db) == shape

    migrate(settings, "upgrade", "head")
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        login_password(client, password)
        created_branch = create_branch(client, "PT-NEW-ORIGIN")
    with db.session() as conn:
        at = conn.scalar(
            text("""SELECT happened_at FROM audit_events WHERE target_id=:b
          AND action='branch_create' AND after_state='OPERATING_AT_CREATION'"""),
            {"b": created_branch},
        )
        assert at is not None
    migrate(settings, "downgrade", old_head)
    migrate(settings, "upgrade", "head")
    with db.session() as conn:
        origin = Audit(conn).recording_branch_origin(
            conn.scalar(
                text("SELECT organization_id FROM organization_branches WHERE id=:b"),
                {"b": created_branch},
            ),
            UUID(created_branch),
        )
        assert origin is not None and origin.at == at and origin.value is True
        assert (
            conn.scalar(
                text("""SELECT count(*) FROM organization_branch_operating_origins
          WHERE branch_id=:b"""),
                {"b": created_branch},
            )
            == 0
        )


def test_close_uncommitted_operation_scopes_uuid_and_blocks_delayed_post(
    trainer: TrainerScene,
) -> None:
    t, s = trainer, trainer.base
    pass_id, issued, _ = created(t)
    activate_trainer(t)
    prepared = preview(t, payload(t, pass_id, issued["member_id"], s.branch))
    source = BASE + "/receipts/" + prepared["operation_id"]
    other = target(t)
    with closing(TestClient(s.client.app, base_url=ORIGIN)) as recipient:
        second = TrainerScene(s, other.trainer, recipient, t.password, "training.close.other")
        activate_trainer(second)
        foreign = recipient.post(source + "/close", headers=headers(recipient), json={})
        assert foreign.status_code == 200 and foreign.json() == {"status": "closed"}
        assert recipient.get(source, headers=headers(recipient)).status_code == 410
        assert t.recipient.get(source, headers=headers(t.recipient)).status_code == 404
        assert post(t, prepared).status_code == 200
        assert recipient.get(source, headers=headers(recipient)).status_code == 410
        repeated = recipient.post(source + "/close", headers=headers(recipient), json={})
        assert repeated.status_code == 200 and repeated.json() == {"status": "closed"}
        late = post(second, prepared)
        assert late.status_code == 410 and late.json() == {"detail": "operation_closed"}
        assert t.recipient.get(source, headers=headers(t.recipient)).status_code == 200

    unresolved = preview(
        t, {**prepared, "operation_id": str(uuid4()), "timing_choice": None}, existing=1
    )
    endpoint = BASE + "/receipts/" + unresolved["operation_id"]
    assert t.recipient.get(endpoint, headers=headers(t.recipient)).status_code == 404
    assert adjust(s, pass_id, adjustment_body(2, 1, "-4")).status_code == 200
    rejected = post(t, unresolved)
    assert rejected.status_code == 409
    before = projected(s.db)
    closed = t.recipient.post(endpoint + "/close", headers=headers(t.recipient), json={})
    assert closed.status_code == 200 and closed.json() == {"status": "closed"}
    assert t.recipient.get(endpoint, headers=headers(t.recipient)).status_code == 410
    preserve = {"pt_training_closed_operations", "iam_sessions"}
    assert {k: v for k, v in projected(s.db).items() if k not in preserve} == {
        k: v for k, v in before.items() if k not in preserve
    }
    assert adjust(s, pass_id, adjustment_body(3, 1, "1")).status_code == 200
    blocked = post(t, unresolved)
    assert blocked.status_code == 410 and blocked.json() == {"detail": "operation_closed"}
    with s.db.session() as db:
        assert db.scalar(text("SELECT count(*) FROM pt_sessions")) == 1
