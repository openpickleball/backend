"""Changing an endpoint does not wait for a transaction that wrote an
event to it (#85, ADR 0135).

A replay is one long transaction, and it keeps its lock on each endpoint
until it commits. Meanwhile an update or a rotation must go through: it
also holds the application's row, which a suspension needs. Real
transactions, on two connections. Made-up data only.
"""

import threading
from collections.abc import Callable

import pytest
from django.db import connection, transaction

from apps.matches.models import Match
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.webhooks import services
from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventType
from apps.webhooks.outbox import record_match_event
from apps.webhooks.payloads import match_data
from apps.webhooks.tests.builders import endpoint_for

pytestmark = pytest.mark.django_db(transaction=True)


def _turn_off(application: PartnerApplication, code: str) -> None:
    services.update_endpoint(
        application, code, active=False, before_lookup=lambda: None
    )


def _rotate(application: PartnerApplication, code: str) -> None:
    services.rotate_secret(application, code)


# The task that runs once the change commits drops an event whose endpoint
# was turned off meanwhile, and keeps one whose secret was rotated.
@pytest.mark.parametrize(("change", "events_left"), [(_turn_off, 0), (_rotate, 1)])
def test_a_change_goes_through_while_a_transaction_holds_its_event(
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[PartnerApplication, str], None],
    events_left: int,
) -> None:
    # The audit table refuses the flush that ends this test.
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    application = approved_application()
    endpoint = endpoint_for(application)
    match: Match = MatchFactory.create(
        submitted_by_user=None, submitted_by_application=application
    )
    errors: list[BaseException] = []

    def other() -> None:
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                change(application, endpoint.public_code)
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    with transaction.atomic():
        record_match_event(WebhookEventType.MATCH_CONFIRMED, match, match_data(match))
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(timeout=20)
        assert not thread.is_alive()

    assert errors == []
    assert WebhookEvent.objects.count() == events_left
    changed = WebhookEndpoint.objects.get()
    assert (changed.disabled_at, changed.secret) != (
        endpoint.disabled_at,
        endpoint.secret,
    )
