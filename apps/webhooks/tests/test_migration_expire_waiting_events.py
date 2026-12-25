"""No event from before sending existed is ever sent (#86, ADR 0136).

Partners were told that nothing is sent yet, and the first release that
sends must not flood them with old ratings. The data migration ends every
event that waits. The test runs inside the test transaction, which rolls
back, so the schema it migrates back and forward ends at the latest
migration again. Made-up data only.
"""

from collections.abc import Iterator

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.webhooks.models import WebhookEvent, WebhookEventStatus
from apps.webhooks.tests.factories import WebhookEventFactory

pytestmark = pytest.mark.django_db

BEFORE = [("webhooks", "0003_webhook_deliveries")]
AFTER = [("webhooks", "0004_expire_waiting_events")]


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def test_every_waiting_event_is_expired(executor: MigrationExecutor) -> None:
    waiting = WebhookEventFactory.create_batch(2)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor.migrate(BEFORE)
    executor.loader.build_graph()

    executor.migrate(AFTER)

    # As the table is after this migration: later columns do not exist yet.
    state = executor.loader.project_state(AFTER)
    old_model = state.apps.get_model("webhooks", "WebhookEvent")
    events = list(old_model.objects.order_by("pk"))
    assert [event.pk for event in events] == [event.pk for event in waiting]
    for event in events:
        assert event.status == WebhookEventStatus.EXPIRED
        assert event.next_attempt_at is None
        assert event.finished_at is not None
    # The factories write the latest columns.
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())
    assert WebhookEventFactory.create().status == WebhookEventStatus.PENDING


def test_an_empty_table_is_fine(executor: MigrationExecutor) -> None:
    executor.migrate(BEFORE)
    executor.loader.build_graph()

    executor.migrate(AFTER)

    assert not WebhookEvent.objects.exists()
