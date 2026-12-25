"""The runtime database user's grants (issue #103, ADR 0087).

``docs/runbooks/app-user-grants.sql`` is run by hand as the owner (the
migration user) to give the app user least privilege. These tests run
that exact file against the test database for a throwaway role, then act
as that role with ``SET LOCAL ROLE``. Everything, the role included, rolls
back with the test's transaction.
"""

import uuid
from pathlib import Path

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError, ProgrammingError, connection, transaction

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event

pytestmark = pytest.mark.django_db

SQL_FILE = Path(__file__).resolve().parents[3] / "docs/runbooks/app-user-grants.sql"
APP_USER_LITERAL = "'open_app'"
AUDIT = AuditEvent._meta.db_table
# SQLSTATE insufficient_privilege.
INSUFFICIENT_PRIVILEGE = "42501"


def _grants_sql(role: str) -> str:
    sql = SQL_FILE.read_text()
    # The role name is set in exactly one place, so a deployment edits one line.
    assert sql.count(APP_USER_LITERAL) == 1
    return sql.replace(APP_USER_LITERAL, f"'{role}'")


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


@pytest.fixture
def role() -> str:
    """Create a throwaway role and grant it through the file.

    SET LOCAL ROLE and the role itself end with the test's transaction.
    """
    name = f"open_app_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN')
    _execute(_grants_sql(name))
    return name


def _act_as(role: str) -> None:
    _execute(f'SET LOCAL ROLE "{role}"')


def _assert_refused(sql: str) -> None:
    """Run sql in a savepoint and check Postgres refused it for privilege."""
    with pytest.raises(ProgrammingError) as excinfo, transaction.atomic():
        _execute(sql)
    cause = excinfo.value.__cause__
    assert getattr(cause, "sqlstate", None) == INSUFFICIENT_PRIVILEGE
    # A privilege error, not the append-only trigger's.
    assert "append-only" not in str(excinfo.value)


def test_the_file_names_the_app_user_once() -> None:
    assert SQL_FILE.read_text().count(APP_USER_LITERAL) == 1


def test_the_role_reads_and_writes_ordinary_tables(role: str) -> None:
    _act_as(role)

    created = ContentType.objects.create(app_label="grants_test", model="made_up")
    ContentType.objects.filter(pk=created.pk).update(model="made_up_two")
    assert ContentType.objects.get(pk=created.pk).model == "made_up_two"
    ContentType.objects.filter(pk=created.pk).delete()
    assert not ContentType.objects.filter(pk=created.pk).exists()


def test_the_role_inserts_and_reads_audit_events(role: str) -> None:
    target = UserFactory.create()
    _act_as(role)

    record_event(action=AuditAction.ADMIN_ADD, target=target)

    assert AuditEvent.objects.count() == 1


@pytest.mark.parametrize(
    "sql",
    [
        f"UPDATE {AUDIT} SET reason = 'changed'",  # noqa: S608 - the table name is a constant
        f"DELETE FROM {AUDIT}",  # noqa: S608 - the table name is a constant
        f"TRUNCATE {AUDIT}",
        f"ALTER TABLE {AUDIT} DISABLE TRIGGER ALL",
        f"ALTER TABLE {AUDIT} ADD COLUMN made_up integer",
        f"DROP TABLE {AUDIT}",
        "DROP TABLE django_content_type",
        "TRUNCATE django_content_type",
        "CREATE TABLE public.made_up_grants_test (i integer)",
    ],
)
def test_the_role_cannot_change_audit_rows_or_the_schema(role: str, sql: str) -> None:
    record_event(action=AuditAction.ADMIN_ADD, target=UserFactory.create())
    _act_as(role)

    _assert_refused(sql)


def test_tables_the_owner_creates_later_are_granted(role: str) -> None:
    # The owner (this connection's own role) creates a table after the file
    # ran, as a later migration would.
    _execute("CREATE TABLE public.made_up_later (id serial PRIMARY KEY, i integer)")
    _act_as(role)

    _execute("INSERT INTO public.made_up_later (i) VALUES (1)")
    _execute("UPDATE public.made_up_later SET i = 2")
    _execute("DELETE FROM public.made_up_later")


def test_running_the_file_twice_changes_nothing(role: str) -> None:
    _execute(_grants_sql(role))
    _act_as(role)

    _assert_refused(f"UPDATE {AUDIT} SET reason = 'changed'")  # noqa: S608 - the table name is a constant
    record_event(action=AuditAction.ADMIN_ADD, target=UserFactory.create())
    assert AuditEvent.objects.count() == 1


def test_the_file_refuses_a_missing_role() -> None:
    with pytest.raises(DatabaseError), transaction.atomic():
        _execute(_grants_sql(f"open_app_missing_{uuid.uuid4().hex[:12]}"))


def test_the_file_refuses_a_role_that_owns_a_table() -> None:
    name = f"open_app_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN')
    _execute("CREATE TABLE public.made_up_owned (i integer)")
    _execute(f'ALTER TABLE public.made_up_owned OWNER TO "{name}"')

    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(name))
    assert "owns" in str(excinfo.value)
