# ruff: noqa: F811
"""Actual26 history preservation and exact large numeric/digest/receipt causal proofs."""

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.historical_backend import archive_backend, execute_original
from tests.membership_seed import assert_revision_loss_guard, full_shape, projected
from tests.password_helpers import password_app  # noqa: F401
from tests.test_iam_trainer import TrainerScene, trainer  # noqa: F401
from tests.test_password_transition import migrate
from tests.test_pt_pass_adjustment import adjust, body
from tests.test_pt_pass_expiration import (
    body as state_body,
)
from tests.test_pt_pass_expiration import (
    change as expire,
)
from tests.test_pt_pass_expiration import (
    created,
)
from tests.test_pt_pass_expiration import (
    receipt as state_receipt,
)
from tests.test_workforce import scene  # noqa: F401
from y3management.application import create_app

pytestmark = pytest.mark.postgres
PARENT = "6ff07ecd4e4af0891cb97abe9085a200aaf18aa3"
SNAPSHOT_TABLES = {"pt_pass_state_versions", "pt_pass_state_operations", "audit_pass_state_events"}


def legacy_rows(db: Any, tables: list[str]) -> dict[str, str]:
    with db.session() as s:
        result = {}
        for table in tables:
            row = (
                "to_jsonb(t)-ARRAY['remaining_snapshot','balance_version','remaining_hash']"
                if table in SNAPSHOT_TABLES
                else "to_jsonb(t)"
            )
            result[table] = s.scalar(
                text(
                    "SELECT md5(COALESCE(string_agg(("
                    + row
                    + ")::text,',' ORDER BY ("
                    + row
                    + ")::text),'')) FROM "
                    + table
                    + " t"
                )
            )
        return result


def test_actual26_state_history_backfill_and_lossless27_inverse(
    password_app: Any, tmp_path: Path
) -> None:
    settings, db, password = password_app
    migrate(settings, "downgrade", "0026_pt_pass_expiration")
    with (
        pytest.raises(ValueError, match="APPLICATION_STARTUP_FAILED"),
        TestClient(create_app(settings)),
    ):
        pytest.fail("Current27 accepted26")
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
from tests.test_workforce import Scene
from tests.test_iam_trainer import TrainerScene
from tests.test_pt_pass_expiration import created,body,change
from y3management.application import create_app
from y3management.config import load_settings
from y3management.database import Database
cfg=load_settings();db=Database(cfg)
with TestClient(create_app(cfg,database=db),base_url=ORIGIN) as c:
 login_password(c,json.loads(Path('seed-input.json').read_text())['password'])
 b=call(c,'/admin/branches',csrf(c),{'code':'OLD26','name':'가상 원26'}).json()['id']
 s=Scene(c,db,b);trainer=s.send(s.body()).json()['trainer']['id']
 t=TrainerScene(s,trainer,c,'unused','unused');ident,_,_=created(t)
 assert change(s,ident,body(1)).status_code==200
 assert change(s,ident,body(2,False)).status_code==200
 assert not change(s,ident,body(3,False)).json()['changed']
""",
    )
    before, shape26 = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = legacy_rows(db, list(before))
    assert all(after[k] == v for k, v in before.items() if k != "alembic_version")
    for old_part, new_part in zip(shape26, full_shape(db), strict=True):
        assert isinstance(old_part, list) and isinstance(new_part, list)
        assert set(old_part) <= set(new_part)
    with db.session() as s:
        assert (
            s.scalar(
                text(
                    "SELECT count(*) FROM pt_pass_state_operations WHERE "
                    "remaining_snapshot=5 AND balance_version=1"
                )
            )
            == 3
        )
        assert s.scalar(text("SELECT count(*) FROM pt_pass_balance_versions")) == 1
    execute_original(
        old,
        settings,
        """import os
os.environ['Y3_IAM_MODE']='password'
from fastapi.testclient import TestClient
from y3management.application import create_app
from y3management.config import load_settings
try:
 with TestClient(create_app(load_settings())): started=True
except ValueError as e:
 assert str(e)=='APPLICATION_STARTUP_FAILED';started=False
assert not started
""",
    )
    migrate(settings, "downgrade", "0026_pt_pass_expiration")
    assert projected(db) == before and full_shape(db) == shape26
    migrate(settings, "upgrade", "head")


def test_large_numeric_canonical_hash_and_immutable_expiration_snapshot(
    trainer: TrainerScene,
) -> None:
    s = trainer.base
    ident, _, _ = created(trainer)
    delta = "1" + "0" * 5000
    expected = "1" + "0" * 4999 + "5"
    command = body(1, 1, delta)
    r = adjust(s, ident, command)
    assert r.status_code == 200 and r.json()["committed_balance"]["remaining_sessions"] == expected
    with s.db.session() as db:
        assert db.scalar(
            text(
                "SELECT bool_and(remaining=trunc(remaining) AND "
                "remaining_hash=sha256(convert_to(trunc(remaining)::text,'UTF8')))"
                " FROM pt_pass_balance_versions"
            )
        )
    state_command = state_body(1)
    r = expire(s, ident, state_command)
    assert r.status_code == 200
    assert r.json()["committed_state"]["remaining_sessions"] == expected
    assert (
        adjust(s, ident, body(2, 2, "-" + expected)).json()["current_state"]["remaining_sessions"]
        == "0"
    )
    assert (
        state_receipt(s, state_command["operation_id"]).json()["committed_state"][
            "remaining_sessions"
        ]
        == expected
    )
    assert (
        state_receipt(s, state_command["operation_id"]).json()["current_state"][
            "remaining_sessions"
        ]
        == "0"
    )
    before = projected(s.db)
    # Equivalent numeric scale uses the same canonical commitment, without a wide numeric index.
    with s.db.engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(
                text("UPDATE pt_pass_balance_versions SET remaining=remaining+0.00 WHERE version=2")
            )
            conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        finally:
            tx.rollback()
    for damage in ["numeric", "digest", "audit", "state_audit", "state_version", "actor_alias"]:
        with pytest.raises(IntegrityError):
            with s.db.engine.begin() as db:
                if damage == "numeric":
                    db.execute(
                        text(
                            "UPDATE pt_pass_balance_versions SET "
                            "remaining=remaining+1 WHERE version=2"
                        )
                    )
                elif damage == "digest":
                    db.execute(
                        text(
                            "UPDATE pt_pass_balance_versions SET "
                            "remaining_hash=decode(repeat('00',32),'hex') WHERE"
                            " version=2"
                        )
                    )
                elif damage == "audit":
                    db.execute(
                        text(
                            "UPDATE audit_pass_adjustment_events SET "
                            "delta=delta+1,after_remaining=after_remaining+1,delta_hash=sha256(convert_to(trunc(delta+1)::text,'UTF8')),after_hash=sha256(convert_to(trunc(after_remaining+1)::text,'UTF8'))"
                            " WHERE operation_id=:i"
                        ),
                        {"i": command["operation_id"]},
                    )
                elif damage == "state_audit":
                    db.execute(
                        text(
                            "UPDATE audit_pass_state_events SET "
                            "remaining_snapshot=0,remaining_hash=sha256(convert_to('0','UTF8'))"
                        )
                    )
                elif damage == "state_version":
                    db.execute(
                        text(
                            "UPDATE pt_pass_state_versions SET "
                            "remaining_snapshot=0,remaining_hash=sha256(convert_to('0','UTF8')),balance_version=3"
                            " WHERE version=2"
                        )
                    )
                else:
                    db.execute(
                        text("UPDATE audit_pass_adjustment_events SET actor_branch=:b"),
                        {"b": UUID(int=0)},
                    )
                db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert projected(s.db) == before


@pytest.mark.parametrize("delta", ["1", "0"])
def test_adjustment_or_zero_receipt_blocks_lossy_inverse(trainer: TrainerScene, delta: str) -> None:
    s = trainer.base
    ident, _, _ = created(trainer)
    assert adjust(s, ident, body(1, 1, delta)).status_code == 200
    before, shape27 = projected(s.db), full_shape(s.db)
    assert_revision_loss_guard(
        s.db, "0027_pt_pass_adjustment.py", "PASS_ADJUSTMENT_HISTORY_PRESENT"
    )
    assert projected(s.db) == before and full_shape(s.db) == shape27
