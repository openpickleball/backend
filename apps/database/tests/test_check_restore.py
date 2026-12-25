"""check_restore checks a restored database (issue #67, ADR 0089).

The restore runbook (docs/runbooks/restore.md) runs it against a restored
copy. Each failure here is made inside the test's transaction, so it
rolls back.
"""

import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent

pytestmark = pytest.mark.django_db

AUDIT = AuditEvent._meta.db_table


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _run(*args: str) -> str:
    out = io.StringIO()
    call_command("check_restore", *args, stdout=out)
    return out.getvalue()


def _failure(*args: str) -> str:
    with pytest.raises(CommandError) as excinfo:
        _run(*args)
    return str(excinfo.value)


def test_a_complete_database_passes() -> None:
    out = _run()

    assert "migrations: ok" in out
    assert "tables: ok" in out
    assert "audit triggers: ok" in out


def test_it_prints_row_counts_and_never_a_row() -> None:
    user = UserFactory.create()

    out = _run()

    assert "accounts_user 1" in out.splitlines()
    assert f"{AUDIT} 0" in out.splitlines()
    assert user.email not in out


def test_a_nonempty_table_passes() -> None:
    UserFactory.create()

    out = _run("--nonempty", "accounts_user")

    assert "nonempty accounts_user: ok" in out


def test_an_empty_table_named_nonempty_fails() -> None:
    message = _failure("--nonempty", AUDIT)

    assert f"nonempty {AUDIT}" in message


def test_every_failed_check_is_named() -> None:
    _execute(f"ALTER TABLE {AUDIT} DISABLE TRIGGER audit_auditevent_no_truncate")

    message = _failure("--nonempty", AUDIT, "--nonempty", "accounts_user")

    assert "audit triggers" in message
    assert f"nonempty {AUDIT}" in message
    assert "nonempty accounts_user" in message


def test_a_table_name_that_is_not_a_model_table_fails() -> None:
    message = _failure("--nonempty", "made_up_not_a_table")

    assert "nonempty made_up_not_a_table" in message


def test_an_unapplied_migration_fails() -> None:
    _execute(
        "DELETE FROM django_migrations "
        "WHERE app = 'audit' AND name = '0002_append_only'"
    )

    message = _failure()

    assert "migrations" in message


def test_a_recorded_migration_the_code_lacks_fails() -> None:
    _execute(
        "INSERT INTO django_migrations (app, name, applied) "
        "VALUES ('audit', '9999_made_up', now())"
    )

    message = _failure()

    assert "migrations" in message


def test_a_missing_model_table_fails() -> None:
    _execute("ALTER TABLE accounts_user RENAME TO made_up_moved_away")

    message = _failure()

    assert "tables" in message


def test_a_missing_many_to_many_table_fails() -> None:
    _execute("ALTER TABLE accounts_user_groups RENAME TO made_up_moved_away")

    message = _failure()

    assert "tables" in message


@pytest.mark.parametrize(
    "trigger", ["audit_auditevent_no_update_delete", "audit_auditevent_no_truncate"]
)
def test_a_disabled_audit_trigger_fails(trigger: str) -> None:
    _execute(f"ALTER TABLE {AUDIT} DISABLE TRIGGER {trigger}")

    assert "audit triggers" in _failure()


def test_a_replica_only_audit_trigger_fails() -> None:
    _execute(
        f"ALTER TABLE {AUDIT} ENABLE REPLICA TRIGGER audit_auditevent_no_update_delete"
    )

    assert "audit triggers" in _failure()


def test_a_missing_audit_trigger_fails() -> None:
    _execute(f"DROP TRIGGER audit_auditevent_no_truncate ON {AUDIT}")

    assert "audit triggers" in _failure()


def test_an_audit_trigger_calling_another_function_fails() -> None:
    _execute(
        "CREATE FUNCTION made_up_allow_all() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RETURN NULL; END; $$"
    )
    _execute(f"DROP TRIGGER audit_auditevent_no_update_delete ON {AUDIT}")
    _execute(
        "CREATE TRIGGER audit_auditevent_no_update_delete "
        f"BEFORE UPDATE OR DELETE ON {AUDIT} "
        "FOR EACH ROW EXECUTE FUNCTION made_up_allow_all()"
    )

    assert "audit triggers" in _failure()
