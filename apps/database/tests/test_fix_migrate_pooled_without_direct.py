"""migrate refuses the pool from the command line without a direct URL (#103).

With DATABASE_POOLED on and DIRECT_DATABASE_URL empty, settings add no
direct alias. ``manage.py migrate`` with --database not given would then
run through the pool, as the runtime user, and record migrations it could
only partly apply. It stops instead, naming both variables and echoing no
value. An explicit --database and an in-process call_command still run.
"""

import subprocess
import sys
from typing import Any
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.test import override_settings

from apps.database.management.commands.migrate import Command
from config.tests.test_settings import BASE_DIR, LOCAL_DEBUG, _env

DB_MARKER = "not-a-real-pooled-migrate-pw-MARKER"

POOL_ONLY = {
    "default": {"ENGINE": "django.db.backends.postgresql", "NAME": "pool"},
}
POOLED_WITH_DIRECT = {
    **POOL_ONLY,
    "direct": {"ENGINE": "django.db.backends.postgresql", "NAME": "open"},
}

pytestmark = pytest.mark.filterwarnings("ignore:Overriding setting DATABASES")


def _run(databases: dict[str, Any], pooled: bool, *argv: str) -> tuple[list[str], int]:
    """Run migrate with the real work mocked: databases used, rebinds."""
    calls: list[str] = []

    def fake_execute(self: BaseCommand, *args: Any, **options: Any) -> None:
        calls.append(options["database"])

    with (
        override_settings(DATABASES=databases, DATABASE_POOLED=pooled),
        mock.patch.object(BaseCommand, "execute", fake_execute),
        mock.patch(
            "apps.database.management.commands.migrate.point_default_at_direct"
        ) as rebind,
    ):
        if argv and argv[0] == "manage.py":
            Command().run_from_argv([*argv[:1], "migrate", *argv[1:]])
        else:
            call_command("migrate", *argv, verbosity=0)
    return calls, rebind.call_count


def test_command_line_refuses_pooled_mode_without_direct_alias(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        _run(POOL_ONLY, True, "manage.py")
    assert exit_info.value.code != 0
    err = capsys.readouterr().err
    assert "DATABASE_POOLED" in err
    assert "DIRECT_DATABASE_URL" in err
    assert "--database default" in err


def test_command_line_with_explicit_default_runs_through_the_pool() -> None:
    assert _run(POOL_ONLY, True, "manage.py", "--database", "default") == (
        ["default"],
        0,
    )


def test_call_command_in_pooled_mode_without_direct_alias_runs() -> None:
    assert _run(POOL_ONLY, True) == (["default"], 0)


def test_command_line_with_direct_alias_still_rebinds() -> None:
    assert _run(POOLED_WITH_DIRECT, True, "manage.py") == (["default"], 1)


def test_unpooled_command_line_still_runs() -> None:
    assert _run(POOL_ONLY, False, "manage.py") == (["default"], 0)


def test_manage_py_migrate_refuses_and_echoes_no_value() -> None:
    env = _env(
        {
            **LOCAL_DEBUG,
            "DATABASE_URL": f"postgres://open:{DB_MARKER}@127.0.0.1:1/open-pool",
            "DATABASE_POOLED": "true",
        }
    )
    result = subprocess.run(
        [sys.executable, "manage.py", "migrate", "--noinput"],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "DATABASE_POOLED" in output
    assert "DIRECT_DATABASE_URL" in output
    assert DB_MARKER not in output
    assert "127.0.0.1" not in output
