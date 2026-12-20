"""The off-platform backup user's grants (issue #67, ADR 0089).

``docs/runbooks/backup-user-grants.sql`` is run by hand as the owner (the
migration user) to give the backup user read-only access: what pg_dump
needs and nothing that writes. These tests run that exact file against
the test database for a throwaway role, then act as that role with
``SET LOCAL ROLE``. Everything, the role included, rolls back with the
test's transaction.
"""

import uuid
from pathlib import Path

import pytest
from django.db import DatabaseError, ProgrammingError, connection, transaction

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event

pytestmark = pytest.mark.django_db

SQL_FILE = Path(__file__).resolve().parents[3] / "docs/runbooks/backup-user-grants.sql"
BACKUP_USER_LITERAL = "'open_backup'"
AUDIT = AuditEvent._meta.db_table
# SQLSTATE insufficient_privilege.
INSUFFICIENT_PRIVILEGE = "42501"
PATH_WORDS = ("directly or through another role", "revoke the grant that leads to it")


def _grants_sql(role: str) -> str:
    sql = SQL_FILE.read_text()
    # The role name is set in exactly one place, so a deployment edits one line.
    assert sql.count(BACKUP_USER_LITERAL) == 1
    return sql.replace(BACKUP_USER_LITERAL, f"'{role}'")


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _rows(sql: str) -> list[tuple[object, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return list(cursor.fetchall())


def _role(attributes: str = "") -> str:
    name = f"open_backup_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN {attributes}')
    return name


@pytest.fixture
def role() -> str:
    """Create a throwaway role and grant it through the file."""
    name = _role()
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


def _refusal(role: str) -> str:
    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(role))
    return str(excinfo.value)


def _public_relations(kinds: str) -> list[str]:
    return [
        str(row[0])
        for row in _rows(
            "SELECT c.relname FROM pg_class c "  # noqa: S608 - callers pass fixed relation kinds
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE n.nspname = 'public' AND c.relkind IN ({kinds}) "
            "ORDER BY c.relname"
        )
    ]


def _a_sequence() -> str:
    sequences = _public_relations("'S'")
    assert sequences
    return sequences[0]


def _server_version() -> int:
    (row,) = _rows("SHOW server_version_num")
    return int(str(row[0]))


def test_the_file_names_the_backup_user_once() -> None:
    assert SQL_FILE.read_text().count(BACKUP_USER_LITERAL) == 1


def test_the_role_reads_every_table_and_sequence(role: str) -> None:
    record_event(action=AuditAction.ADMIN_ADD, target=UserFactory.create())
    tables = _public_relations("'r', 'p'")
    sequences = _public_relations("'S'")
    assert AUDIT in tables
    assert sequences
    _act_as(role)

    for table in tables:
        _execute(f'SELECT * FROM public."{table}" LIMIT 1')  # noqa: S608 - table names from the test database
    for sequence in sequences:
        # What pg_dump reads to restore a sequence's position.
        _execute(f'SELECT last_value, is_called FROM public."{sequence}"')  # noqa: S608 - sequence names from the test database
    assert AuditEvent.objects.count() == 1


def test_tables_the_owner_creates_later_are_readable(role: str) -> None:
    # The owner (this connection's own role) creates a table after the file
    # ran, as a later migration would.
    _execute("CREATE TABLE public.made_up_later (id serial PRIMARY KEY, i integer)")
    _execute("INSERT INTO public.made_up_later (i) VALUES (1)")
    _act_as(role)

    assert _rows("SELECT i FROM public.made_up_later") == [(1,)]
    _execute("SELECT last_value FROM public.made_up_later_id_seq")
    _assert_refused("INSERT INTO public.made_up_later (i) VALUES (2)")
    _assert_refused("SELECT nextval('public.made_up_later_id_seq')")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO django_content_type (app_label, model) VALUES ('made', 'up')",
        "UPDATE django_content_type SET model = 'changed'",
        "DELETE FROM django_content_type",
        "TRUNCATE django_content_type",
        f"INSERT INTO {AUDIT} (action) VALUES ('made_up')",  # noqa: S608 - the table name is a constant
        f"UPDATE {AUDIT} SET reason = 'changed'",  # noqa: S608 - the table name is a constant
        f"DELETE FROM {AUDIT}",  # noqa: S608 - the table name is a constant
        f"TRUNCATE {AUDIT}",
        f"ALTER TABLE {AUDIT} DISABLE TRIGGER ALL",
        "DROP TABLE django_content_type",
        "CREATE TABLE public.made_up_backup_test (i integer)",
        "LOCK TABLE django_content_type IN EXCLUSIVE MODE",
    ],
)
def test_the_role_cannot_write(role: str, sql: str) -> None:
    record_event(action=AuditAction.ADMIN_ADD, target=UserFactory.create())
    _act_as(role)

    _assert_refused(sql)


def test_the_role_cannot_move_a_sequence(role: str) -> None:
    sequence = _a_sequence()
    _act_as(role)

    _assert_refused(f"SELECT nextval('public.\"{sequence}\"')")
    _assert_refused(f"SELECT setval('public.\"{sequence}\"', 1000)")


def test_the_role_holds_only_select(role: str) -> None:
    table_privileges = _rows(
        "SELECT DISTINCT privilege_type FROM information_schema.role_table_grants "  # noqa: S608 - the role is this test's own
        f"WHERE grantee = '{role}' AND table_schema = 'public'"
    )
    assert table_privileges == [("SELECT",)]
    (row,) = _rows(
        f"SELECT has_schema_privilege('{role}', 'public', 'CREATE'), "
        f"has_schema_privilege('{role}', 'public', 'USAGE')"
    )
    assert row == (False, True)
    sequence = _a_sequence()
    (row,) = _rows(
        f"SELECT has_sequence_privilege('{role}', 'public.\"{sequence}\"', 'USAGE'), "
        f"has_sequence_privilege('{role}', 'public.\"{sequence}\"', 'UPDATE'), "
        f"has_sequence_privilege('{role}', 'public.\"{sequence}\"', 'SELECT')"
    )
    assert row == (False, False, True)


def test_running_the_file_twice_changes_nothing(role: str) -> None:
    _execute(_grants_sql(role))
    _act_as(role)

    _execute("SELECT count(*) FROM django_content_type")
    _assert_refused("DELETE FROM django_content_type")


def test_a_rerun_removes_a_wider_grant_and_default_privilege() -> None:
    backup = _role()
    _execute(f'GRANT INSERT, UPDATE ON django_content_type TO "{backup}"')
    _execute(
        "DO $$ BEGIN EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN "
        "SCHEMA public GRANT ALL ON TABLES TO %I', current_user, "
        f"'{backup}'); END $$"
    )
    _execute(f'GRANT CREATE ON SCHEMA public TO "{backup}"')

    _execute(_grants_sql(backup))
    _execute("CREATE TABLE public.made_up_after_rerun (i integer)")
    _act_as(backup)

    _assert_refused(
        "INSERT INTO django_content_type (app_label, model) VALUES ('a', 'b')"
    )
    _assert_refused("INSERT INTO public.made_up_after_rerun (i) VALUES (1)")
    _assert_refused("CREATE TABLE public.made_up_backup_create (i integer)")


# Refusals ------------------------------------------------------------------


def test_the_file_refuses_a_missing_role() -> None:
    message = _refusal(f"open_backup_missing_{uuid.uuid4().hex[:12]}")

    assert "does not exist" in message


def test_the_file_refuses_a_runner_that_does_not_own_the_database() -> None:
    backup = _role()
    runner = _role("CREATEROLE")
    _execute(f'SET LOCAL ROLE "{runner}"')

    assert "does not own" in _refusal(backup)


def test_the_file_refuses_the_owner_as_the_backup_role() -> None:
    (row,) = _rows("SELECT current_user")

    assert "not as" in _refusal(str(row[0]))


@pytest.mark.parametrize(
    ("attribute", "words"),
    [
        ("SUPERUSER", "superuser"),
        ("BYPASSRLS", "row security"),
        ("CREATEROLE", "CREATEROLE"),
    ],
)
def test_the_file_refuses_a_strong_role(attribute: str, words: str) -> None:
    assert words in _refusal(_role(attribute))


@pytest.mark.parametrize("attribute", ["SUPERUSER", "BYPASSRLS", "CREATEROLE"])
def test_the_file_refuses_a_strong_role_reached_through_another(
    attribute: str,
) -> None:
    strong = _role(attribute)
    mid = _role()
    backup = _role()
    _execute(f'GRANT "{strong}" TO "{mid}"')
    _execute(f'GRANT "{mid}" TO "{backup}"')

    message = _refusal(backup)

    assert strong in message
    for words in PATH_WORDS:
        assert words in message


def test_the_file_refuses_a_strong_role_granted_without_inherit_or_set() -> None:
    if _server_version() < 160000:
        pytest.skip("INHERIT and SET grant options need Postgres 16")
    strong = _role("SUPERUSER")
    backup = _role()
    _execute(f'GRANT "{strong}" TO "{backup}" WITH INHERIT FALSE, SET FALSE')

    assert strong in _refusal(backup)


def test_the_file_refuses_a_member_of_the_owner() -> None:
    backup = _role()
    _execute(
        "DO $$ BEGIN EXECUTE format('GRANT %I TO %I', current_user, "
        f"'{backup}'); END $$"
    )

    # The test database's owner may itself be a superuser, which the
    # membership check names first; either way the file refuses.
    assert "member of" in _refusal(backup)


def test_the_file_refuses_a_role_that_owns_a_table() -> None:
    backup = _role()
    _execute("CREATE TABLE public.made_up_owned (i integer)")
    _execute(f'ALTER TABLE public.made_up_owned OWNER TO "{backup}"')

    assert "owns" in _refusal(backup)


def test_the_file_refuses_a_member_of_a_table_owner() -> None:
    backup = _role()
    other = _role()
    _execute("CREATE TABLE public.made_up_other_owned (i integer)")
    _execute(f'ALTER TABLE public.made_up_other_owned OWNER TO "{other}"')
    _execute(f'GRANT "{other}" TO "{backup}"')

    assert "owns" in _refusal(backup)


def test_the_file_refuses_a_member_of_a_function_owner() -> None:
    backup = _role()
    other = _role()
    _execute(
        "CREATE FUNCTION public.made_up_owned_function() RETURNS integer "
        "LANGUAGE sql AS 'SELECT 1'"
    )
    _execute(f'ALTER FUNCTION public.made_up_owned_function() OWNER TO "{other}"')
    _execute(f'GRANT "{other}" TO "{backup}"')

    assert "owns" in _refusal(backup)


def test_the_file_refuses_a_member_of_pg_write_all_data() -> None:
    mid = _role()
    backup = _role()
    _execute(f'GRANT pg_write_all_data TO "{mid}"')
    _execute(f'GRANT "{mid}" TO "{backup}"')

    assert "pg_write_all_data" in _refusal(backup)


@pytest.mark.parametrize(
    "server_role",
    ["pg_execute_server_program", "pg_write_server_files", "pg_read_server_files"],
)
def test_the_file_refuses_a_server_role(server_role: str) -> None:
    mid = _role()
    backup = _role()
    _execute(f'GRANT "{server_role}" TO "{mid}"')
    _execute(f'GRANT "{mid}" TO "{backup}"')

    message = _refusal(backup)

    assert server_role in message
    for words in PATH_WORDS:
        assert words in message
