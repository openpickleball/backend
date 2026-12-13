"""The webhook event bodies (#85, ADR 0135). Made-up data only."""

import json
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from apps.matches.models import Match, MatchStatus
from apps.matches.tests.factories import MatchFactory
from apps.partners.tests.factories import approved_application
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import make_history, make_state, state_values
from apps.webhooks.models import WebhookEventType
from apps.webhooks.payloads import (
    event_payload,
    match_data,
    match_updated_data,
    rating_shown_changed,
    rating_updated_data,
)

pytestmark = pytest.mark.django_db

RATING_KEYS = {
    "player",
    "rating_format",
    "old_rating",
    "old_reliability",
    "rating",
    "reliability",
    "reliability_level",
    "imported_reliability",
    "provisional",
    "established",
    "official",
    "demonstration",
    "spec_version",
    "updated_at",
    "match",
}


def _unsaved(**overrides: object) -> RatingState:
    return RatingState(**state_values(**overrides))


def test_the_envelope_names_the_event_its_type_and_its_version() -> None:
    event_id = uuid4()
    match = MatchFactory.create()

    payload = event_payload(
        event_id,
        WebhookEventType.MATCH_CONFIRMED,
        datetime(2026, 6, 1, 12, 0, 0, 123456, tzinfo=UTC),
        match_data(match),
    )

    assert payload == {
        "id": str(event_id),
        "type": "match.confirmed",
        "version": 1,
        # The API's own format: milliseconds and Z.
        "created_at": "2026-06-01T12:00:00.123Z",
        "data": {
            "match": match.public_code,
            "external_id": match.external_id,
            "status": match.status,
        },
    }
    assert json.loads(json.dumps(payload)) == payload


def test_a_changed_rating_carries_the_old_and_the_new_with_reliability() -> None:
    player = PlayerFactory.create()
    previous = _unsaved(rating=3.4, reliability=20.0)
    state = make_state(player, rating=3.512, reliability=41.5, established=False)
    history = make_history(player, rating=3.512)

    data = rating_updated_data(history, previous, state, match="M-made-up")

    assert data.model_dump() == {
        "player": player.public_code,
        "rating_format": "doubles",
        "old_rating": 3.4,
        "old_reliability": 20.0,
        "rating": 3.512,
        "reliability": 41.5,
        "reliability_level": "building",
        "imported_reliability": None,
        "provisional": True,
        "established": False,
        "official": True,
        "demonstration": True,
        "spec_version": state.spec_version,
        "updated_at": state.updated_at,
        "match": "M-made-up",
    }


def test_a_first_rating_has_no_old_pair() -> None:
    player = PlayerFactory.create()
    state = make_state(player)

    data = rating_updated_data(make_history(player), None, state, match=None)

    assert (data.old_rating, data.old_reliability) == (None, None)
    assert data.rating == state.rating
    assert data.match is None


def test_a_removed_rating_has_only_the_old_pair() -> None:
    player = PlayerFactory.create()
    previous = _unsaved(rating=3.4, reliability=20.0)
    history = make_history(player)

    data = rating_updated_data(history, previous, None, match=None)

    assert (data.old_rating, data.old_reliability) == (3.4, 20.0)
    for name in (
        "rating",
        "reliability",
        "reliability_level",
        "imported_reliability",
        "provisional",
        "established",
    ):
        assert getattr(data, name) is None
    assert data.spec_version == history.spec_version
    assert data.updated_at == history.created_at
    assert set(data.model_dump()) == RATING_KEYS


@pytest.mark.parametrize(
    "changed",
    [
        {"rating": 3.6},
        {"reliability": 42.0},
        {"imported_reliability": 10.0},
        {"established": True},
        {"spec_version": "spec-next"},
        # provisional: replayed, with no live update since.
        {"calculated_as_of": date(2026, 3, 31)},
    ],
)
def test_a_shown_value_that_changed_is_a_change(changed: dict[str, object]) -> None:
    assert rating_shown_changed(_unsaved(), _unsaved(**changed))


@pytest.mark.parametrize(
    "changed",
    [
        {},
        {"rd": 0.5},
        {"matches_played": 4},
        {"last_played": date(2026, 3, 2)},
        {"engine_version": "10.0.0"},
        {"live_updates_since_recalculation": 2},
    ],
)
def test_a_value_the_event_does_not_show_is_no_change(
    changed: dict[str, object],
) -> None:
    assert not rating_shown_changed(_unsaved(), _unsaved(**changed))


def test_a_first_rating_and_a_removed_one_are_changes() -> None:
    assert rating_shown_changed(None, _unsaved())
    assert rating_shown_changed(_unsaved(), None)


def test_a_corrected_match_names_its_correction() -> None:
    application = approved_application()
    match: Match = MatchFactory.create(
        submitted_by_user=None,
        submitted_by_application=application,
        external_id="made-up-1",
    )
    correction: Match = MatchFactory.create(
        submitted_by_user=None, submitted_by_application=application, corrects=match
    )

    data = match_updated_data(match, correction)

    assert data.model_dump() == {
        "match": match.public_code,
        "external_id": "made-up-1",
        "status": match.status,
        "correction": correction.public_code,
        "correction_status": MatchStatus.PENDING,
    }


def test_a_correction_the_application_cannot_read_is_not_named() -> None:
    match: Match = MatchFactory.create(
        submitted_by_user=None, submitted_by_application=approved_application()
    )
    correction: Match = MatchFactory.create(corrects=match)

    data = match_updated_data(match, correction)

    assert (data.correction, data.correction_status) == (None, None)
