"""The bulk request's lock order rests on deferred foreign keys (#72).

The bulk endpoint inserts its Submission Batch in the transaction of its
first recorded match, before ``record_match`` takes its locks. That adds
no lock before them only because the batch's foreign key to the Partner
Application, like the match's, is checked at commit (Django creates
Postgres foreign keys ``DEFERRABLE INITIALLY DEFERRED``). A migration that
made either immediate would move that key share lock ahead of
``record_match``'s locks, so this test fails first.
"""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("matches_submissionbatch", "submitted_by_application_id"),
        ("matches_match", "submitted_by_application_id"),
        ("matches_match", "submission_batch_id"),
    ],
)
def test_the_foreign_key_is_deferred_to_commit(table: str, column: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT con.condeferrable, con.condeferred
            FROM pg_constraint con
            JOIN pg_attribute att
              ON att.attrelid = con.conrelid AND att.attnum = ANY (con.conkey)
            WHERE con.contype = 'f'
              AND con.conrelid = %s::regclass
              AND att.attname = %s
            """,
            [table, column],
        )
        rows = cursor.fetchall()

    assert rows == [(True, True)]
