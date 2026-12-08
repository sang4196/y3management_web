"""Real trusted HTTPS browser acceptance; no certificate bypass or global trust writes."""

import hashlib
import json
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from tests.browser_result import load_required, validate_browser_report
from tests.conftest import _qa_write, qa_register_process, qa_root, qa_stop_process
from tests.test_iam import child_env
from y3management.config import Settings
from y3management.database import Database

pytestmark = pytest.mark.postgres


def test_actual_https_browser(password_app: tuple[Settings, Database, str], tmp_path: Path) -> None:
    settings, _, password = password_app
    run_browser(settings, password, tmp_path)


def test_actual_https_password_management_browser(
    password_app: tuple[Settings, Database, str], tmp_path: Path
) -> None:
    settings, _, password = password_app
    run_browser(settings, password, tmp_path, management=True)


def run_browser(
    settings: Settings,
    password: str,
    tmp_path: Path,
    *,
    management: bool = False,
    emergency_db: Database | None = None,
    handoff_db: Database | None = None,
    workforce: bool = False,
    base_schedule: bool = False,
    base_races: bool = False,
    catalog: bool = False,
    membership: bool = False,
    membership_races: bool = False,
    membership_scope: bool = False,
    membership_home: bool = False,
    pass_issuance: bool = False,
    pass_expiration: bool = False,
    pass_adjustment: bool = False,
    pass_assignment: bool = False,
    individual_support: bool = False,
    additional_performance: bool = False,
    settlement_review: dict[str, str] | None = None,
    branch_name: bool = False,
    branch_contact: bool = False,
    trainer: bool = False,
    trainer_roles: bool = False,
) -> None:
    short_profile = (
        "settlement-review"
        if settlement_review is not None
        else "additional-performance"
        if additional_performance
        else None
    )
    root = tmp_path / "https-browser"
    root.mkdir(mode=0o700)
    if management:
        for name in (
            "management.cjs",
            "management-checks.json",
            "reset.cjs",
            "reset-checks.json",
            "master-management.cjs",
            "master-management-checks.json",
        ):
            shutil.copyfile(Path(__file__).parent / "browser" / name, root / name)

    def command(args: list[str]) -> None:
        result = subprocess.run(args, capture_output=True, timeout=30)
        assert result.returncode == 0, "HTTPS prerequisite command failed (details suppressed)"

    def trust() -> dict[str, str]:
        return {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for base in ["/etc/ssl/certs", "/home/shlee/.pki", "/home/shlee/.local/share/pki"]
            for p in Path(base).rglob("*")
            if p.is_file() and not p.is_symlink()
        }

    before = trust()
    command(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(root / "ca.key"),
            "-out",
            str(root / "ca.crt"),
            "-days",
            "2",
            "-subj",
            "/CN=S1 Test CA",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
        ]
    )
    command(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(root / "server.key"),
            "-out",
            str(root / "server.csr"),
            "-subj",
            "/CN=localhost",
        ]
    )
    (root / "ext").write_text(
        "subjectAltName=DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"
    )
    command(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(root / "server.csr"),
            "-CA",
            str(root / "ca.crt"),
            "-CAkey",
            str(root / "ca.key"),
            "-CAcreateserial",
            "-out",
            str(root / "server.crt"),
            "-days",
            "2",
            "-extfile",
            str(root / "ext"),
        ]
    )
    for f in root.glob("*.key"):
        f.chmod(0o600)
    nss = root / "shadow-home/.local/share/pki/nssdb"
    nss.mkdir(parents=True)
    package = subprocess.run(
        ["apt", "download", "libnss3-tools"], cwd=root, capture_output=True, timeout=30
    )
    assert package.returncode == 0, "NSS tools download failed"
    command(["dpkg-deb", "-x", str(next(root.glob("*.deb"))), str(root / "nss-tools")])
    certutil = str(root / "nss-tools/usr/bin/certutil")
    command([certutil, "-N", "-d", "sql:" + str(nss), "--empty-password"])
    command(
        [
            certutil,
            "-A",
            "-d",
            "sql:" + str(nss),
            "-n",
            "s1-ca",
            "-t",
            "C,,",
            "-i",
            str(root / "ca.crt"),
        ]
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"https://localhost:{port}"
    env = child_env(settings)
    env["Y3_CANONICAL_ORIGIN"] = origin
    inputs = {
        "origin": origin,
        "masterPassword": password,
        "branchPassword": "브라우저 가상 암호 " + secrets.token_urlsafe(24),
    }
    if settlement_review is not None:
        inputs.update(settlement_review)
    (root / "input.json").write_text(json.dumps(inputs))
    (root / "input.json").chmod(0o600)
    shutil.copy(
        Path(__file__).parent
        / (
            f"browser/{short_profile}.cjs"
            if short_profile
            else "browser/branch-contact.cjs"
            if branch_contact
            else "browser/branch-name.cjs"
            if branch_name
            else "browser/individual-support.cjs"
            if individual_support
            else "browser/pass-assignment.cjs"
            if pass_assignment
            else "browser/pass-adjustment.cjs"
            if pass_adjustment
            else "browser/pass-expiration.cjs"
            if pass_expiration
            else "browser/pass-issuance.cjs"
            if pass_issuance
            else "browser/membership-home.cjs"
            if membership_home
            else "browser/membership-scope.cjs"
            if membership_scope
            else "browser/membership-races.cjs"
            if membership_races
            else "browser/membership.cjs"
            if membership
            else "browser/catalog.cjs"
            if catalog
            else "browser/base-schedule-races.cjs"
            if base_races
            else "browser/base-schedule.cjs"
            if base_schedule
            else "browser/trainer-roles.cjs"
            if trainer_roles
            else "browser/trainer.cjs"
            if trainer
            else "browser/workforce.cjs"
            if workforce
            else "browser/handoff.cjs"
            if handoff_db
            else "browser/emergency.cjs"
            if emergency_db
            else ("browser/password-management.cjs" if management else "browser/s1.cjs")
        ),
        root / "browser.cjs",
    )
    shutil.copy(
        Path(__file__).parent
        / (
            f"browser/{short_profile}-checks.json"
            if short_profile
            else "browser/branch-contact-checks.json"
            if branch_contact
            else "browser/branch-name-checks.json"
            if branch_name
            else "browser/individual-support-checks.json"
            if individual_support
            else "browser/pass-assignment-checks.json"
            if pass_assignment
            else "browser/pass-adjustment-checks.json"
            if pass_adjustment
            else "browser/pass-expiration-checks.json"
            if pass_expiration
            else "browser/pass-issuance-checks.json"
            if pass_issuance
            else "browser/membership-home-checks.json"
            if membership_home
            else "browser/membership-scope-checks.json"
            if membership_scope
            else "browser/membership-races-checks.json"
            if membership_races
            else "browser/membership-checks.json"
            if membership
            else "browser/catalog-checks.json"
            if catalog
            else "browser/base-schedule-races-checks.json"
            if base_races
            else "browser/base-schedule-checks.json"
            if base_schedule
            else "browser/trainer-roles-checks.json"
            if trainer_roles
            else "browser/trainer-checks.json"
            if trainer
            else "browser/workforce-checks.json"
            if workforce
            else "browser/handoff-checks.json"
            if handoff_db
            else "browser/emergency-checks.json"
            if emergency_db
            else (
                "browser/password-management-checks.json"
                if management
                else "browser/required-checks.json"
            )
        ),
        root / "required-checks.json",
    )
    log = (root / "server.log").open("wb")
    server = subprocess.Popen(
        [
            str(Path.cwd() / ".venv/bin/python"),
            "-m",
            "y3management.cli",
            "serve",
            "--cert",
            str(root / "server.crt"),
            "--key",
            str(root / "server.key"),
            "--port",
            str(port),
        ],
        env=env,
        stdout=log,
        stderr=log,
    )
    qa_register_process(server, port=port)
    try:
        context = ssl.create_default_context(cafile=str(root / "ca.crt"))
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
        )
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            assert server.poll() is None, "HTTPS server stopped"
            try:
                with opener.open(origin + "/health/live", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError as error:
                reason = getattr(error, "reason", error)
                (root / "readiness-error.json").write_text(
                    json.dumps(
                        {
                            "type": type(reason).__name__,
                            "verify_code": getattr(reason, "verify_code", None),
                        }
                    )
                )
                time.sleep(0.1)
        else:
            raise AssertionError("HTTPS server not ready")
        # The real ASGI lifespan, not just a helper lock, rejects a second OS process.
        with socket.socket() as second_socket:
            second_socket.bind(("127.0.0.1", 0))
            second_port = second_socket.getsockname()[1]
        second = subprocess.run(
            [
                str(Path.cwd() / ".venv/bin/python"),
                "-m",
                "y3management.cli",
                "serve",
                "--cert",
                str(root / "server.crt"),
                "--key",
                str(root / "server.key"),
                "--port",
                str(second_port),
            ],
            env=env,
            capture_output=True,
            timeout=20,
        )
        (root / "second-startup.log").write_bytes(second.stdout + second.stderr)
        assert second.returncode != 0
        with opener.open(origin + "/health/live", timeout=2) as response:
            assert response.status == 200
        (root / "startup-results.json").write_text(
            json.dumps(
                {
                    "second_os_process_denied": True,
                    "original_still_healthy": True,
                    "same_database_and_schema_different_port": True,
                }
            )
        )
        browser = Path("/home/shlee/.cache/ms-playwright/chromium-1234/chrome-linux64")
        playwright = Path(
            "/home/shlee/Workspace/ai/01.codex/sj_company/node_modules/playwright-core"
        )
        node = Path("/home/shlee/.local/share/node/node-v22.23.2-linux-x64/bin/node")
        for name in ["browser-binaries", "playwright-core", "browser-tmp"]:
            (root / name).mkdir()
        (root / "node-host").touch()
        args = [
            "bwrap",
            "--unshare-user",
            "--unshare-pid",
            "--unshare-ipc",
            "--ro-bind",
            "/",
            "/",
            "--bind",
            str(root / "shadow-home"),
            "/home/shlee",
            "--bind",
            str(root),
            str(root),
            "--bind",
            str(root / "browser-tmp"),
            "/tmp",
            "--ro-bind",
            str(browser),
            str(root / "browser-binaries"),
            "--ro-bind",
            str(playwright),
            str(root / "playwright-core"),
            "--ro-bind",
            str(node),
            str(root / "node-host"),
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--setenv",
            "TMPDIR",
            "/tmp",
            "--setenv",
            "NODE_EXTRA_CA_CERTS",
            str(root / "ca.crt"),
            "--setenv",
            "Y3_BROWSER_RUN",
            str(root),
            "--chdir",
            str(root),
            "--die-with-parent",
            str(root / "node-host"),
            str(root / "browser.cjs"),
        ]
        if emergency_db is not None or handoff_db is not None:
            from tests.test_iam_emergency import cli_execute, operator, request

            browser_process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            qa_register_process(browser_process)
            try:
                local = settings.model_copy(update={"canonical_origin": origin})
                private = root / "operator"
                selected_db = handoff_db if handoff_db is not None else emergency_db
                assert selected_db is not None
                service, principal, ident = operator(local, selected_db, private)
                # AB5 is an explicit protected human approval, not a DB count.
                # Password-only has one operating source; R4 consumes its real expired case.
                for index in range(1):
                    deadline = time.monotonic() + 60
                    while not (root / f"emergency-issue-ready-{index}").exists():
                        assert browser_process.poll() is None, "Emergency browser form flow failed"
                        assert time.monotonic() < deadline, "Emergency browser form flow timed out"
                        time.sleep(0.1)
                    qa_stop_process(server)
                    execution = request(service, principal, ident)
                    delivery = cli_execute(local, private, execution)
                    if handoff_db is not None:
                        from tests.test_iam_emergency_handoff import expire_case

                        expire_case(handoff_db, execution.operation_id)
                    server = subprocess.Popen(server.args, env=env, stdout=log, stderr=log)
                    qa_register_process(server, port=port)
                    deadline = time.monotonic() + 25
                    while True:
                        assert server.poll() is None, "Emergency HTTPS restart failed"
                        try:
                            with opener.open(origin + "/health/live", timeout=1) as response:
                                if response.status == 200:
                                    break
                        except OSError:
                            assert time.monotonic() < deadline, "Emergency HTTPS restart timed out"
                            time.sleep(0.1)
                    destination = root / f"emergency-delivery-{index}"
                    shutil.copyfile(delivery, destination)
                    destination.chmod(0o600)
                    (root / f"emergency-issued-ready-{index}").write_text("ready")
                stdout, stderr = browser_process.communicate(timeout=60)
                result = subprocess.CompletedProcess(
                    args, browser_process.returncode, stdout, stderr
                )
            finally:
                qa_stop_process(browser_process)
        else:
            # The combined support and PT profile exercises 27 complete browser interactions.
            budget = 150 if individual_support else 90
            result = subprocess.run(args, capture_output=True, timeout=budget)
        (root / "browser.log").write_bytes(result.stdout + result.stderr)
        stage_match = re.search(
            rb"(?:PASSWORD|EMERGENCY|HANDOFF|WORKFORCE|TRAINER)_BROWSER_FAILED "
            rb"stage=([a-z0-9-]{1,64})(?:\r?\n|$)",
            result.stderr,
        )
        safe_stage = stage_match.group(1).decode() if stage_match else "unspecified"
        if emergency_db is not None and result.returncode != 0:
            diagnostic = re.search(rb"EMERGENCY_DIAGNOSTIC=(.*)", result.stderr)
            if diagnostic:
                _qa_write(
                    qa_root() / "latest-emergency-failure.json",
                    {"stage": safe_stage, "diagnostic": json.loads(diagnostic.group(1))},
                )
        if (
            branch_contact
            or branch_name
            or short_profile
            or individual_support
            or pass_assignment
            or pass_adjustment
            or pass_expiration
            or pass_issuance
            or membership_home
            or membership_scope
            or membership
            or membership_races
            or catalog
            or base_races
            or base_schedule
            or workforce
            or trainer
            or trainer_roles
        ) and result.returncode != 0:
            diagnostic = re.search(rb"(?:WORKFORCE|TRAINER)_DIAGNOSTIC=(.*)", result.stderr)
            values = json.loads(diagnostic.group(1)) if diagnostic else {}
            required_names = json.loads((root / "required-checks.json").read_text())
            _qa_write(
                qa_root()
                / (
                    f"latest-{short_profile}-failure.json"
                    if short_profile
                    else "latest-branch-contact-failure.json"
                    if branch_contact
                    else "latest-branch-name-failure.json"
                    if branch_name
                    else "latest-individual-support-failure.json"
                    if individual_support
                    else "latest-pass-assignment-failure.json"
                    if pass_assignment
                    else "latest-pass-adjustment-failure.json"
                    if pass_adjustment
                    else "latest-pass-expiration-failure.json"
                    if pass_expiration
                    else "latest-pass-issuance-failure.json"
                    if pass_issuance
                    else "latest-membership-home-failure.json"
                    if membership_home
                    else "latest-membership-scope-failure.json"
                    if membership_scope
                    else "latest-membership-races-failure.json"
                    if membership_races
                    else "latest-membership-failure.json"
                    if membership
                    else "latest-catalog-failure.json"
                    if catalog
                    else "latest-base-races-failure.json"
                    if base_races
                    else "latest-base-failure.json"
                    if base_schedule
                    else "latest-trainer-roles-failure.json"
                    if trainer_roles
                    else "latest-trainer-failure.json"
                    if trainer
                    else "latest-workforce-failure.json"
                ),
                {
                    "stage": safe_stage,
                    "checks": {key: values.get(key) is True for key in required_names},
                    "actual_false": [key for key in required_names if values.get(key) is False],
                    "missing": [key for key in required_names if key not in values],
                },
            )
        assert result.returncode == 0, "Actual HTTPS browser failed at " + safe_stage
        report = json.loads((root / "browser-results.json").read_text())
        # Keep only the current safe verdict; raw logs/profiles/credentials are disposable.
        checks = report.get("checks", {})
        version = str(report.get("browser", ""))
        required = load_required(root / "required-checks.json")
        # Validate raw keysets before projecting the safe verdict, including every submanifest.
        validate_browser_report(report, required)
        if management:
            for field, manifest in (
                ("management", "management-checks.json"),
                ("reset", "reset-checks.json"),
                ("masterManagement", "master-management-checks.json"),
            ):
                validate_browser_report(
                    {"checks": report.get(field)}, load_required(root / manifest)
                )
        safe: dict[str, object] = {
            "checks": {
                name: isinstance(checks, dict) and checks.get(name) is True for name in required
            },
            "browser": version if re.fullmatch(r"\d+(\.\d+){1,3}", version) else "unknown",
            "scope": "actual trusted HTTPS browser",
            "mode": (
                short_profile
                if short_profile
                else "branch-contact"
                if branch_contact
                else "branch-name"
                if branch_name
                else "individual-support"
                if individual_support
                else "pass-assignment"
                if pass_assignment
                else "pass-adjustment"
                if pass_adjustment
                else "pass-expiration"
                if pass_expiration
                else "pass-issuance"
                if pass_issuance
                else "membership-home"
                if membership_home
                else "membership-scope"
                if membership_scope
                else "membership-races"
                if membership_races
                else "membership"
                if membership
                else "catalog"
                if catalog
                else "base-races"
                if base_races
                else "base"
                if base_schedule
                else "workforce"
                if workforce
                else "existing"
            ),
            "run_id": root.parents[2].name,
        }
        evidence = (
            f"latest-{short_profile}-browser.json"
            if short_profile
            else "latest-branch-contact-browser.json"
            if branch_contact
            else "latest-branch-name-browser.json"
            if branch_name
            else "latest-individual-support-browser.json"
            if individual_support
            else "latest-pass-assignment-browser.json"
            if pass_assignment
            else "latest-pass-adjustment-browser.json"
            if pass_adjustment
            else "latest-pass-expiration-browser.json"
            if pass_expiration
            else "latest-pass-issuance-browser.json"
            if pass_issuance
            else "latest-membership-home-browser.json"
            if membership_home
            else "latest-membership-scope-browser.json"
            if membership_scope
            else "latest-membership-races-browser.json"
            if membership_races
            else "latest-membership-browser.json"
            if membership
            else "latest-catalog-browser.json"
            if catalog
            else "latest-base-races-browser.json"
            if base_races
            else "latest-base-browser.json"
            if base_schedule
            else "latest-trainer-roles-browser.json"
            if trainer_roles
            else "latest-trainer-browser.json"
            if trainer
            else "latest-workforce-browser.json"
            if workforce
            else "latest-handoff-browser.json"
            if handoff_db
            else "latest-emergency-browser.json"
            if emergency_db
            else (
                "latest-password-management-browser.json" if management else "latest-browser.json"
            )
        )
        _qa_write(qa_root() / evidence, safe)
        if management:
            management_checks = report.get("management", {})
            expected = json.loads((root / "management-checks.json").read_text())
            _qa_write(
                qa_root() / "latest-management-browser.json",
                {
                    "checks": {name: management_checks.get(name) is True for name in expected},
                    "browser": safe["browser"],
                    "run_id": safe["run_id"],
                    "scope": "actual trusted HTTPS management browser",
                },
            )
            reset = report.get("reset", {})
            reset_expected = json.loads((root / "reset-checks.json").read_text())
            _qa_write(
                qa_root() / "latest-reset-browser.json",
                {
                    "checks": {name: reset.get(name) is True for name in reset_expected},
                    "browser": safe["browser"],
                    "run_id": safe["run_id"],
                    "scope": "actual trusted HTTPS password reset browser",
                },
            )
            master_management = report.get("masterManagement", {})
            master_expected = json.loads((root / "master-management-checks.json").read_text())
            _qa_write(
                qa_root() / "latest-master-management-browser.json",
                {
                    "checks": {
                        name: master_management.get(name) is True for name in master_expected
                    },
                    "browser": safe["browser"],
                    "run_id": safe["run_id"],
                    "scope": "actual trusted HTTPS other-Master management browser",
                },
            )
        assert trust() == before
        print("Browser evidence: " + str(root / "browser-results.json"))
    finally:
        qa_stop_process(server)
        log.close()
        (root / "input.json").unlink(missing_ok=True)
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", port)) != 0
        assert trust() == before
