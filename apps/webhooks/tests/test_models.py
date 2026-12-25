"""The webhook endpoint row (#84): its code, encryption, and constraints."""

import base64
import secrets
from datetime import timedelta

import pytest
from django.contrib.admin import site
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.matches.tests.factories import MatchFactory
from apps.players.tests.factories import PlayerFactory
from apps.webhooks.models import (
    DeliveryError,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
    WebhookEventType,
    generate_secret,
)
from apps.webhooks.tests.factories import (
    URL,
    WebhookDeliveryFactory,
    WebhookEndpointFactory,
    WebhookEventFactory,
)


def test_a_secret_is_32_random_bytes_behind_a_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Standard base64, as the Standard Webhooks format serializes a
    # secret: these bytes encode to its "+" and "/", never "-" and "_".
    monkeypatch.setattr(
        secrets, "token_bytes", lambda size: b"\xfb\xff\xfe" * 10 + b"\xfb\xff"
    )
    assert generate_secret() == "whsec_" + "+//+" * 10 + "+/8="
    monkeypatch.undo()

    secret = generate_secret()

    assert secret.startswith("whsec_")
    assert len(base64.b64decode(secret.removeprefix("whsec_"), validate=True)) == 32
    assert generate_secret() != secret


@pytest.mark.django_db
def test_an_endpoint_gets_a_code_and_shows_only_it() -> None:
    endpoint = WebhookEndpointFactory.create()

    assert endpoint.public_code.startswith("W-")
    assert str(endpoint) == endpoint.public_code
    assert URL not in repr(endpoint)
    assert endpoint.secret not in repr(endpoint)


@pytest.mark.django_db
def test_the_url_and_both_secrets_are_stored_encrypted() -> None:
    endpoint = WebhookEndpointFactory.create(
        previous_secret=generate_secret(),
        previous_secret_expires_at=timezone.now() + timedelta(hours=1),
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT url, secret, previous_secret FROM webhooks_webhookendpoint"
            " WHERE id = %s",
            [endpoint.pk],
        )
        stored = cursor.fetchone()

    plain = (endpoint.url, endpoint.secret, endpoint.previous_secret)
    for raw, value in zip(stored, plain, strict=True):
        assert value not in raw
    read = WebhookEndpoint.objects.get(pk=endpoint.pk)
    assert (read.url, read.secret, read.previous_secret) == plain


@pytest.mark.django_db
def test_an_endpoint_is_active_until_it_is_disabled() -> None:
    endpoint = WebhookEndpointFactory.create()
    assert endpoint.is_active

    endpoint.disabled_at = timezone.now()
    assert not endpoint.is_active


@pytest.mark.parametrize(
    ("off", "by_open", "expected"),
    [(True, True, True), (True, False, False), (False, False, False)],
)
def test_an_endpoint_says_whether_open_turned_it_off(
    off: bool, by_open: bool, expected: bool
) -> None:
    endpoint = WebhookEndpoint(
        disabled_at=timezone.now() if off else None, disabled_by_open=by_open
    )

    assert endpoint.is_off_by_open is expected


def test_an_endpoint_the_old_release_turned_on_is_not_off_by_open() -> None:
    """During a deploy the release before #87 clears ``disabled_at`` and
    knows nothing of ``disabled_by_open``."""
    endpoint = WebhookEndpoint(disabled_at=None, disabled_by_open=True)

    assert endpoint.is_off_by_open is False


@pytest.mark.django_db
@pytest.mark.parametrize(
    "values",
    [
        {"events": []},
        {"previous_secret": "made-up", "previous_secret_expires_at": None},
        {"previous_secret": None, "previous_secret_expires_at": timezone.now()},
    ],
)
def test_the_database_refuses_a_half_written_row(values: dict[str, object]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEndpointFactory.create(**values)


def test_the_events_are_the_four_the_issue_names() -> None:
    assert WebhookEventType.values == [
        "rating.updated",
        "match.confirmed",
        "match.updated",
        "match.deleted",
    ]


# The outbox row (#85, ADR 0135)


@pytest.mark.django_db
def test_an_event_shows_only_its_event_id() -> None:
    event = WebhookEventFactory.create()

    assert str(event) == str(event.event_id)
    assert repr(event) == f"<WebhookEvent: {event.event_id}>"


@pytest.mark.django_db
def test_one_event_id_goes_once_to_each_endpoint() -> None:
    event = WebhookEventFactory.create()
    WebhookEventFactory.create(event_id=event.event_id)

    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEventFactory.create(event_id=event.event_id, endpoint=event.endpoint)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("event_type", "has_player", "has_match", "fits"),
    [
        (WebhookEventType.RATING_UPDATED, True, False, True),
        (WebhookEventType.RATING_UPDATED, False, True, False),
        (WebhookEventType.RATING_UPDATED, True, True, True),
        (WebhookEventType.RATING_UPDATED, False, False, False),
        *(
            (event_type, has_player, has_match, has_match and not has_player)
            for event_type in (
                WebhookEventType.MATCH_CONFIRMED,
                WebhookEventType.MATCH_UPDATED,
                WebhookEventType.MATCH_DELETED,
            )
            for has_player in (True, False)
            for has_match in (True, False)
        ),
        ("made.up", True, False, False),
        ("made.up", False, True, False),
    ],
)
def test_a_rating_event_names_a_player_and_a_match_event_only_a_match(
    event_type: str, has_player: bool, has_match: bool, fits: bool
) -> None:
    values = {
        "event_type": event_type,
        "player": PlayerFactory.create() if has_player else None,
        "match": MatchFactory.create() if has_match else None,
    }
    if fits:
        assert WebhookEventFactory.create(**values).pk
        return
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEventFactory.create(**values)


@pytest.mark.django_db
@pytest.mark.parametrize("event_type", WebhookEventType)
@pytest.mark.parametrize("has_player", [True, False])
@pytest.mark.parametrize("has_match", [True, False])
def test_a_test_event_names_no_player_and_no_match(
    event_type: WebhookEventType, has_player: bool, has_match: bool
) -> None:
    values = {
        "event_type": event_type,
        "is_test": True,
        "player": PlayerFactory.create() if has_player else None,
        "match": MatchFactory.create() if has_match else None,
    }
    if not has_player and not has_match:
        assert WebhookEventFactory.create(**values).pk
        return
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEventFactory.create(**values)


@pytest.mark.django_db
@pytest.mark.parametrize("event_type", WebhookEventType)
def test_an_event_that_names_nothing_is_only_a_test_event(
    event_type: WebhookEventType,
) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEventFactory.create(event_type=event_type, player=None, match=None)


@pytest.mark.django_db
def test_a_test_event_has_one_of_the_types() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEventFactory.create(event_type="made.up", is_test=True, match=None)


@pytest.mark.django_db
def test_an_endpoints_events_go_with_it() -> None:
    event = WebhookEventFactory.create()
    kept = WebhookEventFactory.create()

    event.endpoint.delete()

    assert list(WebhookEvent.objects.all()) == [kept]


@pytest.mark.parametrize("model", [WebhookEndpoint, WebhookEvent])
def test_endpoints_and_events_have_no_admin_page(
    model: type[WebhookEndpoint] | type[WebhookEvent],
) -> None:
    """Only the tries have one (``test_admin.py``)."""
    assert not site.is_registered(model)


# Whether an event is due, and its tries (#86, ADR 0136)


@pytest.mark.django_db
def test_a_new_event_is_due_at_once() -> None:
    before = timezone.now()

    event = WebhookEventFactory.create()

    event.refresh_from_db()
    assert (event.status, event.attempts) == (WebhookEventStatus.PENDING, 0)
    assert event.next_attempt_at is not None
    assert before <= event.next_attempt_at <= timezone.now()
    assert event.finished_at is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "due", "finished", "fits"),
    [
        (status, due, finished, fits)
        for status in WebhookEventStatus
        for due in (True, False)
        for finished in (True, False)
        for fits in [
            due and not finished
            if status == WebhookEventStatus.PENDING
            else finished and not due
        ]
    ],
)
def test_an_event_has_a_due_time_only_while_it_is_pending(
    status: str, due: bool, finished: bool, fits: bool
) -> None:
    now = timezone.now()
    values = {
        "status": status,
        "next_attempt_at": now if due else None,
        "finished_at": now if finished else None,
    }
    if fits:
        assert WebhookEventFactory.create(**values).pk
        return
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEventFactory.create(**values)


@pytest.mark.django_db
def test_the_release_before_this_one_can_still_write_both_rows() -> None:
    """The migration runs before the new web process starts. An insert from
    the old code names none of the new columns. If it failed, it would roll
    back the match or rating change it came with."""
    old_event = WebhookEventFactory.create()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO webhooks_webhookendpoint"
            " (public_code, application_id, url, events, secret, created_at)"
            " SELECT 'W-0000-0000', application_id, url, events, secret, created_at"
            " FROM webhooks_webhookendpoint WHERE id = %s",
            [old_event.endpoint_id],
        )
        cursor.execute(
            "INSERT INTO webhooks_webhookevent"
            " (event_id, endpoint_id, event_type, payload, match_id, created_at)"
            " SELECT gen_random_uuid(), endpoint_id, event_type, payload, match_id,"
            " created_at FROM webhooks_webhookevent WHERE id = %s",
            [old_event.pk],
        )

    endpoint = WebhookEndpoint.objects.get(public_code="W-0000-0000")
    assert (endpoint.failures_in_a_row, endpoint.resting_until) == (0, None)
    assert (endpoint.failing_since, endpoint.disabled_by_open) == (None, False)
    event = WebhookEvent.objects.exclude(pk=old_event.pk).get()
    assert (event.status, event.attempts) == (WebhookEventStatus.PENDING, 0)
    assert event.next_attempt_at is not None
    assert event.finished_at is None
    assert event.is_test is False


@pytest.mark.django_db
def test_a_try_is_recorded_once_and_shows_only_its_event_id_and_number() -> None:
    delivery = WebhookDeliveryFactory.create()

    assert str(delivery) == f"{delivery.event_id} try 1"
    assert repr(delivery) == f"<WebhookDelivery: {delivery.event_id} try 1>"
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookDeliveryFactory.create(webhook_event=delivery.webhook_event)
    WebhookDeliveryFactory.create(webhook_event=delivery.webhook_event, attempt=2)


def test_a_try_stores_nothing_of_the_body_the_url_or_the_answer() -> None:
    """Only these columns: a row can outlive its event, so nothing on it
    may lead to a player or a match."""
    assert {field.name for field in WebhookDelivery._meta.get_fields()} == {
        "id",
        "webhook_event",
        "event_id",
        "endpoint",
        "event_type",
        "attempt",
        "started_at",
        "duration_ms",
        "status_code",
        "error",
    }
    assert DeliveryError.values == [
        "timeout",
        "tls",
        "connection",
        "protocol",
        "dns",
        "refused",
        "interrupted",
    ]


@pytest.mark.django_db
def test_a_try_outlives_its_event_but_not_its_endpoint() -> None:
    delivery = WebhookDeliveryFactory.create()
    assert delivery.webhook_event is not None

    delivery.webhook_event.delete()
    delivery.refresh_from_db()
    assert delivery.webhook_event is None

    delivery.endpoint.delete()
    assert not WebhookDelivery.objects.exists()
