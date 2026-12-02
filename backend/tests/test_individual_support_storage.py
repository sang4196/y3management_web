# ruff: noqa: F811
"""Actual28 data/constraints and support pair history/typed commitment loss guards."""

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
from tests.password_helpers import password_app  # noqa:F401
from tests.test_iam_trainer import TrainerScene, trainer  # noqa:F401
from tests.test_individual_support import body, change
from tests.test_password_transition import migrate
from tests.test_pt_pass_expiration import created
from tests.test_workforce import scene  # noqa:F401
from y3management.application import create_app

pytestmark = pytest.mark.postgres
PARENT = "386b39f8303cf920faa963bcf74ac90b11b813ce"


def test_actual28_rows_assignment_state_balance_history_shape_and_lossless29_inverse(
    password_app: Any, tmp_path: Path
) -> None:
    settings, db, password = password_app
    migrate(settings, "downgrade", "0028_pt_pass_assignment")
    with (
        pytest.raises(ValueError, match="APPLICATION_STARTUP_FAILED"),
        TestClient(create_app(settings)),
    ):
        pytest.fail("Current29 accepted28")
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
from tests.test_pt_pass_assignment import target,assign,body as assignment
from y3management.application import create_app
from y3management.config import load_settings
from y3management.database import Database
cfg=load_settings();db=Database(cfg)
with TestClient(create_app(cfg,database=db),base_url=ORIGIN) as c:
 login_password(c,json.loads(Path('seed-input.json').read_text())['password'])
 b=call(c,'/admin/branches',csrf(c),{'code':'OLD28','name':'가상 원28'}).json()['id']
 s=Scene(c,db,b);trainer=s.send(s.body()).json()['trainer']['id']
 t=TrainerScene(s,trainer,c,'unused','unused');ident,issued,_=created(t)
 assert change(s,ident,body(1)).status_code==200
 assert adjust(s,ident,delta(1,2,'9223372036854775808')).status_code==200
 assert not adjust(s,ident,delta(2,2,'0')).json()['changed']
 assert change(s,ident,body(2,False)).status_code==200
 new=target(t);assert assign(s,issued['member_id'],ident,assignment(new.trainer)).status_code==200
 assert not assign(s,issued['member_id'],ident,assignment(new.trainer,assigned=2)).json()['changed']
""",
    )
    before, shape28 = projected(db), full_shape(db)
    migrate(settings, "upgrade", "head")
    after = projected(db)
    assert all(after[k] == v for k, v in before.items() if k != "alembic_version")
    for previous, current in zip(shape28, full_shape(db), strict=True):
        assert isinstance(previous, list) and isinstance(current, list)
        assert set(previous) <= set(current)
    with db.session() as s:
        assert s.scalar(text("SELECT count(*) FROM pt_member_support_heads")) == 0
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
    migrate(settings, "downgrade", "0028_pt_pass_assignment")
    assert projected(db) == before and full_shape(db) == shape28
    migrate(settings, "upgrade", "head")


@pytest.mark.parametrize("mode", ["grant", "release", "noop"])
def test_support_persisted_pair_or_receipt_blocks_lossy_inverse(
    trainer: TrainerScene, mode: str
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    member = issued["member_id"]
    assert change(s, member, t.trainer, body()).status_code == 200
    if mode != "grant":
        assert change(s, member, t.trainer, body(1, granted=mode == "noop")).status_code == 200
    before, shape29 = projected(s.db), full_shape(s.db)
    assert_revision_loss_guard(
        s.db, "0029_individual_support.py", "INDIVIDUAL_SUPPORT_HISTORY_PRESENT"
    )
    assert projected(s.db) == before and full_shape(s.db) == shape29


def test_support_core_before_nullable_actor_alias_and_final_clock_tampering_rejected(
    trainer: TrainerScene,
) -> None:
    t = trainer
    s = t.base
    _, issued, _ = created(t)
    member = issued["member_id"]
    assert change(s, member, t.trainer, body()).status_code == 200
    assert change(s, member, t.trainer, body(1, granted=False)).status_code == 200
    before = projected(s.db)
    for damage in [
        "baseline",
        "before_null",
        "source_core",
        "audit_before",
        "actor_alias",
        "audit_clock",
    ]:
        with pytest.raises(IntegrityError), s.db.engine.begin() as db:
            if damage == "baseline":
                db.execute(
                    text("UPDATE pt_member_support_versions SET granted=true WHERE version=0")
                )
            elif damage == "before_null":
                db.execute(
                    text(
                        "UPDATE pt_member_support_versions SET before_version=NULL WHERE version=1"
                    )
                )
            elif damage == "source_core":
                db.execute(
                    text(
                        "UPDATE pt_member_support_versions SET recorded_at=recorded_at+interval '1"
                        " second' WHERE version=1"
                    )
                )
            elif damage == "audit_before":
                db.execute(
                    text(
                        "UPDATE audit_member_support_events SET before_granted=true WHERE "
                        "after_version=1"
                    )
                )
            elif damage == "actor_alias":
                db.execute(
                    text("UPDATE audit_member_support_events SET actor_branch=:b"),
                    {"b": UUID(int=0)},
                )
            else:
                db.execute(
                    text(
                        "UPDATE audit_member_support_events SET recorded_at=recorded_at+interval "
                        "'1 second'"
                    )
                )
            db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert projected(s.db) == before
