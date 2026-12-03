"""The grants file runs before the first migrate (issue #103, ADR 0087).

The owner runs ``docs/runbooks/app-user-grants.sql`` once before the first
deploy, when no table exists yet, so its default privileges cover the
tables the first ``migrate`` creates, and again after it for the audit
table. With no ``audit_auditevent`` table, the file must succeed and
still set the default privileges.
"""

import uuid

import pytest
from django.db import connection

from apps.database.tests.test_app_user_grants import _grants_sql

pytestmark = pytest.mark.django_db


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def test_the_file_runs_before_the_audit_table_exists() -> None:
    name = f"open_app_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN')
    # As before the first migrate: no audit table. The rename rolls back
    # with the test's transaction.
    _execute("ALTER TABLE public.audit_auditevent RENAME TO made_up_audit_away")

    _execute(_grants_sql(name))

    # A table the owner creates afterwards, as the first migrate would, is
    # granted to the role through default privileges.
    _execute("CREATE TABLE public.made_up_after_grants (i integer)")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = %s AND table_schema = 'public' "
            "AND table_name = 'made_up_after_grants' ORDER BY privilege_type",
            [name],
        )
        privileges = [row[0] for row in cursor.fetchall()]

    assert privileges == ["DELETE", "INSERT", "SELECT", "UPDATE"]
