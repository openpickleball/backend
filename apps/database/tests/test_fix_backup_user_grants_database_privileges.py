"""Each run of the backup grants file starts from nothing on the database.

The file revoked the backup role's grants on schema public, its tables,
and its sequences, but not on the database itself, so an earlier GRANT
CREATE or TEMPORARY ON DATABASE survived a run (#67).
"""

import uuid

import pytest
from django.db import connection

from apps.database.tests.test_backup_user_grants import _grants_sql

pytestmark = pytest.mark.django_db


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _has(role: str, privilege: str) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT has_database_privilege(%s, current_database(), %s)",
            [role, privilege],
        )
        row = cursor.fetchone()
    assert row is not None
    return bool(row[0])


@pytest.mark.parametrize("privilege", ["CREATE", "TEMPORARY"])
def test_a_database_privilege_granted_earlier_does_not_survive(privilege: str) -> None:
    backup = f"open_backup_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{backup}" NOLOGIN')
    _execute(
        "DO $$ BEGIN EXECUTE format('GRANT %s ON DATABASE %I TO %I', "
        f"'{privilege}', current_database(), '{backup}'); END $$"
    )
    # TEMPORARY is also granted to PUBLIC by default; take that away so
    # the role's own grant is what the check sees.
    _execute(
        "DO $$ BEGIN EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', "
        "current_database()); END $$"
    )
    assert _has(backup, privilege)

    _execute(_grants_sql(backup))

    assert not _has(backup, privilege)
    assert _has(backup, "CONNECT")
