"""Tests for reading an optional .env file (issue #4, criterion 2).

Each case copies manage.py and config/ into a temporary project directory
(apps/ is symlinked) and writes that directory's own .env, so the
developer's real .env is never read or touched. Unlike test_settings,
variables can be truly unset here.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from config.test_runner import generate_vapid_private_key
from config.tests.test_settings import SETTINGS_VARS, TEST_SECRET_KEY

BASE_DIR = Path(__file__).resolve().parent.parent.parent

PRINT_SETTINGS = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps({
    'DEBUG': settings.DEBUG,
    'SECRET_KEY': settings.SECRET_KEY,
    'ALLOWED_HOSTS': settings.ALLOWED_HOSTS,
    'REDIS_URL': settings.REDIS_URL,
    'DB_HOST': settings.DATABASES['default']['HOST'],
}))
"""

DOT_ENV = """\
# Test-only values.
DJANGO_SECRET_KEY=
DJANGO_DEBUG=True
DJANGO_ALLOWED_HOSTS=dotenv.example
DATABASE_URL=postgres://open:made-up-pw@dotenv-db.example:5432/open?sslmode=require
REDIS_URL=rediss://default:made-up-pw@dotenv-cache.example:6379/0
CSRF_TRUSTED_ORIGINS=
FRONTEND_URL=https://dotenv-app.example
EMAIL_BACKEND=anymail.backends.resend.EmailBackend
RESEND_API_KEY=re_made_up_test_only_dotenv
DEFAULT_FROM_EMAIL=OPEN <noreply@dotenv.example>
ADMIN_URL=dotenv-staff-x7/
"""
# Generated at test time: no key is ever committed (ADR 0046).
DOT_ENV += f"FIELD_ENCRYPTION_KEYS={Fernet.generate_key().decode()}\n"
# And the VAPID key (ADR 0075), with a made-up subject.
DOT_ENV += f"VAPID_PRIVATE_KEY={generate_vapid_private_key()}\n"
DOT_ENV += "VAPID_SUBJECT=mailto:push@dotenv.example\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project directory of its own, with no .env until a test writes one."""
    shutil.copy2(BASE_DIR / "manage.py", tmp_path / "manage.py")
    shutil.copytree(
        BASE_DIR / "config",
        tmp_path / "config",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (tmp_path / "apps").symlink_to(BASE_DIR / "apps")
    return tmp_path


def _write_env(project: Path, content: str) -> None:
    (project / ".env").write_text(content)


def _run(
    project: Path, args: list[str], values: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run with only the given settings variables set; others are unset."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "DJANGO_SETTINGS_MODULE": "config.settings",
    }
    if "HOME" in os.environ:
        env["HOME"] = os.environ["HOME"]
    for name, value in values.items():
        assert name in SETTINGS_VARS, name
        env[name] = value
    return subprocess.run(
        [sys.executable, *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _settings(project: Path, values: dict[str, str]) -> dict[str, object]:
    result = _run(project, ["-c", PRINT_SETTINGS], values)
    if result.returncode != 0:
        raise AssertionError(f"settings failed to load:\n{result.stderr}")
    settings: dict[str, object] = json.loads(result.stdout)
    return settings


def test_env_file_is_read_when_present(project: Path) -> None:
    _write_env(project, DOT_ENV)
    values = _settings(project, {})
    assert values["DEBUG"] is True
    assert values["ALLOWED_HOSTS"] == ["dotenv.example"]
    assert values["DB_HOST"] == "dotenv-db.example"
    assert (
        values["REDIS_URL"] == "rediss://default:made-up-pw@dotenv-cache.example:6379/0"
    )


def test_process_env_wins_over_env_file(project: Path) -> None:
    _write_env(project, DOT_ENV)
    values = _settings(
        project,
        {
            "DJANGO_DEBUG": "False",
            "DJANGO_SECRET_KEY": TEST_SECRET_KEY,
            "DJANGO_ALLOWED_HOSTS": "process.example",
        },
    )
    assert values["DEBUG"] is False
    assert values["SECRET_KEY"] == TEST_SECRET_KEY
    assert values["ALLOWED_HOSTS"] == ["process.example"]
    assert values["DB_HOST"] == "dotenv-db.example"


def test_starts_without_env_file_from_process_env(project: Path) -> None:
    values = _settings(
        project,
        {
            "DJANGO_DEBUG": "True",
            "DATABASE_URL": "postgres://open@process-db.example:5432/open",
            "REDIS_URL": "redis://process-cache.example:6379/0",
            "FRONTEND_URL": "http://localhost:8081",
        },
    )
    assert values["DEBUG"] is True
    assert values["ALLOWED_HOSTS"] == []
    assert values["DB_HOST"] == "process-db.example"


def test_unset_variables_without_env_file_fail(project: Path) -> None:
    result = _run(project, ["manage.py", "check"], {})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "DJANGO_SECRET_KEY" in result.stderr


def test_unset_database_url_fails(project: Path) -> None:
    values = {
        "DJANGO_DEBUG": "True",
        "REDIS_URL": "redis://process-cache.example:6379/0",
    }
    result = _run(project, ["manage.py", "check"], values)
    assert result.returncode != 0
    assert "DATABASE_URL" in result.stderr


def test_dollar_values_in_env_file_stay_literal(project: Path) -> None:
    key = "$" + TEST_SECRET_KEY
    # A valid Redis URL, so settings load, with a $ in the password.
    redis_url = "rediss://u:$HOME@dotenv-cache.example:6379/0"
    _write_env(
        project,
        DOT_ENV.replace("DJANGO_SECRET_KEY=\n", f"DJANGO_SECRET_KEY={key}\n")
        .replace("DJANGO_DEBUG=True", "DJANGO_DEBUG=False")
        .replace(
            "REDIS_URL=rediss://default:made-up-pw@dotenv-cache.example:6379/0",
            f"REDIS_URL={redis_url}",
        ),
    )
    values = _settings(project, {})
    assert values["DEBUG"] is False
    assert values["SECRET_KEY"] == key
    assert values["REDIS_URL"] == redis_url
