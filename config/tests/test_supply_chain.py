"""Supply chain checks stay in place (issue #104).

Workflows pin every action to a commit SHA and set their permissions,
every install is locked, Dependabot covers each ecosystem, and the
dependency audit refuses expired exceptions and unpinned sources.
"""

import datetime as dt
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import audit_dependencies as audit

BASE_DIR = Path(__file__).resolve().parent.parent.parent
GITHUB_DIR = BASE_DIR / ".github"
WORKFLOWS = sorted((GITHUB_DIR / "workflows").glob("*.yml"))
TODAY = dt.date(2026, 11, 25)
ENGINE_GIT = (
    "https://github.com/openpickleball/engine?rev=v1.0.0"
    "#be2a0ff59065f7273b5dc13e395e5ec25ee01d3c"
)
TEST_PYPI_SOURCE = '{ registry = "https://test.pypi.org/simple" }'
PINNED_ACTION = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _uses(workflow: dict[str, Any]) -> list[str]:
    found = []
    for job in workflow["jobs"].values():
        if "uses" in job:
            found.append(job["uses"])
        found.extend(step["uses"] for step in job.get("steps", []) if "uses" in step)
    return found


def test_there_are_workflows() -> None:
    names = {path.name for path in WORKFLOWS}
    assert {"ci.yml", "audit.yml"} <= names


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_actions_are_pinned_to_commit_shas(path: Path) -> None:
    for action in _uses(_load(path)):
        assert PINNED_ACTION.fullmatch(action), action
    # Each pin carries the version it stands for, which Dependabot updates.
    for line in path.read_text(encoding="utf-8").splitlines():
        if re.match(r"\s*(- )?uses:", line):
            assert re.search(r"@[0-9a-f]{40} # v\d", line), line


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_workflows_set_top_level_permissions(path: Path) -> None:
    permissions = _load(path).get("permissions")
    # Write access, where a job needs it, is granted on that job alone.
    assert permissions == "read-all" or (
        isinstance(permissions, dict)
        and permissions
        and all(value == "read" for value in permissions.values())
    )
    for job in _load(path)["jobs"].values():
        assert job.get("permissions") != "write-all"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_every_uv_sync_is_locked(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        if "uv sync" in line:
            assert "--locked" in line, line


def test_image_installs_from_the_lock() -> None:
    lines = [
        line
        for line in (BASE_DIR / "Dockerfile").read_text(encoding="utf-8").splitlines()
        if "uv sync" in line
    ]
    assert lines
    assert all("--locked" in line for line in lines)


def test_audit_workflow_runs_on_pull_requests_main_and_weekly() -> None:
    workflow = _load(GITHUB_DIR / "workflows" / "audit.yml")
    # PyYAML reads the bare key `on` as True.
    triggers = workflow[True]
    assert "pull_request" in triggers
    assert triggers["push"] == {"branches": ["main"]}
    assert triggers["schedule"]
    steps = [step.get("run") for step in workflow["jobs"]["audit"]["steps"]]
    assert "uv sync --locked" in steps
    assert "uv run python scripts/audit_dependencies.py" in steps


def test_audit_workflow_refuses_a_stale_lock_before_auditing() -> None:
    # The script reads uv.lock as it is. Only this step fails when the lock
    # is out of step with pyproject.toml (#800).
    workflow = _load(GITHUB_DIR / "workflows" / "audit.yml")
    steps = workflow["jobs"]["audit"]["steps"]
    runs = [step.get("run") for step in steps]
    sync = runs.index("uv sync --locked")
    assert sync < runs.index("uv run python scripts/audit_dependencies.py")
    assert "if" not in steps[sync]
    assert "continue-on-error" not in steps[sync]


DEPENDENCY_REVIEW = GITHUB_DIR / "workflows" / "dependency-review.yml"


def _dependency_review_inputs() -> dict[str, Any]:
    job = _load(DEPENDENCY_REVIEW)["jobs"]["dependency-review"]
    (step,) = job["steps"]
    assert step["uses"].startswith("actions/dependency-review-action@")
    inputs = step["with"]
    assert isinstance(inputs, dict)
    return inputs


def test_dependency_review_runs_on_every_pull_request() -> None:
    workflow = _load(DEPENDENCY_REVIEW)
    # PyYAML reads the bare key `on` as True. No paths filter: a required
    # check that is skipped blocks the pull request.
    assert workflow[True] == {"pull_request": None}
    (job,) = workflow["jobs"].values()
    # The check's name, which the `main` ruleset can require.
    assert job["name"] == "dependency-review"
    assert "if" not in job
    assert "continue-on-error" not in job


def test_dependency_review_only_reads() -> None:
    workflow = _load(DEPENDENCY_REVIEW)
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert "permissions" not in job


def test_dependency_review_checks_licenses_and_leaves_advisories_to_pip_audit() -> None:
    inputs = _dependency_review_inputs()
    assert inputs["license-check"] is True
    assert inputs["vulnerability-check"] is False
    assert "warn-only" not in inputs


def test_dependency_review_covers_every_scope() -> None:
    # The default, runtime, would skip dev packages and unknown scopes
    # before the license check.
    scopes = _dependency_review_inputs()["fail-on-scopes"].split(",")
    assert {scope.strip() for scope in scopes} == {"runtime", "development", "unknown"}


def test_dependency_review_allows_only_licenses_agpl_3_can_include() -> None:
    allowed = [
        name.strip()
        for name in _dependency_review_inputs()["allow-licenses"].split(",")
    ]
    assert len(allowed) == len(set(allowed))
    assert {"MIT", "BSD-3-Clause", "Apache-2.0", "AGPL-3.0-or-later"} <= set(allowed)
    for name in allowed:
        # One license each: the action ignores an expression.
        assert re.fullmatch(r"[A-Za-z0-9.-]+", name), name
        # GPL-2.0-only cannot join an AGPL-3.0 work, and the action takes
        # "-or-later" of an old version on this list to allow "-only" too.
        assert not re.match(r"[AL]?GPL-[12]\.", name), name
        # Compatible with GPL-3.0 only, and only one way.
        assert not name.startswith("CC-BY-SA"), name


def test_each_license_exception_says_why() -> None:
    packages = _dependency_review_inputs()["allow-dependencies-licenses"].split(",")
    comments = " ".join(
        line.strip()
        for line in DEPENDENCY_REVIEW.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("#")
    )
    for package in packages:
        name = package.strip().removeprefix("pkg:pypi/")
        # A package from PyPI, by name.
        assert re.fullmatch(r"[a-z0-9-]+", name), package
        assert f"{name}:" in comments, f"{name} has no comment that says why"


def test_dependabot_covers_each_ecosystem_weekly_and_grouped() -> None:
    config = _load(GITHUB_DIR / "dependabot.yml")
    updates = {update["package-ecosystem"]: update for update in config["updates"]}
    assert set(updates) == {"uv", "github-actions", "docker", "pre-commit"}
    for ecosystem, update in updates.items():
        if ecosystem == "docker":
            # The production image and the backup image (#67, ADR 0089).
            assert update["directories"] == ["/", "/backup"]
        else:
            assert update["directory"] == "/"
        assert update["schedule"]["interval"] == "weekly"
        assert update["groups"]
    for ecosystem in ("uv", "github-actions", "pre-commit"):
        (group,) = updates[ecosystem]["groups"].values()
        assert group["update-types"] == ["minor", "patch"]
    # The engine is upgraded by hand (docs/engine.md).
    assert updates["uv"]["ignore"] == [{"dependency-name": audit.ENGINE_PACKAGE}]
    # The Python minor stays the one .python-version names.
    ignore, postgres = updates["docker"]["ignore"]
    assert ignore["dependency-name"] == "python"
    assert set(ignore["update-types"]) == {
        "version-update:semver-major",
        "version-update:semver-minor",
    }
    # The backup image's pg_dump major moves with production's Postgres.
    assert postgres == {
        "dependency-name": "postgres",
        "update-types": ["version-update:semver-major"],
    }


def test_committed_files_pass_the_audit_checks() -> None:
    today = dt.datetime.now(dt.UTC).date()
    lock = audit.LOCK_FILE.read_text(encoding="utf-8")
    accepted = audit.load_exceptions(
        audit.EXCEPTIONS_FILE.read_text(encoding="utf-8"), today
    )
    audit.check_lock_sources(lock)
    audit.check_exception_packages(accepted, lock)


def _exception(**overrides: str) -> str:
    entry = {
        "id": '"GHSA-abcd-efgh-ijkl"',
        "package": '"example"',
        "reason": '"Not reachable from OPEN."',
        "expires": "2026-12-31",
    } | overrides
    lines = [f"{key} = {value}" for key, value in entry.items() if value]
    return "[[exception]]\n" + "\n".join(lines) + "\n"


def test_exception_is_loaded() -> None:
    (accepted,) = audit.load_exceptions(_exception(), TODAY)
    assert accepted == audit.AcceptedException(
        "GHSA-abcd-efgh-ijkl",
        "example",
        "Not reachable from OPEN.",
        dt.date(2026, 12, 31),
    )


def test_no_exceptions_is_fine() -> None:
    assert audit.load_exceptions("# none\n", TODAY) == []


def test_exception_expiring_today_still_applies() -> None:
    assert audit.load_exceptions(_exception(expires="2026-11-25"), TODAY)


def test_expired_exception_fails() -> None:
    with pytest.raises(audit.AuditConfigError, match="expired on 2026-11-24"):
        audit.load_exceptions(_exception(expires="2026-11-24"), TODAY)


@pytest.mark.parametrize("key", ["id", "package", "reason", "expires"])
def test_exception_missing_a_key_fails(key: str) -> None:
    with pytest.raises(audit.AuditConfigError):
        audit.load_exceptions(_exception(**{key: ""}), TODAY)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("reason", '"   "'),
        ("expires", '"2026-12-31"'),
        ("expires", "2026-12-31T00:00:00"),
        ("id", '"not an id"'),
        ("id", "7"),
    ],
)
def test_malformed_exception_fails(key: str, value: str) -> None:
    with pytest.raises(audit.AuditConfigError):
        audit.load_exceptions(_exception(**{key: value}), TODAY)


def test_unknown_exception_key_fails() -> None:
    with pytest.raises(audit.AuditConfigError, match="unknown keys: note"):
        audit.load_exceptions(_exception() + 'note = "x"\n', TODAY)


def test_unknown_top_level_key_fails() -> None:
    with pytest.raises(audit.AuditConfigError, match="unknown keys: exceptions"):
        audit.load_exceptions("[[exceptions]]\n", TODAY)


def test_duplicate_exception_fails() -> None:
    with pytest.raises(audit.AuditConfigError, match="more than once"):
        audit.load_exceptions(_exception() + _exception(), TODAY)


def test_invalid_toml_fails() -> None:
    with pytest.raises(audit.AuditConfigError, match="not valid TOML"):
        audit.load_exceptions("[[exception]\n", TODAY)


def _lock(*packages: tuple[str, str]) -> str:
    body = [
        'version = 1\n\n[[package]]\nname = "open-backend"\nsource = { virtual = "." }\n'
    ]
    body += [
        f'[[package]]\nname = "{name}"\nversion = "1.0"\nsource = {source}\n'
        for name, source in packages
    ]
    return "\n".join(body)


PYPI_SOURCE = '{ registry = "https://pypi.org/simple" }'


def test_lock_with_everything_from_pypi_passes() -> None:
    audit.check_lock_sources(
        _lock(("django", PYPI_SOURCE), (audit.ENGINE_PACKAGE, PYPI_SOURCE))
    )


@pytest.mark.parametrize(
    "source",
    [
        # The engine's git tag, as it was installed before ADR 0095.
        f'{{ git = "{ENGINE_GIT}" }}',
        # TestPyPI is never a source.
        TEST_PYPI_SOURCE,
        '{ url = "https://example.org/openpickleball_engine-1.0.0.whl" }',
        '{ path = "../OPEN-engine" }',
        '{ editable = "../OPEN-engine" }',
    ],
)
def test_engine_not_from_pypi_fails(source: str) -> None:
    with pytest.raises(
        audit.AuditConfigError,
        match=f"{audit.ENGINE_PACKAGE} is not installed from PyPI",
    ):
        audit.check_lock_sources(_lock((audit.ENGINE_PACKAGE, source)))


def test_missing_engine_fails() -> None:
    with pytest.raises(audit.AuditConfigError, match="missing"):
        audit.check_lock_sources(_lock(("django", PYPI_SOURCE)))


@pytest.mark.parametrize(
    "source",
    [
        '{ git = "https://github.com/example/package?rev=v1#be2a0ff59065f7273b5dc13e395e5ec25ee01d3c" }',
        '{ registry = "https://example.org/simple" }',
        TEST_PYPI_SOURCE,
        '{ url = "https://example.org/package.whl" }',
        '{ path = "vendor/package" }',
    ],
)
def test_other_package_not_from_pypi_fails(source: str) -> None:
    lock = _lock(("other", source), (audit.ENGINE_PACKAGE, PYPI_SOURCE))
    with pytest.raises(
        audit.AuditConfigError, match="other is not installed from PyPI"
    ):
        audit.check_lock_sources(lock)


def test_the_source_error_does_not_mention_hashes() -> None:
    # pip-audit gets names and versions only, never the hashes.
    with pytest.raises(audit.AuditConfigError) as error:
        audit.check_lock_sources(_lock(("other", TEST_PYPI_SOURCE)))
    assert str(error.value) == (
        "other is not installed from PyPI, so pip-audit cannot check it"
    )


PYPI_FILE = (
    "https://files.pythonhosted.org/packages/10/96/a5/example-1.0-py3-none-any.whl"
)


def _lock_with_files(sdist: str | None, wheels: list[str]) -> str:
    lines = [
        'version = 1\n\n[[package]]\nname = "open-backend"\nsource = { virtual = "." }\n',
        f'[[package]]\nname = "{audit.ENGINE_PACKAGE}"\nsource = {PYPI_SOURCE}',
    ]
    if sdist is not None:
        lines.append(f'sdist = {{ url = "{sdist}", hash = "sha256:00" }}')
    wheel_tables = ", ".join(
        f'{{ url = "{url}", hash = "sha256:00" }}' for url in wheels
    )
    lines.append(f"wheels = [{wheel_tables}]")
    return "\n".join(lines) + "\n"


def test_files_served_by_pypi_pass() -> None:
    audit.check_lock_sources(_lock_with_files(PYPI_FILE, [PYPI_FILE]))
    # A package may have wheels only, or an sdist only.
    audit.check_lock_sources(_lock_with_files(None, [PYPI_FILE]))
    audit.check_lock_sources(_lock_with_files(PYPI_FILE, []))


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8765/openpickleball_engine-1.0.0-py3-none-any.whl",
        "https://test-files.pythonhosted.org/packages/10/example.whl",
        "http://files.pythonhosted.org/packages/10/example.whl",
        "https://files.pythonhosted.org.example.org/packages/10/example.whl",
    ],
)
def test_file_not_served_by_pypi_fails(url: str) -> None:
    # The source names PyPI, but uv downloads each file from its own URL.
    for lock in (
        _lock_with_files(url, [PYPI_FILE]),
        _lock_with_files(PYPI_FILE, [PYPI_FILE, url]),
    ):
        with pytest.raises(audit.AuditConfigError, match="PyPI does not serve"):
            audit.check_lock_sources(lock)


def test_pip_audit_command_writes_a_json_report() -> None:
    command = audit.pip_audit_command(Path("requirements.txt"), Path("report.json"))
    assert command[1:3] == ["-m", "pip_audit"]
    assert "--strict" in command
    # uv.lock lists every package, so nothing is resolved or installed.
    assert "--no-deps" in command
    assert "--disable-pip" in command
    assert command[command.index("--vulnerability-service") + 1] == "osv"
    assert command[-4:] == ["--format", "json", "--output", "report.json"]
    # Exceptions are applied per package by the script, never by id alone.
    assert "--ignore-vuln" not in command


def _report(*vulns: tuple[str, str, list[str]]) -> dict[str, Any]:
    return {
        "dependencies": [
            {"name": "Jinja2", "version": "2.11.2", "vulns": []},
            *(
                {
                    "name": name,
                    "version": "1.0",
                    "vulns": [
                        {"id": advisory, "fix_versions": ["1.1"], "aliases": aliases}
                    ],
                }
                for name, advisory, aliases in vulns
            ),
        ]
    }


def test_findings_without_exceptions_are_reported() -> None:
    (finding,) = audit.unaccepted_findings(_report(("Example", "PYSEC-2026-1", [])), [])
    assert finding == audit.Finding("Example", "1.0", "PYSEC-2026-1", ("1.1",))


def test_exception_covers_its_package_by_id_or_alias() -> None:
    accepted = audit.load_exceptions(_exception(), TODAY)
    by_id = _report(("example", "GHSA-abcd-efgh-ijkl", []))
    by_alias = _report(("Example", "PYSEC-2026-1", ["GHSA-abcd-efgh-ijkl"]))
    assert audit.unaccepted_findings(by_id, accepted) == []
    assert audit.unaccepted_findings(by_alias, accepted) == []


def test_exception_does_not_cover_another_package() -> None:
    accepted = audit.load_exceptions(_exception(), TODAY)
    report = _report(("other", "GHSA-abcd-efgh-ijkl", []))
    (finding,) = audit.unaccepted_findings(report, accepted)
    assert finding.package == "other"


@pytest.mark.parametrize("report", [None, [], {}, {"dependencies": "x"}])
def test_malformed_report_fails(report: object) -> None:
    with pytest.raises(audit.AuditConfigError):
        audit.unaccepted_findings(report, [])


def test_exception_for_a_package_not_in_the_lock_fails() -> None:
    lock = _lock(("Example_Package", PYPI_SOURCE))
    accepted = audit.load_exceptions(_exception(package='"example.package"'), TODAY)
    audit.check_exception_packages(accepted, lock)
    stale = audit.load_exceptions(_exception(package='"gone"'), TODAY)
    with pytest.raises(
        audit.AuditConfigError, match="gone is not a package the audit checks"
    ):
        audit.check_exception_packages(stale, lock)


def test_exception_for_the_project_fails() -> None:
    lock = _lock((audit.ENGINE_PACKAGE, PYPI_SOURCE))
    accepted = audit.load_exceptions(_exception(package='"open-backend"'), TODAY)
    with pytest.raises(audit.AuditConfigError, match="not a package"):
        audit.check_exception_packages(accepted, lock)


def test_exception_for_the_engine_is_checked_like_any_package() -> None:
    # The engine comes from PyPI, so pip-audit checks it (ADR 0095).
    lock = _lock((audit.ENGINE_PACKAGE, PYPI_SOURCE))
    accepted = audit.load_exceptions(
        _exception(package=f'"{audit.ENGINE_PACKAGE}"'), TODAY
    )
    audit.check_exception_packages(accepted, lock)


def test_one_advisory_may_cover_two_packages() -> None:
    text = _exception() + _exception(package='"other"')
    assert len(audit.load_exceptions(text, TODAY)) == 2


Rows = list[dict[str, Any]]


class _PipAudit:
    """Stands in for subprocess.run: reports on the pins pip-audit is given.

    It refuses any other command, and a pin with an environment marker, which
    pip-audit skips when the marker does not match the machine.
    """

    def __init__(self) -> None:
        self.vulns: dict[str, list[dict[str, Any]]] = {}
        self.status: int | None = None
        self.edit: Callable[[Rows], object] = lambda rows: {"dependencies": rows}
        # The report's text, when it is not the JSON of the rows.
        self.text: str | None = None
        self.write = True
        self.batches: list[list[str]] = []

    def __call__(self, command: list[str], **kwargs: Any) -> Any:
        assert command[:3] == [sys.executable, "-m", "pip_audit"]
        requirements = Path(command[command.index("--requirement") + 1])
        lines = requirements.read_text(encoding="utf-8").splitlines()
        assert not any(";" in line for line in lines), lines
        self.batches.append(lines)
        rows: Rows = []
        for line in lines:
            name, _, version = line.partition("==")
            vulns = self.vulns.get(name, [])
            rows.append({"name": name, "version": version, "vulns": vulns})
        if self.write:
            text = json.dumps(self.edit(rows)) if self.text is None else self.text
            output = Path(command[command.index("--output") + 1])
            output.write_text(text, encoding="utf-8")
        found = any(row["vulns"] for row in rows)
        status = int(found) if self.status is None else self.status
        return subprocess.CompletedProcess(command, status)


VULN: dict[str, Any] = {
    "id": "GHSA-abcd-efgh-ijkl",
    "aliases": ["PYSEC-2026-1", "CVE-2026-1"],
    "fix_versions": ["1.1"],
}


@pytest.fixture
def pip_audit(monkeypatch: pytest.MonkeyPatch) -> _PipAudit:
    stub = _PipAudit()
    monkeypatch.setattr(subprocess, "run", stub)
    return stub


@pytest.fixture
def audit_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the audit at a made-up lock file; return its exceptions file."""
    lock = tmp_path / "uv.lock"
    lock.write_text(
        _lock(
            ("django", PYPI_SOURCE),
            ("celery", PYPI_SOURCE),
            (audit.ENGINE_PACKAGE, PYPI_SOURCE),
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(audit, "LOCK_FILE", lock)
    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text("", encoding="utf-8")
    monkeypatch.setattr(audit, "EXCEPTIONS_FILE", exceptions)
    return exceptions


def _add_to_lock(text: str) -> None:
    lock = audit.LOCK_FILE.read_text(encoding="utf-8")
    audit.LOCK_FILE.write_text(f"{lock}\n{text}", encoding="utf-8")


def _real_pins() -> list[str]:
    """Every package in the real uv.lock except the project, as a pin."""
    packages = tomllib.loads(audit.LOCK_FILE.read_text(encoding="utf-8"))["package"]
    return [
        f"{package['name']}=={package['version']}"
        for package in packages
        if package["source"] != {"virtual": "."}
    ]


def test_main_audits_every_package_in_uv_lock(
    pip_audit: _PipAudit, capsys: pytest.CaptureFixture[str]
) -> None:
    # Whatever its group, platform, or Python version: a pin with a marker
    # would be skipped on a machine the marker does not match (#800).
    pins = _real_pins()
    assert audit.main() == 0
    audited = [pin for batch in pip_audit.batches for pin in batch]
    assert sorted(audited) == sorted(pins)
    assert f"Audited {len(pins)} locked packages" in capsys.readouterr().out


def test_every_dependency_group_is_audited() -> None:
    pyproject = tomllib.loads((BASE_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    locked = {pin.partition("==")[0] for pin in _real_pins()}
    groups = pyproject["dependency-groups"]
    assert "fuzz" in groups
    for group, requirements in groups.items():
        for requirement in requirements:
            if isinstance(requirement, dict):
                continue
            name = re.match(r"[\w.-]+", requirement)
            assert name is not None
            assert audit.normalize(name[0]) in locked, (group, requirement)


def test_main_fails_on_a_vulnerability_in_a_package_for_another_platform(
    pip_audit: _PipAudit, audit_files: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _lock(
        ("django", PYPI_SOURCE),
        ("windows-only", PYPI_SOURCE),
        (audit.ENGINE_PACKAGE, PYPI_SOURCE),
    ).replace(
        'name = "django"\n',
        'name = "django"\ndependencies = '
        '[{ name = "windows-only", marker = "sys_platform == \'win32\'" }]\n',
    )
    audit.LOCK_FILE.write_text(lock, encoding="utf-8")
    pip_audit.vulns["windows-only"] = [VULN]

    assert audit.main() == 1

    assert "windows-only 1.0: GHSA-abcd-efgh-ijkl" in capsys.readouterr().out
    assert pip_audit.batches == [
        ["django==1.0", "windows-only==1.0", f"{audit.ENGINE_PACKAGE}==1.0"]
    ]


def test_main_audits_two_versions_of_a_package_apart(
    pip_audit: _PipAudit, audit_files: Path
) -> None:
    # pip-audit refuses one name at two versions.
    _add_to_lock(
        f'[[package]]\nname = "Django"\nversion = "1.1"\nsource = {PYPI_SOURCE}\n'
    )
    assert audit.main() == 0
    assert pip_audit.batches == [
        ["django==1.0", "celery==1.0", f"{audit.ENGINE_PACKAGE}==1.0"],
        ["Django==1.1"],
    ]


@pytest.mark.parametrize(
    "fields",
    [
        'version = "1.0"',
        'name = ""\nversion = "1.0"',
        'name = "other ; sys_platform == \'win32\'"\nversion = "1.0"',
        'name = "other"',
        'name = "other"\nversion = ""',
        'name = "other"\nversion = 1',
        'name = "other"\nversion = "1.0 ; sys_platform == \'win32\'"',
    ],
)
def test_main_refuses_a_package_with_no_usable_name_or_version(
    pip_audit: _PipAudit,
    audit_files: Path,
    capsys: pytest.CaptureFixture[str],
    fields: str,
) -> None:
    _add_to_lock(f"[[package]]\n{fields}\nsource = {PYPI_SOURCE}\n")
    assert audit.main() == 1
    assert "no usable" in capsys.readouterr().err
    assert pip_audit.batches == []


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda rows: {"dependencies": rows[1:]}, "did not report on django==1.0"),
        (
            lambda rows: {"dependencies": []},
            "did not report on django==1.0, celery==1.0",
        ),
        (
            lambda rows: {"dependencies": [rows[0] | {"version": "9.9"}, *rows[1:]]},
            "did not report on django==1.0",
        ),
        (
            lambda rows: {
                "dependencies": [
                    {"name": "django", "skip_reason": "not found"},
                    *rows[1:],
                ]
            },
            "skipped django: not found",
        ),
        (
            lambda rows: {
                "dependencies": [{"name": "django", "version": "1.0"}, *rows[1:]]
            },
            "not in the expected form",
        ),
        (
            lambda rows: {"dependencies": [rows[0] | {"vulns": [{}]}, *rows[1:]]},
            "not in the expected form",
        ),
        (
            lambda rows: {"dependencies": [rows[0] | {"vulns": None}, *rows[1:]]},
            "not in the expected form",
        ),
        (lambda rows: {"dependencies": ["django"]}, "not in the expected form"),
        (lambda rows: {}, "not in the expected form"),
        (lambda rows: [], "not in the expected form"),
    ],
)
def test_main_fails_when_the_report_is_incomplete(
    pip_audit: _PipAudit,
    audit_files: Path,
    capsys: pytest.CaptureFixture[str],
    edit: Callable[[Rows], object],
    message: str,
) -> None:
    pip_audit.edit = edit
    assert audit.main() == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("text", [None, "", "not json"])
def test_main_fails_when_pip_audit_gives_no_report(
    pip_audit: _PipAudit,
    audit_files: Path,
    capsys: pytest.CaptureFixture[str],
    text: str | None,
) -> None:
    pip_audit.text = text
    pip_audit.write = text is not None
    assert audit.main() == 1
    assert "pip-audit gave no report" in capsys.readouterr().err


@pytest.mark.parametrize("status", [1, 2, -9])
def test_main_fails_when_pip_audit_fails_with_nothing_found(
    pip_audit: _PipAudit,
    audit_files: Path,
    capsys: pytest.CaptureFixture[str],
    status: int,
) -> None:
    # pip-audit exits 1 for a vulnerability, so 1 with none reported is an
    # error.
    pip_audit.status = status
    assert audit.main() == 1
    assert f"pip-audit failed with exit status {status}" in capsys.readouterr().err


def test_main_fails_when_pip_audit_fails_with_only_accepted_findings(
    pip_audit: _PipAudit, audit_files: Path
) -> None:
    audit_files.write_text(
        _exception(package='"django"', expires="2999-01-01"), encoding="utf-8"
    )
    pip_audit.vulns["django"] = [VULN]
    pip_audit.status = 2
    assert audit.main() == 1


def test_main_passes_with_only_accepted_findings(
    pip_audit: _PipAudit, audit_files: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # pip-audit exits 1 for accepted findings too.
    audit_files.write_text(
        _exception(package='"Django"', expires="2999-01-01"), encoding="utf-8"
    )
    pip_audit.vulns["django"] = [VULN]
    assert audit.main() == 0
    out = capsys.readouterr().out
    assert "Accepted until 2999-01-01: GHSA-abcd-efgh-ijkl in Django" in out


def test_main_fails_on_a_finding_an_exception_does_not_cover(
    pip_audit: _PipAudit, audit_files: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    audit_files.write_text(
        _exception(package='"django"', expires="2999-01-01"), encoding="utf-8"
    )
    pip_audit.vulns["celery"] = [VULN]
    assert audit.main() == 1
    out = capsys.readouterr().out
    assert "celery 1.0: GHSA-abcd-efgh-ijkl (fixed in 1.1)" in out


def test_main_lists_an_advisory_pip_audit_repeats_once(
    pip_audit: _PipAudit, audit_files: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    again = VULN | {"aliases": VULN["aliases"][::-1], "fix_versions": ["1.1", "1.2"]}
    pip_audit.vulns["django"] = [VULN, again]
    assert audit.main() == 1
    assert capsys.readouterr().out.count("django 1.0: GHSA-abcd-efgh-ijkl") == 1


def test_main_refuses_an_expired_exception_before_auditing(
    pip_audit: _PipAudit, audit_files: Path
) -> None:
    audit_files.write_text(
        _exception(package='"django"', expires="2000-01-01"), encoding="utf-8"
    )
    assert audit.main() == 1
    assert pip_audit.batches == []
