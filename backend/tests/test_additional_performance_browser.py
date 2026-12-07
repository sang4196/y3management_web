"""Short additional performance profile of the existing trusted browser runner."""

from pathlib import Path

import pytest

from tests.test_iam_browser import run_browser
from y3management.config import Settings
from y3management.database import Database

pytestmark = pytest.mark.postgres


def test_additional_performance_native(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, _, password = password_app
    run_browser(settings, password, tmp_path, additional_performance=True)
