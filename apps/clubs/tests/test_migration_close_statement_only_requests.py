"""The data migration closes every open statement-only request (#372).

A request made on the old form (ADR 0054) has a statement and no event
link. The new form needs at least one, so the migration closes each such
open request, with one ``organizer_verification_request.close`` Audit
Event (no actor, rule ``form_changed``), keeps the statement, and sends
no email. The test runs inside the test transaction, which rolls back,
so the schema it migrates back and forward ends at the latest migration
again. Made-up data only.
"""

from collections.abc import Iterator

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import OrganizerVerificationRequest
from apps.clubs.tests.factories import OrganizerFactory
from apps.emails.models import QueuedEmail

pytestmark = pytest.mark.django_db

BEFORE_CLOSE = [("clubs", "0011_organizer_evidence_level_and_more")]
AFTER_CLOSE = [("clubs", "0012_close_statement_only_requests")]
REASON = "The verification request form changed. Submit a new request on the new form."


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def _migrate_back_and_forward(
    executor: MigrationExecutor, rows: list[dict[str, object]]
) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor.migrate(BEFORE_CLOSE)
    old_apps = executor.loader.project_state(BEFORE_CLOSE).apps
    old_request = old_apps.get_model("clubs", "OrganizerVerificationRequest")
    for row in rows:
        old_request.objects.create(**row)
    executor.loader.build_graph()
    executor.migrate(AFTER_CLOSE)


def test_an_open_statement_only_request_is_closed_with_one_event(
    executor: MigrationExecutor,
) -> None:
    organizer = OrganizerFactory.create()

    _migrate_back_and_forward(
        executor,
        [{"organizer_id": organizer.pk, "statement": "Made-up weekly ladder."}],
    )

    request = OrganizerVerificationRequest.objects.get()
    assert request.closed_at is not None
    assert request.statement == "Made-up weekly ladder."
    [event] = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE
    )
    assert event.actor_user_id is None
    assert event.actor_application_id is None
    assert event.target_content_type == ContentType.objects.get_for_model(
        OrganizerVerificationRequest
    )
    assert event.target_object_id == str(request.pk)
    assert event.before == {"closed_at": None}
    assert event.after is not None
    assert set(event.after) == {"closed_at", "rule"}
    assert event.after["rule"] == "form_changed"
    assert event.after["closed_at"] is not None
    assert event.reason == REASON
    assert not QueuedEmail.objects.exists()


def test_closed_requests_and_requests_with_event_links_stay_as_they_are(
    executor: MigrationExecutor,
) -> None:
    closed_at = timezone.now()
    first, second = OrganizerFactory.create_batch(2)

    _migrate_back_and_forward(
        executor,
        [
            {
                "organizer_id": first.pk,
                "statement": "Made-up old ladder.",
                "closed_at": closed_at,
            },
            {
                "organizer_id": second.pk,
                "event_links": ["https://example.com/made-up-ladder"],
                "attests_honest_results": True,
                "attests_no_players_under_13": True,
                "attests_void_and_unverify": True,
            },
        ],
    )

    stored = dict(
        OrganizerVerificationRequest.objects.values_list("organizer_id", "closed_at")
    )
    assert stored == {first.pk: closed_at, second.pk: None}
    assert not AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE
    ).exists()


def test_an_empty_database_gets_nothing(executor: MigrationExecutor) -> None:
    _migrate_back_and_forward(executor, [])

    assert not OrganizerVerificationRequest.objects.exists()
    assert not AuditEvent.objects.exists()
