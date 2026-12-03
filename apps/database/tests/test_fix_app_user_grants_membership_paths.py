"""The grants file follows every membership path, and names it fairly.

A refusal for a role reached through another role named the far role and
said "revoke that membership", but there was no such direct grant. The
file also let an app role reach the server file and program roles
(issue #103, ADR 0087).
"""

import uuid

import pytest
from django.db import DatabaseError, connection, transaction

from apps.database.tests.test_app_user_grants import _grants_sql

pytestmark = pytest.mark.django_db

PATH_WORDS = ("directly or through another role", "revoke the grant that leads to it")


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _role(attributes: str = "") -> str:
    name = f"open_app_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN {attributes}')
    return name


def _refusal(app: str) -> str:
    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(app))
    return str(excinfo.value)


def _server_version() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SHOW server_version_num")
        row = cursor.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("attribute", ["SUPERUSER", "BYPASSRLS", "CREATEROLE"])
def test_a_strong_role_reached_through_another_role_is_refused(attribute: str) -> None:
    strong = _role(attribute)
    mid = _role()
    app = _role()
    _execute(f'GRANT "{strong}" TO "{mid}"')
    _execute(f'GRANT "{mid}" TO "{app}"')

    message = _refusal(app)

    assert strong in message
    for words in PATH_WORDS:
        assert words in message


def test_a_strong_role_granted_without_inherit_or_set_is_refused() -> None:
    if _server_version() < 160000:
        pytest.skip("INHERIT and SET grant options need Postgres 16")
    strong = _role("SUPERUSER")
    app = _role()
    _execute(f'GRANT "{strong}" TO "{app}" WITH INHERIT FALSE, SET FALSE')

    message = _refusal(app)

    assert strong in message


@pytest.mark.parametrize(
    "server_role",
    ["pg_execute_server_program", "pg_write_server_files", "pg_read_server_files"],
)
def test_a_server_role_is_refused(server_role: str) -> None:
    app = _role()
    _execute(f'GRANT "{server_role}" TO "{app}"')

    message = _refusal(app)

    assert server_role in message
    for words in PATH_WORDS:
        assert words in message


def test_a_server_role_reached_through_another_role_is_refused() -> None:
    mid = _role()
    app = _role()
    _execute(f'GRANT "pg_execute_server_program" TO "{mid}"')
    _execute(f'GRANT "{mid}" TO "{app}"')

    message = _refusal(app)

    assert "pg_execute_server_program" in message


def test_a_server_role_granted_without_inherit_or_set_is_refused() -> None:
    if _server_version() < 160000:
        pytest.skip("INHERIT and SET grant options need Postgres 16")
    app = _role()
    _execute(f'GRANT "pg_read_server_files" TO "{app}" WITH INHERIT FALSE, SET FALSE')

    message = _refusal(app)

    assert "pg_read_server_files" in message
