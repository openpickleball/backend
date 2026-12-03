"""The grants file checks attributes the app role reaches through membership.

SUPERUSER, BYPASSRLS, and CREATEROLE were checked on the app role itself
only, so an app role granted a role that has one of them got past the
file and could then SET ROLE to it (issue #103, ADR 0087).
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


@pytest.mark.parametrize("attribute", ["SUPERUSER", "BYPASSRLS", "CREATEROLE"])
def test_an_attribute_reached_through_membership_is_refused(attribute: str) -> None:
    strong = _role(attribute)
    app = _role()
    _execute(f'GRANT "{strong}" TO "{app}"')

    with pytest.raises(DatabaseError) as excinfo, transaction.atomic():
        _execute(_grants_sql(app))

    assert strong in str(excinfo.value)
