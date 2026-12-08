"""Short trusted HTTPS profile with real paid classes in the isolated database."""

import secrets
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.password_helpers import call, login_password
from tests.test_iam import ORIGIN, csrf
from tests.test_iam_browser import run_browser
from tests.test_iam_trainer import TrainerScene
from tests.test_membership import body as member_body
from tests.test_membership import send as member_send
from tests.test_monthly_settlement_review import monthly_base
from tests.test_performance_corrections import action, change, initial
from tests.test_pt_catalog import body as product_body
from tests.test_pt_catalog import send as product_send
from tests.test_pt_pass_issuance import issue, setup
from tests.test_pt_session_registration import activate_trainer, payload, post, preview
from tests.test_workforce import Scene
from y3management.application import create_app
from y3management.config import Settings
from y3management.database import Database

pytestmark = pytest.mark.postgres


def test_monthly_settlement_native(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    with TestClient(create_app(settings, database=db), base_url=ORIGIN) as c:
        login_password(c, password)
        made = call(c, "/admin/branches", csrf(c), {"code": "HOME", "name": "가상 지점"})
        assert made.status_code == 201
        s = Scene(c, db, made.json()["id"])
        person = s.send(
            {**s.body(), "name": "X" * 200, "rate_percent": 50, "fixed_amount_won": "12001"}
        )
        assert person.status_code == 201
        with closing(TestClient(c.app, base_url=ORIGIN)) as tr:
            t = TrainerScene(
                s, person.json()["trainer"]["id"], tr, secrets.token_urlsafe(24), "browser.review"
            )
            rate_issue = setup(t, price_won="120001", session_count="5")
            rate_pass = issue(s, rate_issue).json()["pass_record"]["id"]
            member = member_send(s, member_body(s, name="가상 정액 회원")).json()[
                "committed_member"
            ]
            fixed = product_send(
                s,
                product_body(name="가상 정액 상품", payment_type="FIXED_AMOUNT", session_count="3"),
            ).json()["committed_product"]
            fixed_issue = {
                **rate_issue,
                "operation_id": str(uuid4()),
                "member_id": member["id"],
                "expected_member_version": member["version"],
                "product_id": fixed["id"],
                "expected_product_version": fixed["version"],
            }
            fixed_pass = issue(s, fixed_issue).json()["pass_record"]["id"]
            activate_trainer(t)

            def record(pass_id: str, member_id: str, branch: str) -> tuple[str, str]:
                cmd = payload(t, pass_id, member_id, branch)
                assert post(t, preview(t, cmd)).json()["status"] == "recorded"
                return cmd["operation_id"], cmd["day"][:7]

            rate, m = record(rate_pass, rate_issue["member_id"], s.branch)
            support, _ = record(rate_pass, rate_issue["member_id"], rate_issue["issued_branch_id"])
            fixed_id, _ = record(fixed_pass, member["id"], s.branch)
            monthly_base(c, t.trainer, m, "2500000")
            other = initial(t)
            assert (
                action(
                    c,
                    t.trainer,
                    change(
                        "edit",
                        source_id=other["id"],
                        expected_version=0,
                        reason="가상 실제 지급",
                        description="가상 회원 유지",
                        amount_won="274999",
                    ),
                ).status_code
                == 200
            )
            identifiers = {
                "trainer": t.trainer,
                "month": m,
                "rate": rate,
                "fixed": fixed_id,
                "support": support,
                "member": member["id"],
            }
    run_browser(settings, password, tmp_path, settlement_review=identifiers)
