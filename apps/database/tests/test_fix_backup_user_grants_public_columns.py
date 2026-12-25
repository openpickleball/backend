"""The backup grants file refuses PUBLIC's column privileges (#67).

The PUBLIC check read only table privileges, so a column grant such as
GRANT UPDATE (name) ON a table TO PUBLIC passed, and every role, the
backup role included, could write that column. The file now refuses
PUBLIC holding any column privilege other than SELECT in public.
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


@pytest.mark.parametrize("privilege", ["UPDATE", "INSERT", "REFERENCES"])
def test_a_column_write_held_by_public_is_refused(privilege: str) -> None:
    backup = _role()
    _execute(f"GRANT {privilege} (model) ON django_content_type TO PUBLIC")

    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(backup))

    assert "PUBLIC" in str(excinfo.value)
    assert "django_content_type" in str(excinfo.value)


def test_a_column_select_held_by_public_is_accepted() -> None:
    backup = _role()
    _execute("GRANT SELECT (model) ON django_content_type TO PUBLIC")

    _execute(_grants_sql(backup))
