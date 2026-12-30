"""Webhook Test Events (#88, ADR 0138): made-up bodies, the outbox row, and
the check before sending. Made-up data only."""

import json
import logging
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.conf import settings
from django.db import connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.matches.models import Match
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, normalize
from apps.public_ids.models import IssuedCode
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.tests.factories import make_history, make_state, state_values
from apps.webhooks import tasks
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
    WebhookEventType,
)
from apps.webhooks.outbox import recheck_event, record_test_event
from apps.webhooks.payloads import PAYLOAD_VERSION
from apps.webhooks.receivers import (
    on_match_confirmed,
    on_match_corrected,
    on_match_voided,
    on_rating_changed,
)
from apps.webhooks.sample_events import sample_data
from apps.webhooks.tests.builders import (
    endpoint_for,
    link_player,
    match_event,
    sample_event,
)
from apps.webhooks.tests.receiver import FakeReceiver

pytestmark = pytest.mark.django_db

every_type = pytest.mark.parametrize("event_type", WebhookEventType)


@pytest.fixture(autouse=True)
def _in_a_sandbox() -> Iterator[None]:
    with override_settings(OPEN_SANDBOX=True, DEBUG=True):
        yield


@pytest.fixture
def endpoint() -> WebhookEndpoint:
    return endpoint_for(approved_application())


# The body


def _own_match(application: PartnerApplication, **values: Any) -> Match:
    made: Match = MatchFactory.create(
        submitted_by_user=None,
        submitted_by_application=application,
        external_id=values.pop("external_id", "made-up-1"),
        **values,
    )
    return made


def _real_payload(
    endpoint: WebhookEndpoint, event_type: WebhookEventType
) -> dict[str, Any]:
    """The body the real receivers write for a change of this kind."""
    application = endpoint.application
    match = _own_match(application)
    match event_type:
        case WebhookEventType.RATING_UPDATED:
            player = PlayerFactory.create()
            link_player(application, player)
            on_rating_changed(
                RatingHistory,
                make_history(player, match=match),
                RatingState(**state_values(rating=3.4)),
                make_state(player),
            )
        case WebhookEventType.MATCH_CONFIRMED:
            on_match_confirmed(Match, match)
        case WebhookEventType.MATCH_UPDATED:
            correction = _own_match(application, corrects=match, external_id="")
            on_match_corrected(Match, match, correction)
        case WebhookEventType.MATCH_DELETED:
            on_match_voided(Match, match)
    payload: dict[str, Any] = WebhookEvent.objects.get().payload
    return payload


def _kinds(values: dict[str, Any]) -> dict[str, type]:
    return {key: type(value) for key, value in values.items()}


@every_type
def test_a_body_has_the_shape_of_the_real_one(
    event_type: WebhookEventType, endpoint: WebhookEndpoint
) -> None:
    real = _real_payload(endpoint, event_type)

    event = record_test_event(endpoint, event_type)

    sample = dict(event.payload)
    assert sample.pop("test") is True
    assert "test" not in real
    assert _kinds(sample) == _kinds(real)
    assert _kinds(sample["data"]) == _kinds(real["data"])
    assert sample["id"] == str(event.event_id)
    assert sample["type"] == event_type


@every_type
def test_the_data_comes_from_nothing_stored_and_stores_nothing(
    event_type: WebhookEventType,
) -> None:
    with CaptureQueriesContext(connection) as queries:
        sample_data(event_type)

    assert len(queries) == 0


@every_type
def test_no_code_in_a_body_can_be_a_real_records(
    event_type: WebhookEventType, endpoint: WebhookEndpoint
) -> None:
    data = record_test_event(endpoint, event_type).payload["data"]
    kinds = {
        "player": CodeType.PLAYER,
        "match": CodeType.MATCH,
        "correction": CodeType.MATCH,
    }
    codes = {name: data[name] for name in kinds if name in data}

    assert codes
    for name, code in codes.items():
        kind = kinds[name]
        # The shape of a real one, so a receiver stores and shows it.
        assert code.startswith(f"{kind.prefix}-")
        assert len(code.replace("-", "")) == kind.length + 1
        # But no record can have it, whatever type it is read as.
        assert all(normalize(code, other) is None for other in CodeType)
    # Every other text is free of codes.
    assert not IssuedCode.objects.filter(code__in=codes.values()).exists()


def test_the_partner_guide_shows_the_same_rating_change() -> None:
    page = settings.BASE_DIR / "docs/partners/webhooks.md"
    section = page.read_text().split("### `rating.updated`")[1]
    example = json.loads(section.split("```json")[1].split("```")[0])
    sent = sample_data(WebhookEventType.RATING_UPDATED).model_dump()

    assert example["version"] == PAYLOAD_VERSION
    assert example["data"].keys() == sent.keys()
    values = ("old_rating", "old_reliability", "rating", "reliability")
    assert [example["data"][name] for name in values] == [sent[name] for name in values]
    # Around where a new player starts, in the units of the loaded set.
    assert (sent["old_rating"], sent["rating"]) == (3.0, 3.14)


def test_each_kind_of_match_event_tells_its_own_story() -> None:
    confirmed = sample_data(WebhookEventType.MATCH_CONFIRMED).model_dump()
    updated = sample_data(WebhookEventType.MATCH_UPDATED).model_dump()
    deleted = sample_data(WebhookEventType.MATCH_DELETED).model_dump()

    assert confirmed["status"] == "confirmed"
    assert updated["status"] == deleted["status"] == "voided"
    assert updated["correction"] != updated["match"]
    assert updated["correction_status"] == "confirmed"


# The outbox row


@every_type
def test_a_test_event_is_one_row_that_names_nobody(
    event_type: WebhookEventType, endpoint: WebhookEndpoint
) -> None:
    # Another endpoint of the same application gets nothing.
    endpoint_for(endpoint.application)

    event = record_test_event(endpoint, event_type)

    stored = WebhookEvent.objects.get()
    assert stored == event
    assert stored.is_test is True
    assert (stored.endpoint, stored.event_type) == (endpoint, event_type)
    assert (stored.player_id, stored.match_id) == (None, None)
    assert stored.status == WebhookEventStatus.PENDING
    assert not Player.objects.exists()
    assert not Match.objects.exists()


def test_each_test_event_has_its_own_id(endpoint: WebhookEndpoint) -> None:
    assert sample_event(endpoint).event_id != sample_event(endpoint).event_id


def test_it_is_queued_only_once_the_transaction_commits(
    endpoint: WebhookEndpoint,
    webhook_receiver: FakeReceiver,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        event = sample_event(endpoint)
        assert webhook_receiver.requests == []

    assert len(webhook_receiver.requests) == 1
    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED
    assert WebhookDelivery.objects.get().status_code == 200


@pytest.mark.parametrize("off", ["OPEN_SANDBOX", "DEBUG"])
def test_none_is_written_outside_a_sandbox(off: str, endpoint: WebhookEndpoint) -> None:
    with override_settings(**{off: False}), pytest.raises(RuntimeError):
        sample_event(endpoint)

    assert not WebhookEvent.objects.exists()


# The check before sending


@every_type
def test_the_check_keeps_a_test_event_and_its_body(
    event_type: WebhookEventType, endpoint: WebhookEndpoint
) -> None:
    event = sample_event(endpoint, event_type)
    body = dict(event.payload)

    assert recheck_event(event.pk) is True

    event.refresh_from_db()
    assert event.payload == body


def _turn_off(endpoint: WebhookEndpoint) -> None:
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(disabled_at=timezone.now())


def _drop_the_type(endpoint: WebhookEndpoint) -> None:
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(
        events=[WebhookEventType.MATCH_DELETED]
    )


def _suspend(endpoint: WebhookEndpoint) -> None:
    PartnerApplication.objects.filter(pk=endpoint.application_id).update(
        suspended_at=timezone.now()
    )


@pytest.mark.parametrize("change", [_turn_off, _drop_the_type, _suspend])
def test_the_check_drops_one_its_endpoint_may_no_longer_have(
    change: Callable[[WebhookEndpoint], None],
    endpoint: WebhookEndpoint,
    webhook_receiver: FakeReceiver,
) -> None:
    event = sample_event(endpoint)
    change(endpoint)

    tasks.deliver_event(event.pk)

    assert not WebhookEvent.objects.exists()
    assert webhook_receiver.requests == []


@pytest.mark.parametrize("off", ["OPEN_SANDBOX", "DEBUG"])
def test_the_check_drops_one_outside_a_sandbox(
    off: str, endpoint: WebhookEndpoint, webhook_receiver: FakeReceiver
) -> None:
    """A database copied from a sandbox would hold one."""
    test_event, real = sample_event(endpoint), match_event(endpoint)

    with override_settings(**{off: False}):
        tasks.deliver_event(test_event.pk)
        assert webhook_receiver.requests == []
        assert recheck_event(real.pk) is True

    assert WebhookEvent.objects.get() == real


def test_a_failed_one_is_tried_again_like_any_other(
    endpoint: WebhookEndpoint,
    webhook_receiver: FakeReceiver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    webhook_receiver.answers = [500]
    event = sample_event(endpoint)

    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    endpoint.refresh_from_db()
    assert (event.status, event.attempts) == (WebhookEventStatus.PENDING, 1)
    assert endpoint.resting_until is not None
    assert endpoint.failing_since is not None
    assert f"Webhook event {event.pk} try 1: retry (500)." in caplog.text
