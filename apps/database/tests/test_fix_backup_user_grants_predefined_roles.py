"""The backup grants file allows only read-only predefined roles (#67).

The membership check let through every predefined pg_* role it did not
name. pg_signal_backend can end the app's sessions, and pg_maintain
(Postgres 17 and later) can lock, VACUUM FULL, CLUSTER, and REINDEX every
table. The file now allows only pg_read_all_data, pg_read_all_stats,
pg_stat_scan_tables, and pg_monitor, and names any other role.

PUBLIC holding CREATE on the database also passed, and every role holds
what PUBLIC holds, so the backup role could create schemas. The file now
refuses it.
"""

import uuid

import pytest
from django.db import DatabaseError, connection, transaction

from apps.database.tests.test_backup_user_grants import _grants_sql

pytestmark = pytest.mark.django_db


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _role() -> str:
    name = f"open_backup_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN')
    return name


def _refusal(role: str) -> str:
    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(role))
    return str(excinfo.value)


def _exists(role: str) -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regrole(%s) IS NOT NULL", [role])
        return bool(cursor.fetchone()[0])


def test_pg_signal_backend_is_refused_by_name() -> None:
    backup = _role()
    _execute(f'GRANT pg_signal_backend TO "{backup}"')

    assert "pg_signal_backend" in _refusal(backup)


def test_pg_signal_backend_through_another_role_is_refused() -> None:
    mid = _role()
    backup = _role()
    _execute(f'GRANT pg_signal_backend TO "{mid}"')
    _execute(f'GRANT "{mid}" TO "{backup}"')

    message = _refusal(backup)

    assert "pg_signal_backend" in message or mid in message


def test_pg_maintain_is_refused_by_name() -> None:
    if not _exists("pg_maintain"):
        pytest.skip("this Postgres has no pg_maintain")
    backup = _role()
    _execute(f'GRANT pg_maintain TO "{backup}"')

    assert "pg_maintain" in _refusal(backup)


@pytest.mark.parametrize(
    "role",
    ["pg_read_all_data", "pg_read_all_stats", "pg_stat_scan_tables", "pg_monitor"],
)
def test_an_allowed_read_role_is_accepted(role: str) -> None:
    backup = _role()
    _execute(f'GRANT {role} TO "{backup}"')

    _execute(_grants_sql(backup))


def test_create_on_the_database_held_by_public_is_refused() -> None:
    backup = _role()
    _execute(f'GRANT CREATE ON DATABASE "{connection.settings_dict["NAME"]}" TO PUBLIC')

    message = _refusal(backup)

    assert "PUBLIC" in message
    assert "CREATE" in message
