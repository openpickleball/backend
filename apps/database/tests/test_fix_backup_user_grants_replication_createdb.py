"""The backup grants file refuses REPLICATION and CREATEDB (#67).

A backup role with REPLICATION can stream the whole cluster, and one
with CREATEDB can make databases; neither belongs on a read-only dump
user. REPLICATION reached through membership is refused like the other
strong attributes.
"""

import uuid

import pytest
from django.db import DatabaseError, connection, transaction

from apps.database.tests.test_backup_user_grants import _grants_sql

pytestmark = pytest.mark.django_db


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _role(attributes: str = "") -> str:
    name = f"open_backup_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN {attributes}')
    return name


def _refusal(role: str) -> str:
    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(role))
    return str(excinfo.value)


@pytest.mark.parametrize("attribute", ["REPLICATION", "CREATEDB"])
def test_a_backup_role_with_the_attribute_is_refused(attribute: str) -> None:
    assert attribute in _refusal(_role(attribute))


def test_replication_reached_through_membership_is_refused() -> None:
    strong = _role("REPLICATION")
    backup = _role()
    _execute(f'GRANT "{strong}" TO "{backup}"')

    message = _refusal(backup)

    assert strong in message
    assert "REPLICATION" in message
