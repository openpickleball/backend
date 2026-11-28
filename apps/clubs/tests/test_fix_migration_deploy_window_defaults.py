"""During a deploy, old code runs against the migrated schema (#372
review). ``Organizer.evidence_level`` has a database default, so the old
``create_organizer`` insert still works; the request's new columns have
none, so old code cannot insert a statement-only request after 0012.
Made-up data only."""

import pytest
from django.db import IntegrityError, connection, transaction

from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerFactory

pytestmark = pytest.mark.django_db


def test_an_organizer_insert_without_the_level_column_works() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO clubs_organizer (public_code, name) "
            "VALUES ('G-MADE-UP00', 'Made-up Old Code') RETURNING id"
        )
        (pk,) = cursor.fetchone()

    assert (
        Organizer.objects.filter(pk=pk).values_list("evidence_level", flat=True)[0]
        == ""
    )


def test_a_statement_only_request_insert_fails() -> None:
    organizer = OrganizerFactory.create()

    with (
        pytest.raises(IntegrityError),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO clubs_organizerverificationrequest "
            "(organizer_id, statement, created_at) VALUES (%s, 'Made-up.', now())",
            [organizer.pk],
        )
