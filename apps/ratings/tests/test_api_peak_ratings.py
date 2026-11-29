"""Peak ratings at /api/v1/players/{code}/peak-ratings (issue #174).

Sign-in is required. The answer follows ``rating_visibility``, as the
rating lookup does, never ``rating_history_visibility``: a viewer it hides
the player from gets the same 404 as an unknown or malformed code. Each
rating format the player has a current rating in has a window peak and a
lifetime high, from replays only, each with its reliability, its replay's
provenance, and ``demonstration: true``. Another Account gets no replay on
a doubles category. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.test import Client, override_settings
from django.utils import timezone
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import RatingFormat
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.models import RatingHistory
from apps.ratings.tests.factories import make_history, make_replay, make_state

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
# Signing in takes three queries, the Player with its Account and privacy
# one, and the peaks two.
PEAK_QUERIES = 6
# Midday UTC, well away from a day's edge.
PINNED_NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _pinned_now(monkeypatch: pytest.MonkeyPatch) -> None:
    # One moment for the whole test, so no run crosses a UTC midnight.
    monkeypatch.setattr(timezone, "now", lambda: PINNED_NOW)


def today() -> date:
    return PINNED_NOW.date()


def peaks_path(code: str) -> str:
    return f"/api/v1/players/{code}/peak-ratings"


def lookup(client: Client, code: str) -> Any:
    return client.get(peaks_path(code))


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def encoded(value: object) -> object:
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def replay_row(
    player: Player,
    days_ago: int,
    rating: float,
    rating_format: str = RatingFormat.DOUBLES,
    **overrides: object,
) -> RatingHistory:
    as_of = today() - timedelta(days=days_ago)
    return make_history(
        player,
        rating_format=rating_format,
        rating=rating,
        calculated_as_of=as_of,
        replay=make_replay(as_of=as_of, config_fingerprint=f"fp{days_ago:04d}"),
        **overrides,
    )


def replay_json(row: RatingHistory) -> dict[str, Any]:
    replay = row.replay
    assert replay is not None
    return {
        "as_of": encoded(replay.as_of),
        "config_version": replay.config_version,
        "config_fingerprint": replay.config_fingerprint,
        "params_version": replay.params_version,
        "engine_version": replay.engine_version,
        "spec_version": replay.spec_version,
    }


def peak_json(row: RatingHistory, *, replay: bool = True) -> dict[str, Any]:
    return {
        "rating": row.rating,
        "reliability": row.reliability,
        "imported_reliability": row.imported_reliability,
        "established": row.established,
        "spec_version": row.spec_version,
        "demonstration": True,
        "replay": replay_json(row) if replay else None,
    }


@pytest.fixture
def player() -> Player:
    subject: Player = PlayerFactory.create()
    make_state(subject, rating=1400.0)
    return subject


@pytest.fixture
def viewer() -> Client:
    """Another Account, signed in."""
    return signed_in(UserFactory.create())


@pytest.fixture
def high(player: Player) -> RatingHistory:
    """The player's peak: 1600, 100 days ago, before a drop to 1400."""
    row = replay_row(player, 100, 1600.0, reliability=61.25, imported_reliability=40.5)
    replay_row(player, 10, 1400.0)
    return row


# Sign-in


def test_a_signed_out_request_gets_401(player: Player, high: RatingHistory) -> None:
    response = lookup(Client(), player.public_code)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


# The answer


def test_another_account_sees_the_peaks_with_reliability(
    player: Player, viewer: Client, high: RatingHistory
) -> None:
    response = lookup(viewer, player.public_code)

    assert response.status_code == 200
    assert response.json() == {
        "code": player.public_code,
        "demonstration": True,
        "window_days": 365,
        "window_start": encoded(today() - timedelta(days=365)),
        "peaks": {
            "doubles": {
                "window_peak": peak_json(high),
                "lifetime_high": peak_json(high),
            }
        },
    }


def test_the_player_sees_their_own_peaks(
    player: Player, viewer: Client, high: RatingHistory
) -> None:
    own = lookup(signed_in(player.account), player.public_code)

    assert own.status_code == 200
    assert own.json() == lookup(viewer, player.public_code).json()


def test_values_are_returned_as_stored(player: Player, viewer: Client) -> None:
    row = replay_row(player, 3, 1523.123456789, reliability=72.123456)

    body = lookup(viewer, player.public_code).json()

    peak = body["peaks"]["doubles"]["lifetime_high"]
    assert peak["rating"] == 1523.123456789
    assert peak["reliability"] == 72.123456
    assert peak == peak_json(row)


@override_settings(OPEN_PEAK_RATING_WINDOW_DAYS=30)
def test_the_window_follows_the_setting(player: Player, viewer: Client) -> None:
    old = replay_row(player, 40, 1600.0)
    recent = replay_row(player, 5, 1400.0)

    body = lookup(viewer, player.public_code).json()

    assert body["window_days"] == 30
    assert body["window_start"] == encoded(today() - timedelta(days=30))
    assert body["peaks"]["doubles"] == {
        "window_peak": peak_json(recent),
        "lifetime_high": peak_json(old),
    }


@override_settings(OPEN_PEAK_RATING_WINDOW_DAYS=30)
def test_an_empty_window_gives_null_not_the_current_rating(
    player: Player, viewer: Client
) -> None:
    old = replay_row(player, 40, 1600.0)

    body = lookup(viewer, player.public_code).json()

    assert body["peaks"]["doubles"] == {
        "window_peak": None,
        "lifetime_high": peak_json(old),
    }


def test_a_player_with_no_replay_gets_an_empty_object(
    player: Player, viewer: Client
) -> None:
    response = lookup(viewer, player.public_code)

    assert response.status_code == 200
    assert response.json()["peaks"] == {}
    assert response.json()["demonstration"] is True


def test_the_answer_holds_no_personal_or_internal_field(
    player: Player, viewer: Client, high: RatingHistory
) -> None:
    body = lookup(viewer, player.public_code).json()

    assert set(body) == {
        "code",
        "demonstration",
        "window_days",
        "window_start",
        "peaks",
    }
    peaks = body["peaks"]["doubles"]
    assert set(peaks) == {"window_peak", "lifetime_high"}
    assert set(peaks["lifetime_high"]) == {
        "rating",
        "reliability",
        "imported_reliability",
        "established",
        "spec_version",
        "demonstration",
        "replay",
    }
    assert set(peaks["lifetime_high"]["replay"]) == {
        "as_of",
        "config_version",
        "config_fingerprint",
        "params_version",
        "engine_version",
        "spec_version",
    }
    text = json.dumps(body)
    assert player.display_name not in text
    assert '"id"' not in text


# The doubles categories


@pytest.mark.parametrize(
    "rating_format",
    [
        RatingFormat.MIXED_DOUBLES,
        RatingFormat.DOUBLES_MEN,
        RatingFormat.DOUBLES_WOMEN,
    ],
)
def test_another_account_gets_no_replay_on_a_doubles_category(
    player: Player, viewer: Client, rating_format: str
) -> None:
    make_state(player, rating_format=rating_format)
    row = replay_row(player, 5, 1500.0, rating_format)

    others = lookup(viewer, player.public_code).json()["peaks"][rating_format]
    own = lookup(signed_in(player.account), player.public_code).json()["peaks"][
        rating_format
    ]

    assert others == {
        "window_peak": peak_json(row, replay=False),
        "lifetime_high": peak_json(row, replay=False),
    }
    assert own == {"window_peak": peak_json(row), "lifetime_high": peak_json(row)}


@pytest.mark.parametrize("rating_format", [RatingFormat.SINGLES, RatingFormat.DOUBLES])
def test_another_account_gets_the_replay_on_singles_and_doubles(
    player: Player, viewer: Client, rating_format: str
) -> None:
    if rating_format != RatingFormat.DOUBLES:  # the fixture has doubles
        make_state(player, rating_format=rating_format)
    row = replay_row(player, 5, 1500.0, rating_format)

    body = lookup(viewer, player.public_code).json()

    assert body["peaks"][rating_format]["lifetime_high"] == peak_json(row)


# Who sees it


def test_a_private_rating_hides_the_peaks_like_an_unknown_code(
    player: Player, viewer: Client, high: RatingHistory
) -> None:
    # Only a row written past the service can hold this for an adult.
    PlayerPrivacy.objects.filter(player=player).update(
        rating_visibility=Visibility.PRIVATE,
        rating_history_visibility=Visibility.SIGNED_IN,
    )

    hidden = lookup(viewer, player.public_code)
    unknown = lookup(viewer, generate(CodeType.PLAYER))
    own = lookup(signed_in(player.account), player.public_code)

    assert hidden.status_code == 404
    assert hidden.json() == NOT_FOUND
    assert unknown.status_code == 404
    assert unknown.json() == hidden.json()
    assert own.status_code == 200


def test_a_private_rating_history_does_not_hide_the_peaks(
    player: Player, viewer: Client, high: RatingHistory
) -> None:
    PlayerPrivacy.objects.filter(player=player).update(
        rating_visibility=Visibility.SIGNED_IN,
        rating_history_visibility=Visibility.PRIVATE,
    )

    response = lookup(viewer, player.public_code)

    assert response.status_code == 200
    assert response.json()["peaks"]["doubles"]["lifetime_high"] == peak_json(high)


def test_a_minor_is_hidden_from_another_account(viewer: Client) -> None:
    minor = PlayerFactory.create(minor=True)
    make_state(minor)
    replay_row(minor, 5, 1500.0)

    hidden = lookup(viewer, minor.public_code)
    own = lookup(signed_in(minor.account), minor.public_code)

    assert hidden.status_code == 404
    assert hidden.json() == NOT_FOUND
    assert own.status_code == 200
    assert set(own.json()["peaks"]) == {"doubles"}


def test_inactive_unknown_and_malformed_codes_get_the_same_404(
    player: Player, viewer: Client, high: RatingHistory
) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])

    unknown = lookup(viewer, generate(CodeType.PLAYER))
    answers = [
        lookup(viewer, player.public_code),
        lookup(viewer, "not-a-code"),
        lookup(viewer, generate(CodeType.MATCH)),
    ]

    assert unknown.status_code == 404
    assert unknown.json() == NOT_FOUND
    for response in answers:
        assert response.status_code == 404
        assert response.json() == unknown.json()


# Queries


@pytest.mark.parametrize("rows", [1, 20])
@pytest.mark.parametrize("own", [True, False])
def test_a_fixed_number_of_queries(
    player: Player,
    rows: int,
    own: bool,
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES)
    for day in range(rows):
        for rating_format in (RatingFormat.DOUBLES, RatingFormat.MIXED_DOUBLES):
            replay_row(player, day, 1000.0 + day, rating_format)
    client = signed_in(player.account if own else UserFactory.create())

    with django_assert_num_queries(PEAK_QUERIES):
        response = client.get(peaks_path(player.public_code))

    assert set(response.json()["peaks"]) == {"doubles", "mixed_doubles"}
