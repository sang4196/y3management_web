"""Independent trusted HTTPS browser profile for representative contact edits."""

from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_iam_browser import run_browser
from y3management.config import Settings
from y3management.database import Database

pytestmark = pytest.mark.postgres


def test_branch_contact_native(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, db, password = password_app
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO organization_branches(id,organization_id,code,name,active) "
                "SELECT :id,organization_id,'CONTACT-OFF',:name,false "
                "FROM iam_installation WHERE id=1"
            ),
            {"id": uuid4(), "name": "가상 운영 중단 지점"},
        )
    run_browser(settings, password, tmp_path, branch_contact=True)
