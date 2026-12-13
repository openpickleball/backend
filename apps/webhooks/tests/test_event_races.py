"""An event written while its endpoint changes (#85), in real transactions
on two connections. A change to a match or a rating must never fail, or
deadlock, because of an endpoint. Made-up data only."""

import threading
import time
from collections.abc import Callable
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.matches.models import Match
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.webhooks import outbox, services
from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventType
from apps.webhooks.outbox import record_match_event
from apps.webhooks.payloads import match_data
from apps.webhooks.tests.builders import endpoint_for

pytestmark = pytest.mark.django_db(transaction=True)

HOLD_SECONDS = 1.0


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the flush that ends a real transaction's
    test, so these tests record nothing."""
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)


@pytest.fixture(autouse=True)
def _nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests time the change itself. Tests run a task at once, in the
    same thread, so without this the time to send the event would count
    too (#86, ``test_delivery_races.py``)."""
    monkeypatch.setattr(outbox, "_enqueue", lambda event_id: None)


@pytest.fixture
def application() -> PartnerApplication:
    return approved_application()


@pytest.fixture
def match(application: PartnerApplication) -> Match:
    made: Match = MatchFactory.create(
        submitted_by_user=None, submitted_by_application=application
    )
    return made


def _emit(match: Match) -> None:
    with transaction.atomic():
        record_match_event(WebhookEventType.MATCH_CONFIRMED, match, match_data(match))


def _waited(first: Callable[[], object], second: Callable[[], object]) -> float:
    """Run ``first`` on another connection, which holds its locks for
    ``HOLD_SECONDS``, and ``second`` here meanwhile. How long it took."""
    held = threading.Event()
    errors: list[BaseException] = []

    def other() -> None:
        try:
            with transaction.atomic():
                first()
                held.set()
                time.sleep(HOLD_SECONDS)
        except BaseException as error:
            errors.append(error)
            held.set()
        finally:
            connection.close()

    thread = threading.Thread(target=other)
    thread.start()
    assert held.wait(timeout=10)
    started = time.monotonic()
    try:
        second()
    finally:
        waited = time.monotonic() - started
        thread.join(timeout=30)
    assert errors == []
    return waited


def test_an_endpoint_deleted_meanwhile_does_not_fail_the_change(
    application: PartnerApplication, match: Match
) -> None:
    endpoint = endpoint_for(application)
    kept = endpoint_for(application)

    waited = _waited(
        lambda: services.delete_endpoint(application, endpoint.public_code),
        lambda: _emit(match),
    )

    assert waited > HOLD_SECONDS / 2
    assert [event.endpoint for event in WebhookEvent.objects.all()] == [kept]


def test_an_endpoint_turned_off_meanwhile_does_not_keep_its_event(
    application: PartnerApplication, match: Match
) -> None:
    """The change does not wait for the owner, so it can still write the
    event. The check before sending then drops it."""
    endpoint = endpoint_for(application)

    waited = _waited(
        lambda: services.update_endpoint(
            application,
            endpoint.public_code,
            active=False,
            before_lookup=lambda: None,
        ),
        lambda: _emit(match),
    )

    assert waited < HOLD_SECONDS / 2
    event = WebhookEvent.objects.get()
    assert outbox.recheck_event(event.pk) is False
    assert WebhookEvent.objects.count() == 0


def test_a_delete_waits_for_the_change_and_takes_its_event(
    application: PartnerApplication, match: Match
) -> None:
    endpoint = endpoint_for(application)

    waited = _waited(
        lambda: _emit(match),
        lambda: services.delete_endpoint(application, endpoint.public_code),
    )

    assert waited > HOLD_SECONDS / 2
    assert WebhookEndpoint.objects.count() == 0
    assert WebhookEvent.objects.count() == 0


def test_two_changes_never_wait_for_each_other(
    application: PartnerApplication, match: Match
) -> None:
    endpoint_for(application)
    endpoint_for(application)
    other: Match = MatchFactory.create(
        submitted_by_user=None, submitted_by_application=application
    )

    waited = _waited(lambda: _emit(match), lambda: _emit(other))

    assert waited < HOLD_SECONDS / 2
    assert WebhookEvent.objects.count() == 4


def test_the_sweep_skips_an_event_another_transaction_holds(
    application: PartnerApplication, match: Match
) -> None:
    endpoint_for(application)
    _emit(match)
    WebhookEvent.objects.update(created_at=timezone.now() - timedelta(days=400))
    deleted: list[int] = []

    waited = _waited(
        lambda: list(WebhookEvent.objects.select_for_update()),
        lambda: deleted.append(outbox.sweep_events()),
    )

    assert waited < HOLD_SECONDS / 2
    assert deleted == [0]
    assert outbox.sweep_events() == 1
