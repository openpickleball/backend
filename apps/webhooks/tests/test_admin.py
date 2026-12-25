"""The delivery log in the admin (#87, ADR 0137): who sees it, its filters
and search, and what it never shows. Made-up data only."""

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.admin import site
from django.contrib.auth.models import Group
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners.models import PartnerApplication
from apps.webhooks import outbox
from apps.webhooks.models import (
    DeliveryError,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
    WebhookEventType,
    generate_secret,
)
from apps.webhooks.tests.builders import endpoint_for, match_event, rating_event
from apps.webhooks.tests.factories import URL_MARKER, WebhookDeliveryFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

LIST = "admin:webhooks_webhookdelivery_changelist"
CHANGE = "admin:webhooks_webhookdelivery_change"


def _client(account: "_User") -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.fixture
def moderator() -> Client:
    account = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return _client(account)


@pytest.fixture
def superuser() -> Client:
    return _client(UserFactory.create(is_staff=True, is_superuser=True))


def _tried(event: WebhookEvent | None = None, **values: Any) -> WebhookDelivery:
    delivery: WebhookDelivery = WebhookDeliveryFactory.create(
        webhook_event=event or match_event(), **values
    )
    return delivery


def _drop(delivery: WebhookDelivery) -> None:
    """What the check before sending does to an event it may not send."""
    event = delivery.webhook_event
    assert event is not None
    PartnerApplication.objects.filter(pk=event.endpoint.application_id).update(
        suspended_at=timezone.now()
    )
    assert outbox.recheck_event(event.pk) is False


def _found(client: Client, **query: str) -> set[WebhookDelivery]:
    response = client.get(reverse(LIST), query)
    assert response.status_code == 200
    return set(response.context["cl"].result_list)


# Who sees it, and that nobody changes it


def test_a_moderator_sees_the_list_and_one_try(moderator: Client) -> None:
    delivery = _tried(status_code=500, duration_ms=1234)

    page = moderator.get(reverse(LIST))
    detail = moderator.get(reverse(CHANGE, args=[delivery.pk]))

    assert (page.status_code, detail.status_code) == (200, 200)
    for response in (page, detail):
        shown = response.content.decode()
        assert str(delivery.event_id) in shown
        assert delivery.endpoint.public_code in shown
        assert delivery.endpoint.application.client_id in shown
        assert "500" in shown


def test_staff_without_the_permission_see_nothing() -> None:
    client = _client(UserFactory.create(is_staff=True))
    delivery = _tried()

    assert client.get(reverse(LIST)).status_code == 403
    assert client.get(reverse(CHANGE, args=[delivery.pk])).status_code == 403


def test_nobody_adds_changes_or_deletes_a_try(
    superuser: Client, moderator: Client
) -> None:
    delivery = _tried()
    change = reverse(CHANGE, args=[delivery.pk])
    for client in (superuser, moderator):
        assert client.get(reverse(LIST)).context["cl"].result_count == 1
        for path in (
            reverse("admin:webhooks_webhookdelivery_add"),
            reverse("admin:webhooks_webhookdelivery_delete", args=[delivery.pk]),
        ):
            assert client.get(path).status_code == 403
            assert client.post(path, {"post": "yes"}).status_code == 403
        assert client.post(change, {"attempt": "7"}).status_code == 403
        client.post(
            reverse(LIST),
            {"action": "delete_selected", "_selected_action": [delivery.pk]},
        )
        assert client.get(reverse(LIST)).context["action_form"] is None

    stored = WebhookDelivery.objects.get()
    assert stored.attempt == 1


# Filters


def test_the_application_and_endpoint_filters_use_public_names(
    moderator: Client,
) -> None:
    mine = _tried()
    other = _tried()

    assert _found(moderator, application=mine.endpoint.application.client_id) == {mine}
    assert _found(moderator, endpoint=other.endpoint.public_code) == {other}
    assert _found(moderator) == {mine, other}
    for name in ("application", "endpoint"):
        for unknown in ("nope", "\x00", str(mine.endpoint_id)):
            assert _found(moderator, **{name: unknown}) == set()


def test_the_application_filter_names_each_application_once(
    moderator: Client,
) -> None:
    """In the database's order. Lowercase names, since Postgres sorts mixed
    case by its collation and Python by code point."""
    names = ["madeupa", "madeupb"]
    # The later name first, with two endpoints.
    for name in reversed(names):
        application = _tried().endpoint.application
        PartnerApplication.objects.filter(pk=application.pk).update(client_id=name)
        if name == "madeupb":
            endpoint_for(application)

    page = moderator.get(reverse(LIST))

    (choices,) = [
        spec.lookup_choices
        for spec in page.context["cl"].filter_specs
        if spec.title == "application"
    ]
    assert choices == [(name, name) for name in names]


def test_the_event_type_filter(moderator: Client) -> None:
    match = _tried()
    rating = _tried(rating_event())

    assert _found(
        moderator, event_type__exact=WebhookEventType.MATCH_CONFIRMED.value
    ) == {match}
    assert _found(
        moderator, event_type__exact=WebhookEventType.RATING_UPDATED.value
    ) == {rating}


def test_the_status_filter_and_column(moderator: Client) -> None:
    by_status = {}
    for status in WebhookEventStatus:
        delivery = _tried()
        if status != WebhookEventStatus.PENDING:
            WebhookEvent.objects.filter(event_id=delivery.event_id).update(
                status=status, next_attempt_at=None, finished_at=timezone.now()
            )
        by_status[status.value] = delivery
    dropped = _tried()
    _drop(dropped)
    by_status["dropped"] = dropped

    for name, delivery in by_status.items():
        assert _found(moderator, status=name) == {delivery}
        detail = moderator.get(reverse(CHANGE, args=[delivery.pk]))
        assert name.capitalize() in detail.content.decode()


def test_the_result_filter(moderator: Client) -> None:
    good = [_tried(status_code=code) for code in (200, 299)]
    answered = [_tried(status_code=code) for code in (103, 199, 300, 404, 500)]
    silent = [
        _tried(error=error) for error in (DeliveryError.DNS, DeliveryError.INTERRUPTED)
    ]
    running = _tried()

    assert _found(moderator, result="success") == set(good)
    assert _found(moderator, result="answer") == set(answered)
    assert _found(moderator, result="no_answer") == set(silent)
    assert _found(moderator, result="none") == {running}


# Search


def test_an_event_id_finds_every_try_of_the_event(moderator: Client) -> None:
    event = match_event()
    tries = {_tried(event, attempt=number) for number in (1, 2, 3)}
    _tried()

    for text in (str(event.event_id), event.event_id.hex.upper()):
        assert _found(moderator, q=f" {text} ") == tries
    # Its tries stay when the event is dropped, which is when a moderator
    # asks.
    _drop(next(iter(tries)))
    assert _found(moderator, q=str(event.event_id)) == tries


def test_an_open_code_finds_every_try_to_the_endpoint(moderator: Client) -> None:
    event = match_event()
    tries = {_tried(event), _tried(match_event(event.endpoint))}
    _tried()
    code = event.endpoint.public_code

    for text in (code, code.lower(), code.replace("-", "")):
        assert _found(moderator, q=text) == tries


@pytest.mark.parametrize(
    "text",
    [
        "W-0000",
        "made up",
        "'; --",
        "é" * 80,
        "0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a11",
        "P-Z06Z-RMX0",
    ],
)
def test_any_other_search_finds_nothing(text: str, moderator: Client) -> None:
    _tried()

    assert _found(moderator, q=text) == set()


# The endpoint's state


def test_the_detail_page_says_whether_the_endpoint_is_on(moderator: Client) -> None:
    delivery = _tried()
    now = timezone.now()
    later = now + timedelta(minutes=5)
    states: list[tuple[str, dict[str, object]]] = [
        ("On", {}),
        ("Resting", {"resting_until": later}),
        ("On", {"resting_until": now - timedelta(minutes=5)}),
        ("Off", {"disabled_at": now, "resting_until": later}),
        ("Turned off by OPEN", {"disabled_at": now, "disabled_by_open": True}),
    ]
    for expected, values in states:
        WebhookEndpoint.objects.update(
            **{
                "disabled_at": None,
                "disabled_by_open": False,
                "resting_until": None,
                **values,
            }
        )
        page = moderator.get(reverse(CHANGE, args=[delivery.pk]))
        shown = page.context["adminform"].model_admin.endpoint_state(
            WebhookDelivery.objects.get()
        )
        assert shown == expected
        assert expected in page.content.decode()


# What it never loads or shows


def _pages(client: Client, delivery: WebhookDelivery) -> "list[Response]":
    return [
        client.get(reverse(LIST)),
        client.get(reverse(LIST), {"q": str(delivery.event_id)}),
        client.get(reverse(LIST), {"status": "pending", "result": "none"}),
        client.get(reverse(CHANGE, args=[delivery.pk])),
    ]


def test_it_loads_and_shows_no_secret_body_or_player(moderator: Client) -> None:
    event = rating_event()
    assert event.player is not None
    name = "Made-up Secret Name App"
    PartnerApplication.objects.update(name=name)
    secret = generate_secret()
    WebhookEndpoint.objects.update(
        previous_secret=secret, previous_secret_expires_at=timezone.now()
    )
    delivery = _tried(event)

    with CaptureQueriesContext(connection) as captured:
        pages = _pages(moderator, delivery)

    shown = "".join(page.content.decode() for page in pages)
    for marker in (
        URL_MARKER,
        "hooks.example.com",
        event.endpoint.secret,
        secret,
        event.player.public_code,
        str(event.player.display_name),
        name,
    ):
        assert marker not in shown
    queries = [q["sql"] for q in captured if "webhooks_" in q["sql"]]
    assert queries
    for column in (
        '"webhooks_webhookendpoint"."url"',
        '"webhooks_webhookendpoint"."secret"',
        '"webhooks_webhookendpoint"."previous_secret"',
        '"webhooks_webhookevent"."payload"',
        '"webhooks_webhookevent"."player_id"',
        '"webhooks_webhookevent"."match_id"',
        '"partners_partnerapplication"."name"',
        '"partners_partnerapplication"."client_secret"',
    ):
        assert not [sql for sql in queries if column in sql]


def test_the_list_takes_the_same_number_of_queries_however_long(
    moderator: Client,
) -> None:
    def count() -> int:
        with CaptureQueriesContext(connection) as captured:
            assert moderator.get(reverse(LIST)).status_code == 200
        return len(captured)

    _tried()
    count()
    one = count()
    for _ in range(6):
        _tried()
    dropped = _tried()
    _drop(dropped)

    assert count() == one


def test_the_list_shows_the_latest_tries_first(moderator: Client) -> None:
    first, second = _tried(), _tried()

    rows = list(moderator.get(reverse(LIST)).context["cl"].result_list)

    assert rows == [second, first]


def test_the_admin_has_no_actions() -> None:
    assert site.get_model_admin(WebhookDelivery).actions is None
