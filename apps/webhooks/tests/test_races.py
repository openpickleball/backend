"""Two requests at once on one application's endpoints (#84), in real
transactions on two connections: the limit holds, two rotations never
lose a secret, and a rotation that races a delete finds nothing."""

import threading
import time
from collections.abc import Callable

import pytest
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone

from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.webhooks import services
from apps.webhooks.models import WebhookEndpoint, WebhookEvent
from apps.webhooks.tests.factories import URL, WebhookEndpointFactory

pytestmark = pytest.mark.django_db(transaction=True)

HOLD_SECONDS = 1.0


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the flush that ends a real transaction's
    test, so these tests record nothing."""
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)


def _while_held(
    application: PartnerApplication,
    first: Callable[[], None],
    second: Callable[[], None],
) -> None:
    """Run ``first`` on another connection that holds the application's
    lock, and ``second`` here while it does."""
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
    assert waited > HOLD_SECONDS / 2


def _create(application: PartnerApplication) -> None:
    services.create_endpoint(
        application, url=URL, events=[WebhookEvent.MATCH_CONFIRMED]
    )


@override_settings(WEBHOOK_ENDPOINTS_PER_APPLICATION=1)
def test_two_creates_at_once_never_pass_the_limit() -> None:
    application = approved_application()

    def refused() -> None:
        with pytest.raises(services.LimitReached):
            _create(application)

    _while_held(application, lambda: _create(application), refused)

    assert WebhookEndpoint.objects.count() == 1


def test_two_rotations_at_once_keep_the_secret_the_second_replaced() -> None:
    endpoint = WebhookEndpointFactory.create()
    application = endpoint.application
    issued: list[str] = []

    def rotate() -> None:
        issued.append(services.rotate_secret(application, endpoint.public_code).secret)

    _while_held(application, rotate, rotate)

    stored = WebhookEndpoint.objects.get()
    assert services.signing_secrets(stored) == (issued[1], issued[0])


def test_a_rotation_that_races_a_delete_finds_nothing() -> None:
    endpoint = WebhookEndpointFactory.create()
    application = endpoint.application

    def refused() -> None:
        with pytest.raises(services.NotFound):
            services.rotate_secret(application, endpoint.public_code)

    _while_held(
        application,
        lambda: services.delete_endpoint(application, endpoint.public_code),
        refused,
    )

    assert not WebhookEndpoint.objects.exists()


def test_a_change_waits_for_a_suspension_and_is_refused() -> None:
    endpoint = WebhookEndpointFactory.create()
    application = endpoint.application

    def suspend() -> None:
        # As the approval service does: the row FOR UPDATE, then the write.
        locked = PartnerApplication.objects.select_for_update().get(pk=application.pk)
        locked.suspended_at = timezone.now()
        locked.save(update_fields=["suspended_at"])

    def refused() -> None:
        with pytest.raises(services.ApplicationNotApproved):
            services.rotate_secret(application, endpoint.public_code)

    _while_held(application, suspend, refused)

    assert WebhookEndpoint.objects.get().secret == endpoint.secret
