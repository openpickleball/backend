"""The off-platform backup app and its image (issue #67, ADR 0089).

`backup/app.yaml` is the App Platform spec for app `open-backup`, which
lives in a separate DigitalOcean account. It has one scheduled job built
from this public repository with `backup/Dockerfile`. Production holds no
bucket credential and no backup setting.
"""

import re
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SPEC_PATH = BASE_DIR / "backup" / "app.yaml"
DOCKERFILE = BASE_DIR / "backup" / "Dockerfile"
PRODUCTION_SPEC = BASE_DIR / ".do" / "production.yaml"
DOCKERIGNORE = BASE_DIR / ".dockerignore"
DEPENDABOT = BASE_DIR / ".github" / "dependabot.yml"

BASE_IMAGE = (
    "postgres:18-trixie@sha256:"
    "64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328"
)
SETTINGS = {
    "BACKUP_DATABASE_URL",
    "BACKUP_DATABASE_CA_CERT",
    "BACKUP_AGE_RECIPIENT",
    "BACKUP_S3_ENDPOINT",
    "BACKUP_S3_REGION",
    "BACKUP_S3_BUCKET",
    "BACKUP_S3_ACCESS_KEY_ID",
    "BACKUP_S3_SECRET_ACCESS_KEY",
    "BACKUP_HEARTBEAT_URL",
    "BACKUP_HEARTBEAT_FAIL_URL",
}


def _spec() -> dict[str, Any]:
    data = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _job() -> dict[str, Any]:
    (job,) = _spec()["jobs"]
    assert isinstance(job, dict)
    return job


def _strings(node: object) -> list[str]:
    if isinstance(node, dict):
        return [s for value in node.values() for s in _strings(value)]
    if isinstance(node, list):
        return [s for item in node for s in _strings(item)]
    return [node] if isinstance(node, str) else []


def _keys(node: object) -> list[str]:
    if isinstance(node, dict):
        return [*node, *(k for value in node.values() for k in _keys(value))]
    if isinstance(node, list):
        return [k for item in node for k in _keys(item)]
    return []


def _instructions() -> list[str]:
    """The Dockerfile's instructions, comments dropped, continuations joined."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return [
        " ".join(part.split())
        for part in "\n".join(lines).replace("\\\n", " ").splitlines()
        if part.strip()
    ]


# The spec --------------------------------------------------------------


def test_the_app_is_one_scheduled_job() -> None:
    spec = _spec()

    assert spec["name"] == "open-backup"
    assert set(spec) <= {"name", "jobs", "egress", "alerts"}
    job = _job()
    assert job["name"] == "offsite-backup"
    assert job["kind"] == "SCHEDULED"
    assert job["schedule"]["time_zone"] == "UTC"
    minute, hour, day, month, weekday = job["schedule"]["cron"].split()
    assert minute.isdigit()
    assert hour.isdigit()
    assert (day, month, weekday) == ("*", "*", "*")
    assert job["instance_count"] == 1


def test_the_job_builds_from_the_public_repository_without_autodeploy() -> None:
    job = _job()

    # A git source never deploys on push, so a merge never redeploys it.
    assert job["git"] == {
        "repo_clone_url": "https://github.com/openpickleball/backend.git",
        "branch": "main",
    }
    assert "github" not in job
    assert "image" not in job
    assert job["dockerfile_path"] == "backup/Dockerfile"
    assert "run_command" not in job


def test_the_app_has_dedicated_egress_addresses() -> None:
    # The database's trusted sources name these addresses (ADR 0089).
    assert _spec()["egress"] == {"type": "DEDICATED_IP"}


def test_every_setting_is_a_secret_without_a_value() -> None:
    envs = _job()["envs"]

    assert {env["key"] for env in envs} == SETTINGS
    assert len(envs) == len(SETTINGS)
    for env in envs:
        assert env["type"] == "SECRET", env["key"]
        assert env["scope"] == "RUN_TIME", env["key"]
        assert "value" not in env, env["key"]


def test_the_spec_names_nothing_of_production() -> None:
    spec = _spec()

    for value in _strings(spec):
        # No binding such as ${pg.DATABASE_URL}: production is another account.
        assert "${" not in value, value
    assert "databases" not in spec
    assert "envs" not in spec


def test_a_failed_deploy_alerts_and_names_no_destination() -> None:
    spec = _spec()

    assert spec["alerts"] == [{"rule": "DEPLOYMENT_FAILED"}]
    assert not {"destinations", "emails", "slack_webhooks"} & set(_keys(spec))
    text = SPEC_PATH.read_text(encoding="utf-8")
    assert not re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text)


# Production holds no backup setting ------------------------------------


def test_production_holds_no_backup_setting_or_bucket_credential() -> None:
    text = PRODUCTION_SPEC.read_text(encoding="utf-8")
    spec = yaml.safe_load(text)
    keys = {
        env["key"]
        for envs in [
            spec.get("envs", []),
            *(
                component.get("envs", [])
                for kind in ("services", "workers", "jobs", "static_sites")
                for component in spec.get(kind, [])
            ),
        ]
        for env in envs
    }

    assert not {key for key in keys if key.startswith("BACKUP_")}
    for word in ("AWS_", "SPACES_", "S3_", "AGE_"):
        assert not {key for key in keys if word in key}, word
    assert "open_backup" not in text


# The image -------------------------------------------------------------


def test_the_image_is_pinned_and_holds_only_the_script() -> None:
    instructions = _instructions()

    froms = [line for line in instructions if line.startswith("FROM ")]
    assert froms == [f"FROM {BASE_IMAGE}"]
    copies = [line for line in instructions if line.startswith(("COPY ", "ADD "))]
    assert copies == ["COPY scripts/offsite_backup.py /opt/offsite-backup/"]


def test_the_image_installs_age_and_python_without_recommends() -> None:
    (install,) = [line for line in _instructions() if "apt-get install" in line]

    assert "--no-install-recommends" in install
    for package in ("age", "python3", "ca-certificates"):
        assert re.search(rf"\s{re.escape(package)}(\s|$)", install), package
    assert "rm -rf /var/lib/apt/lists/*" in install


def test_the_image_runs_the_script_as_postgres() -> None:
    instructions = _instructions()

    assert instructions[-2:] == [
        "USER postgres",
        'ENTRYPOINT ["python3", "/opt/offsite-backup/offsite_backup.py"]',
    ]
    assert not [line for line in instructions if line.startswith(("CMD ", "ENV "))]


def test_the_build_context_allows_only_the_backup_script_from_scripts() -> None:
    lines = [
        line.strip()
        for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    assert lines[0] == "*"
    allowed = [line for line in lines if line.startswith("!scripts")]
    assert allowed == ["!scripts/offsite_backup.py"]
    assert "!backup" not in lines


def test_dependabot_watches_the_backup_image() -> None:
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    (docker,) = [
        update
        for update in config["updates"]
        if update["package-ecosystem"] == "docker"
    ]

    assert docker["directories"] == ["/", "/backup"]
    assert "directory" not in docker
