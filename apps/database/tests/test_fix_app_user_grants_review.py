"""Review fixes for the grants file's guards (issue #103, ADR 0087).

- Run by a role that does not own the database (doadmin, say), the file
  only warned, exited 0, and set default privileges for the wrong role.
- An app role that is a member of the owner, of a role that owns a table
  or function in public, or of pg_write_all_data, or that has CREATEROLE,
  could get past the grants. The file refuses each.
- "Start from nothing" left a wider default privilege in place, so a
  stale GRANT ALL default survived a rerun.
"""

import uuid

import pytest
from django.db import DatabaseError, connection, transaction

from apps.database.tests.test_app_user_grants import _grants_sql

pytestmark = pytest.mark.django_db


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _role(attributes: str = "") -> str:
    name = f"open_app_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN {attributes}')
    return name


def _assert_file_refused(role: str, *words: str) -> None:
    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(role))
    for word in words:
        assert word in str(excinfo.value)


def _privileges(role: str, table: str) -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = %s AND table_schema = 'public' AND table_name = %s "
            "ORDER BY privilege_type",
            [role, table],
        )
        return [row[0] for row in cursor.fetchall()]


def test_a_role_that_does_not_own_the_database_is_refused() -> None:
    app = _role()
    runner = _role("CREATEROLE")
    _execute(f'SET LOCAL ROLE "{runner}"')

    _assert_file_refused(app, "does not own")


def test_an_app_role_that_is_a_member_of_the_owner_is_refused() -> None:
    app = _role()
    _execute(
        f"DO $$ BEGIN EXECUTE format('GRANT %I TO %I', current_user, '{app}'); END $$"
    )

    _assert_file_refused(app, "member")


def test_an_app_role_that_is_a_member_of_a_table_owner_is_refused() -> None:
    app = _role()
    other = _role()
    _execute("CREATE TABLE public.made_up_other_owned (i integer)")
    _execute(f'ALTER TABLE public.made_up_other_owned OWNER TO "{other}"')
    _execute(f'GRANT "{other}" TO "{app}"')

    _assert_file_refused(app, "owns")


def test_an_app_role_that_is_a_member_of_a_function_owner_is_refused() -> None:
    app = _role()
    other = _role()
    _execute(
        "CREATE FUNCTION public.made_up_owned_function() RETURNS integer "
        "LANGUAGE sql AS 'SELECT 1'"
    )
    _execute(f'ALTER FUNCTION public.made_up_owned_function() OWNER TO "{other}"')
    _execute(f'GRANT "{other}" TO "{app}"')

    _assert_file_refused(app, "owns")


def test_an_app_role_that_writes_all_data_is_refused() -> None:
    app = _role()
    _execute(f'GRANT pg_write_all_data TO "{app}"')

    _assert_file_refused(app, "pg_write_all_data")


def test_an_app_role_with_createrole_is_refused() -> None:
    app = _role("CREATEROLE")

    _assert_file_refused(app, "CREATEROLE")


def test_a_rerun_removes_a_wider_default_privilege() -> None:
    app = _role()
    _execute(
        "DO $$ BEGIN EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN "
        "SCHEMA public GRANT ALL ON TABLES TO %I', current_user, "
        f"'{app}'); END $$"
    )

    _execute(_grants_sql(app))
    _execute("CREATE TABLE public.made_up_after_rerun (i integer)")

    assert _privileges(app, "made_up_after_rerun") == [
        "DELETE",
        "INSERT",
        "SELECT",
        "UPDATE",
    ]
