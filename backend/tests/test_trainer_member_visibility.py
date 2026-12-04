# ruff: noqa: F811
"""Trainer Member visibility through current role, relationship, and Member state."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy import text

from tests.password_helpers import PrivateResponse, login_password, password_app  # noqa: F401
from tests.test_iam_trainer import TrainerScene, source, trainer  # noqa: F401
from tests.test_iam_trainer_roles import body as role_body
from tests.test_iam_trainer_roles import change as role_change
from tests.test_iam_trainer_roles_security import link
from tests.test_individual_support import body as support_body
from tests.test_individual_support import change as support
from tests.test_membership import body as member_body
from tests.test_membership import headers
from tests.test_membership import send as member_send
from tests.test_pt_pass_adjustment import adjust
from tests.test_pt_pass_adjustment import body as adjustment_body
from tests.test_pt_pass_assignment import assign, target
from tests.test_pt_pass_assignment import body as assignment_body
from tests.test_pt_pass_expiration import body as expiration_body
from tests.test_pt_pass_expiration import change as expire
from tests.test_pt_pass_expiration import created
from tests.test_pt_pass_issuance import issue
from tests.test_workforce import Scene, scene  # noqa: F401
from tests.test_workforce_integrity import branch_actor, observe_waiter, wait_for_owned_block
from y3management.config import Settings
from y3management.database import Database
from y3management.membership.infrastructure import Repository
from y3management.membership.public import TrainerMemberPage

pytestmark = pytest.mark.postgres
BASE = "/api/v1/trainer/members"


def member(s: Scene, name: str, phone: str) -> str:
    result = member_send(s, member_body(s, name=name, phone=phone))
    assert result.status_code == 200
    return str(result.json()["current_member"]["id"])


def matching(client: TestClient, query: str, **filters: object) -> PrivateResponse:
    return PrivateResponse(
        client.post(BASE + "/search", headers=headers(client), json={"query": query, **filters})
    )


def panel(client: TestClient, member_id: str) -> PrivateResponse:
    return PrivateResponse(client.get(BASE + "/" + member_id, headers=headers(client)))


def test_current_trainer_members_filters_and_reactivation(trainer: TrainerScene) -> None:
    t, s = trainer, trainer.base
    owned_pass, issued, _ = created(t)
    owned = str(issued["member_id"])
    supported = member(s, "가상 개별 지원", "010-2000-0001")
    mixed = member(s, "가상 여러 이용권", "010-2000-0002")
    unrelated = member(s, "가상 무관", "010-2000-0001")
    second = target(t)
    assert support(s, owned, t.trainer, support_body()).status_code == 200
    assert support(s, supported, t.trainer, support_body()).status_code == 200
    assert expire(s, owned_pass, expiration_body(1)).status_code == 200
    owned_mixed = issue(s, {**issued, "operation_id": str(uuid4()), "member_id": mixed})
    assert owned_mixed.status_code == 200
    mixed_pass = owned_mixed.json()["pass_record"]["id"]
    assert adjust(s, mixed_pass, adjustment_body(1, 1, "-5")).status_code == 200
    assert (
        issue(
            s,
            {
                **issued,
                "operation_id": str(uuid4()),
                "member_id": mixed,
                "trainer_id": second.trainer,
            },
        ).status_code
        == 200
    )

    assert t.complete(source(t.issue())).status_code == 204
    assert t.signin().status_code == 204
    client = t.recipient
    before = client.get(BASE, headers=headers(client))
    assert before.status_code == 200 and before.headers["Cache-Control"] == "no-store"
    assert before.json()["total"] == 3
    assert {row["id"] for row in before.json()["items"]} == {owned, supported, mixed}
    assert all(set(row) == {"id", "name", "phone"} for row in before.json()["items"])
    page = client.get(BASE + "?offset=1&limit=1", headers=headers(client))
    assert page.json() == {"items": before.json()["items"][1:2], "total": 3}
    positive = client.get(BASE + "?exclude_zero=true", headers=headers(client))
    assert {row["id"] for row in positive.json()["items"]} == {owned, mixed}
    assert positive.json()["total"] == 2
    name_result = matching(client, "개별 지원")
    assert (
        name_result.status_code == 200
        and name_result.response.headers["Cache-Control"] == "no-store"
    )
    assert name_result.json() == {
        "total": 1,
        "items": [{"id": supported, "name": "가상 개별 지원", "phone": "01020000001"}],
    }
    assert matching(client, "+82 10-2000-0001").json() == name_result.json()
    assert matching(client, "%").json() == {"total": 0, "items": []}
    assert matching(client, "개별 지원", exclude_zero=True).json() == {"total": 0, "items": []}
    assert panel(client, supported).json() == name_result.json()["items"][0]
    hidden = panel(client, unrelated)
    assert hidden.status_code == 404 and hidden.json() == {"detail": "not_found"}

    forbidden = s.client.get(BASE, headers=headers(s.client))
    assert forbidden.status_code == 403
    forged_search = client.post(
        BASE + "/search", headers=headers(client), json={"query": ["비공개"]}
    )
    assert forged_search.status_code == 422
    assert forged_search.headers["Cache-Control"] == "no-store"
    assert forged_search.json() == {"detail": "invalid_request"}
    identity = headers(client)
    identity["X-CSRF-Token"] = "invalid"
    assert (
        client.post(BASE + "/search", headers=identity, json={"query": "가상"}).status_code == 403
    )
    assert client.get(BASE + "?query=invalid", headers=headers(client)).status_code == 422

    closed = s.client.post(
        "/api/v1/admin/branches/" + s.branch + "/state",
        headers=headers(s.client),
        json={"expected_version": "1", "active": False},
    )
    assert closed.status_code == 200
    assert client.get(BASE, headers=headers(client)).json() == before.json()

    inactive = member_send(
        s,
        {"operation_id": str(uuid4()), "expected_member_version": 1},
        f"/{supported}/deactivate",
    )
    assert inactive.status_code == 200
    assert panel(client, supported).status_code == 404
    assert matching(client, "01020000001").json() == {"total": 0, "items": []}
    visible = client.get(BASE, headers=headers(client)).json()
    assert {row["id"] for row in visible["items"]} == {owned, mixed}
    assert visible["total"] == 2
    assert (
        s.client.get("/api/v1/admin/members/" + supported, headers=headers(s.client)).status_code
        == 200
    )
    resumed = member_send(
        s,
        {"operation_id": str(uuid4()), "expected_member_version": 2},
        f"/{supported}/reactivate",
    )
    assert resumed.status_code == 200
    assert panel(client, supported).status_code == 200
    assert (
        support(s, supported, t.trainer, support_body(1, member=3, granted=False)).status_code
        == 200
    )
    assert panel(client, supported).status_code == 404
    assert assign(s, owned, owned_pass, assignment_body(second.trainer)).status_code == 200
    assert panel(client, owned).status_code == 200  # the other current relation still authorizes it
    assert support(s, owned, t.trainer, support_body(1, granted=False)).status_code == 200
    assert panel(client, owned).status_code == 404
    assert panel(client, mixed).status_code == 200


def test_manager_trainer_roles_are_independent(
    trainer: TrainerScene, password_app: tuple[Settings, Database, str]
) -> None:
    t, s, password = trainer, trainer.base, password_app[2]
    allowed = member(s, "가상 담당", "010-2000-0003")
    distant = member(s, "가상 관리 회원", "010-2000-0004")
    assert support(s, allowed, t.trainer, support_body()).status_code == 200
    with closing(branch_actor(s, password)) as admin:
        ident = admin.get("/api/v1/auth/me").json()["account_id"]
        assert role_change(t, link(t, ident, "workforce.branch")).status_code == 200
        login_password(admin, password, "workforce.branch")
        assert admin.get("/account").status_code == 200
        assert 'id="trainer-members-link"' in admin.get("/account").text
        assert panel(admin, allowed).status_code == 200
        assert panel(admin, distant).status_code == 404
        manager = "/api/v1/admin/members/" + distant
        assert admin.get(manager, headers=headers(admin)).status_code == 200
        assert role_change(t, role_body(t, False)).status_code == 200
        assert admin.get(BASE, headers={"X-Y3-Expected-Actor": ident}).status_code == 401
        login_password(admin, password, "workforce.branch")
        assert admin.get(BASE, headers=headers(admin)).status_code == 403
        assert 'id="trainer-members-link"' not in admin.get("/account").text
        assert admin.get(manager, headers=headers(admin)).status_code == 200


def test_member_deactivation_serializes_with_trainer_visibility(
    trainer: TrainerScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, s = trainer, trainer.base
    allowed = member(s, "가상 동시 조회", "010-2000-0005")
    assert support(s, allowed, t.trainer, support_body()).status_code == 200
    assert t.complete(source(t.issue())).status_code == 204
    assert t.signin().status_code == 204
    identity = headers(t.recipient)
    manager = headers(s.client)
    read, release = Event(), Event()
    holders: list[int] = []
    waiters: list[int] = []
    list_members = Repository.trainer_members

    def pause(
        repo: Repository,
        org: UUID,
        ids: tuple[UUID, ...],
        query: str | None,
        offset: int,
        limit: int,
    ) -> TrainerMemberPage:
        page = list_members(repo, org, ids, query, offset, limit)
        if not read.is_set():
            holders.append(repo.s.execute(text("SELECT pg_backend_pid()")).scalar_one())
            read.set()
            assert release.wait(6)
        return page

    monkeypatch.setattr(Repository, "trainer_members", pause)
    endpoint = "/api/v1/admin/members/" + allowed + "/deactivate"
    payload = {"operation_id": str(uuid4()), "expected_member_version": 1}
    with ThreadPoolExecutor(max_workers=2) as pool:
        listing = pool.submit(t.recipient.get, BASE, headers=identity)
        capture = None
        try:
            assert read.wait(5)
            capture = observe_waiter(s.db, waiters)
            disabling = pool.submit(s.client.post, endpoint, headers=manager, json=payload)
            wait_for_owned_block(s.db, holders[0], waiters)
            assert not disabling.done()
        finally:
            if capture is not None:
                sa_event.remove(s.db.engine, "before_cursor_execute", capture)
            release.set()
        assert listing.result(timeout=10).json()["items"][0]["id"] == allowed
        assert disabling.result(timeout=10).status_code == 200
    assert t.recipient.get(BASE, headers=identity).json() == {"total": 0, "items": []}
    assert panel(t.recipient, allowed).status_code == 404
