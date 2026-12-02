# ruff: noqa: F811
"""Actual27 rows/shape and immutable assignment causal history through exact28."""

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
from tests.test_pt_pass_assignment import assign, body, receipt, target
from tests.test_pt_pass_expiration import created
from tests.test_workforce import scene  # noqa: F401
from y3management.application import create_app

pytestmark = pytest.mark.postgres
PARENT = "b53f89173e7de2bcaba2cd7505ba6242b0fb5e13"


def test_actual27_rows_history_shape_and_lossless28_inverse(
    password_app: Any, tmp_path: Path
) -> None:
    settings, db, password = password_app
    migrate(settings, "downgrade", "0027_pt_pass_adjustment")
    with (
        pytest.raises(ValueError, match="APPLICATION_STARTUP_FAILED"),
        TestClient(create_app(settings)),
    ):
        pytest.fail("Current29 accepted27")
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
from tests.test_pt_pass_adjustment import adjust,body as delta
from y3management.application import create_app
from y3management.config import load_settings
from y3management.database import Database
cfg=load_settings();db=Database(cfg)
with TestClient(create_app(cfg,database=db),base_url=ORIGIN) as c:
 login_password(c,json.loads(Path('seed-input.json').read_text())['password'])
 b=call(c,'/admin/branches',csrf(c),{'code':'OLD27','name':'가상 원27'}).json()['id']
 s=Scene(c,db,b);trainer=s.send(s.body()).json()['trainer']['id']
 t=TrainerScene(s,trainer,c,'unused','unused');ident,_,_=created(t)
 assert change(s,ident,body(1)).status_code==200
 assert adjust(s,ident,delta(1,2,'9223372036854775808')).status_code==200
 assert not adjust(s,ident,delta(2,2,'0')).json()['changed']
 assert change(s,ident,body(2,False)).status_code==200
 assert not change(s,ident,body(3,False)).json()['changed']
 t.active(False)
""",
    )
    before, shape27 = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert all(after[k] == v for k, v in before.items() if k != "alembic_version")
    for previous, current in zip(shape27, full_shape(db), strict=True):
        assert isinstance(previous, list) and isinstance(current, list)
        assert set(previous) <= set(current)
    with db.session() as s:
        assert s.scalar(
            text("""SELECT bool_and(v.version=1 AND v.kind='issued' AND
          v.trainer_id=p.trainer_id AND v.target_trainer_version=p.trainer_version AND
          v.recorded_at=p.issued_at AND h.current_version=1)
          FROM pt_pass_assignment_versions v JOIN pt_passes p ON p.id=v.pass_id
          JOIN pt_pass_assignment_heads h ON h.pass_id=p.id""")
        )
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
    migrate(settings, "downgrade", "0027_pt_pass_adjustment")
    assert projected(db) == before and full_shape(db) == shape27
    migrate(settings, "upgrade", "head")


@pytest.mark.parametrize("changed", [False, True])
def test_assignment_or_noop_receipt_blocks_lossy_inverse(
    trainer: TrainerScene, changed: bool
) -> None:
    s = trainer.base
    ident, issued, _ = created(trainer)
    new = target(trainer) if changed else trainer
    assert assign(s, issued["member_id"], ident, body(new.trainer)).status_code == 200
    before, shape28 = projected(s.db), full_shape(s.db)
    assert_revision_loss_guard(
        s.db, "0028_pt_pass_assignment.py", "PASS_ASSIGNMENT_HISTORY_PRESENT"
    )
    assert projected(s.db) == before and full_shape(s.db) == shape28


def test_assignment_immutable_old_receipt_and_typed_core_before_null_guards(
    trainer: TrainerScene,
) -> None:
    s = trainer.base
    ident, issued, _ = created(trainer)
    new = target(trainer)
    c = body(new.trainer)
    first = assign(s, issued["member_id"], ident, c)
    assert first.status_code == 200
    assert (
        assign(s, issued["member_id"], ident, body(trainer.trainer, assigned=2)).status_code == 200
    )
    old = receipt(s, c["operation_id"]).json()
    assert old["committed_assignment"] == first.json()["committed_assignment"]
    assert old["committed_assignment"]["trainer_id"] == new.trainer
    assert old["current_assignment"]["trainer_id"] == trainer.trainer
    assert set(old["committed_assignment"]) == {
        "pass_id",
        "member_id",
        "trainer_id",
        "version",
        "recorded_at",
    }
    before = projected(s.db)
    for damage in [
        "audit_target",
        "audit_before",
        "audit_actor_alias",
        "null_before",
        "source_core",
        "member_home",
    ]:
        with pytest.raises(IntegrityError), s.db.engine.begin() as db:
            if damage == "audit_target":
                db.execute(
                    text("UPDATE audit_pass_assignment_events SET target_trainer_version=99")
                )
            elif damage == "audit_before":
                db.execute(text("UPDATE audit_pass_assignment_events SET before_version=99"))
            elif damage == "audit_actor_alias":
                db.execute(
                    text("UPDATE audit_pass_assignment_events SET actor_branch=:b"),
                    {"b": UUID(int=0)},
                )
            elif damage == "null_before":
                db.execute(
                    text(
                        "UPDATE pt_pass_assignment_versions SET before_version=NULL WHERE version=2"
                    )
                )
            elif damage == "source_core":
                db.execute(
                    text(
                        "UPDATE pt_pass_assignment_versions SET "
                        "target_trainer_version=99 WHERE version=2"
                    )
                )
            else:
                db.execute(
                    text("UPDATE pt_pass_assignment_operations SET management_home=:b"),
                    {"b": UUID(int=0)},
                )
            db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert projected(s.db) == before
