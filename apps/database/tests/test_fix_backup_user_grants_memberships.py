"""The backup grants file refuses roles that would let open_backup write.

A backup role granted a role with write privileges, such as open_app,
passed every check and inherited INSERT, UPDATE, DELETE, and nextval. So
did one whose writes come from PUBLIC. The file now refuses a backup role
that is a member, directly or through another role, of any role but a
predefined pg_* role it does not already refuse, and refuses to run while
PUBLIC holds a write privilege on a table or sequence in public (#67).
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


def _writer() -> str:
    """A role shaped like open_app: it writes rows and moves sequences."""
    writer = _role()
    _execute(
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON django_content_type TO "{writer}"'
    )
    _execute(f'GRANT USAGE, SELECT ON django_content_type_id_seq TO "{writer}"')
    return writer


def test_a_member_of_a_writing_role_is_refused() -> None:
    writer = _writer()
    backup = _role()
    _execute(f'GRANT "{writer}" TO "{backup}"')

    assert writer in _refusal(backup)


def test_a_member_of_a_writing_role_through_another_role_is_refused() -> None:
    writer = _writer()
    mid = _role()
    backup = _role()
    _execute(f'GRANT "{writer}" TO "{mid}"')
    _execute(f'GRANT "{mid}" TO "{backup}"')

    message = _refusal(backup)

    assert mid in message or writer in message


def test_a_member_of_a_predefined_read_role_is_accepted() -> None:
    backup = _role()
    _execute(f'GRANT pg_read_all_stats TO "{backup}"')

    _execute(_grants_sql(backup))


@pytest.mark.parametrize(
    "grant",
    [
        "GRANT INSERT ON django_content_type TO PUBLIC",
        "GRANT DELETE ON django_content_type TO PUBLIC",
        "GRANT TRUNCATE ON django_content_type TO PUBLIC",
        "GRANT USAGE ON django_content_type_id_seq TO PUBLIC",
        "GRANT UPDATE ON django_content_type_id_seq TO PUBLIC",
    ],
)
def test_a_write_privilege_held_by_public_is_refused(grant: str) -> None:
    backup = _role()
    _execute(grant)

    message = _refusal(backup)

    assert "PUBLIC" in message
    assert "django_content_type" in message


def test_select_held_by_public_is_accepted() -> None:
    backup = _role()
    _execute("GRANT SELECT ON django_content_type TO PUBLIC")

    _execute(_grants_sql(backup))
