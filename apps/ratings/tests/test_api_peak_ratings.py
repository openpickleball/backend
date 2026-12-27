"""A player's peak ratings at /api/v1/players/{code}/peak-ratings (#174).

Sign-in is required. The operation shows a player exactly where the rating
lookup does: to every signed-in Account while the player's Account is
active, players aged 13 to 17 included, with the same 404 for everyone
else, and a doubles category only while the player's gender division is
shown. The dates are the player's own; another Account gets one only on
singles, and only while the opponent's ratings are shown to it.
Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.models import RatingReplay
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_match_update, make_replay, make_state

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
SINGLES = RatingFormat.SINGLES
DOUBLES = RatingFormat.DOUBLES
MIXED = RatingFormat.MIXED_DOUBLES


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def recent() -> date:
    return timezone.now().date() - timedelta(days=30)


@pytest.fixture
def old() -> date:
    return timezone.now().date() - timedelta(days=800)


@pytest.fixture
def player() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def opponent() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


@pytest.fixture
def peaks(
    player: Player, opponent: Player, replay: RatingReplay, recent: date, old: date
) -> None:
    """A singles window peak and an older lifetime high against
    ``opponent``, and one mixed doubles match with both its rows."""
    for on, rating in ((recent, 4.0), (old, 4.5)):
        match, _ = saved_match(
            match_format=MatchFormat.SINGLES,
            players={Team.A: [player], Team.B: [opponent]},
            played_on=on,
        )
        make_match_update(
            match,
            replay,
            {player: (rating, rating * 20), opponent: (6.0, 95.0)},
            rating_format=SINGLES,
        )
    match, _ = saved_match(
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
        played_on=recent,
        rating_format=MIXED,
    )
    for rating_format, rating in ((DOUBLES, 3.5), (MIXED, 3.75)):
        make_match_update(
            match, replay, {player: (rating, 65.0)}, rating_format=rating_format
        )


def path(code: str) -> str:
    return f"/api/v1/players/{code}/peak-ratings"


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def read(client: Client, code: str, **params: str) -> dict[str, Any]:
    response = client.get(path(code), params)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def stranger() -> Client:
    return signed_in(UserFactory.create())


def show_division(player: Player, visibility: str) -> None:
    PlayerPrivacy.objects.filter(player=player).update(
        gender_division_visibility=visibility
    )


def peak(
    rating: float, reliability: float, on: date | None, *, official: bool = True
) -> dict[str, Any]:
    return {
        "rating": rating,
        "reliability": reliability,
        "spec_version": "spec-test",
        "demonstration": True,
        "official": official,
        "reached_on": None if on is None else on.isoformat(),
    }


# The answer


def test_the_player_sees_every_format_with_dates(
    player: Player, peaks: None, recent: date, old: date
) -> None:
    show_division(player, Visibility.PRIVATE)
    doubles = peak(3.5, 65.0, recent)
    mixed = peak(3.75, 65.0, recent, official=False)

    assert read(signed_in(player.account), player.public_code) == {
        "code": player.public_code,
        "demonstration": True,
        "window_days": 365,
        "window_start": (timezone.now().date() - timedelta(days=365)).isoformat(),
        "minimum_reliability": 60.0,
        "replay": {
            "as_of": "2026-03-31",
            "engine_version": "9.9.9",
            "config_version": "1.0.0",
            "config_fingerprint": "fedcba9876543210",
            "params_version": "v1",
            "spec_version": "spec-test",
        },
        "peaks": {
            "singles": {
                "window_peak": peak(4.0, 80.0, recent),
                "lifetime_high": peak(4.5, 90.0, old),
            },
            "doubles": {"window_peak": doubles, "lifetime_high": doubles},
            "mixed_doubles": {"window_peak": mixed, "lifetime_high": mixed},
        },
    }


def test_a_player_with_no_peak_gets_an_empty_answer(player: Player) -> None:
    # A current rating is never a stand-in for a peak.
    make_state(player)

    body = read(stranger(), player.public_code)

    assert body["peaks"] == {}
    assert body["replay"] is None
    assert body["window_days"] == 365
    assert body["minimum_reliability"] == 60.0


def _singles_match(
    player: Player,
    opponent: Player,
    replay: RatingReplay,
    on: date,
    values: tuple[float, float],
) -> None:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [opponent]},
        played_on=on,
    )
    make_match_update(
        match, replay, {player: values, opponent: (6.0, 95.0)}, rating_format=SINGLES
    )


def test_a_player_below_the_minimum_reliability_has_no_peak(
    player: Player, opponent: Player, replay: RatingReplay, recent: date
) -> None:
    _singles_match(player, opponent, replay, recent, (5.0, 59.9))

    for client in (signed_in(player.account), stranger()):
        body = read(client, player.public_code)
        assert body["peaks"] == {}
        assert body["replay"] is None
        assert body["minimum_reliability"] == 60.0


def test_a_higher_unreliable_match_changes_nothing_anyone_sees(
    player: Player, opponent: Player, peaks: None, replay: RatingReplay, recent: date
) -> None:
    # Its opponent is hidden. That takes away the date of its own peak only,
    # and it sets none.
    clients = (signed_in(player.account), stranger())
    before = [read(client, player.public_code) for client in clients]
    hidden: Player = PlayerFactory.create()
    hidden.account.is_active = False
    hidden.account.save(update_fields=["is_active"])

    _singles_match(player, hidden, replay, recent, (6.5, 59.9))

    assert [read(client, player.public_code) for client in clients] == before
    window_peak = peak(4.0, 80.0, recent)
    assert before[1]["peaks"]["singles"]["window_peak"] == window_peak


def test_the_window_peak_is_null_with_no_match_in_the_window(
    player: Player, peaks: None, old: date
) -> None:
    with override_settings(OPEN_PEAK_RATING_WINDOW_DAYS=1):
        body = read(stranger(), player.public_code)

    assert body["window_days"] == 1
    assert body["peaks"]["singles"] == {
        "window_peak": None,
        "lifetime_high": peak(4.5, 90.0, old),
    }


# Another Account


def test_another_account_sees_the_category_only_with_the_division(
    player: Player, peaks: None
) -> None:
    viewer = stranger()

    show_division(player, Visibility.PRIVATE)
    hidden = read(viewer, player.public_code)["peaks"]
    show_division(player, Visibility.SIGNED_IN)
    shown = read(viewer, player.public_code)["peaks"]

    assert set(hidden) == {"singles", "doubles"}
    assert set(shown) == {"singles", "doubles", "mixed_doubles"}
    # No doubles match is dated: its date could name the match's category.
    mixed = peak(3.75, 65.0, None, official=False)
    assert shown["mixed_doubles"] == {"window_peak": mixed, "lifetime_high": mixed}
    doubles = peak(3.5, 65.0, None)
    assert shown["doubles"] == {"window_peak": doubles, "lifetime_high": doubles}
    assert {key: shown[key] for key in hidden} == hidden


def test_equal_doubles_and_mixed_peaks_date_no_match(
    player: Player, replay: RatingReplay, recent: date
) -> None:
    # The same match set both peaks at the same value, so a date on the
    # doubles peak would date the mixed doubles match.
    match, _ = saved_match(
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
        played_on=recent,
        rating_format=MIXED,
    )
    for rating_format in (DOUBLES, MIXED):
        make_match_update(
            match, replay, {player: (4.0, 70.0)}, rating_format=rating_format
        )
    show_division(player, Visibility.SIGNED_IN)
    own = signed_in(player.account)

    for theirs in (
        read(stranger(), player.public_code)["peaks"],
        read(own, player.public_code, view_as="signed_in")["peaks"],
    ):
        doubles, mixed = theirs["doubles"], theirs["mixed_doubles"]
        assert doubles["window_peak"] == peak(4.0, 70.0, None)
        assert doubles["lifetime_high"] == peak(4.0, 70.0, None)
        assert mixed["window_peak"] == peak(4.0, 70.0, None, official=False)
        assert mixed["lifetime_high"] == peak(4.0, 70.0, None, official=False)
    mine = read(own, player.public_code)["peaks"]
    assert mine["doubles"]["window_peak"] == peak(4.0, 70.0, recent)
    assert mine["mixed_doubles"]["window_peak"]["reached_on"] == recent.isoformat()


def test_a_player_with_only_a_hidden_category_shows_no_replay(
    player: Player, replay: RatingReplay, recent: date
) -> None:
    match, _ = saved_match(
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
        played_on=recent,
        rating_format=MIXED,
    )
    make_match_update(match, replay, {player: (4.0, 70.0)}, rating_format=MIXED)
    show_division(player, Visibility.PRIVATE)

    body = read(stranger(), player.public_code)

    assert body["peaks"] == {}
    assert body["replay"] is None


def test_an_inactive_opponent_takes_the_date_but_not_the_value(
    player: Player, opponent: Player, peaks: None, recent: date, old: date
) -> None:
    dated = read(stranger(), player.public_code)["peaks"]["singles"]
    assert dated == {
        "window_peak": peak(4.0, 80.0, recent),
        "lifetime_high": peak(4.5, 90.0, old),
    }
    opponent.account.is_active = False
    opponent.account.save(update_fields=["is_active"])

    theirs = read(stranger(), player.public_code)["peaks"]
    own = read(signed_in(player.account), player.public_code)["peaks"]

    assert theirs["singles"] == {
        "window_peak": peak(4.0, 80.0, None),
        "lifetime_high": peak(4.5, 90.0, None),
    }
    assert own["singles"]["lifetime_high"] == peak(4.5, 90.0, old)


def test_the_preview_is_what_a_stranger_gets(
    player: Player, opponent: Player, peaks: None
) -> None:
    opponent.account.is_active = False
    opponent.account.save(update_fields=["is_active"])
    own = signed_in(player.account)

    for visibility in (Visibility.PRIVATE, Visibility.SIGNED_IN):
        show_division(player, visibility)
        preview = read(own, player.public_code, view_as="signed_in")
        assert preview == read(stranger(), player.public_code)
        assert preview != read(own, player.public_code)


def test_the_preview_of_another_player_is_refused(
    player: Player, opponent: Player
) -> None:
    response = signed_in(opponent.account).get(
        path(player.public_code), {"view_as": "signed_in"}
    )

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "query.view_as"


def test_a_minor_is_shown_like_an_adult(replay: RatingReplay, recent: date) -> None:
    minor: Player = PlayerFactory.create(minor=True)
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [minor], Team.B: [PlayerFactory.create()]},
        played_on=recent,
    )
    make_match_update(match, replay, {minor: (3.25, 60.0)}, rating_format=SINGLES)

    body = read(stranger(), minor.public_code)

    assert body["peaks"]["singles"]["window_peak"] == peak(3.25, 60.0, recent)


# Refusals


def test_a_signed_out_request_gets_401(player: Player, peaks: None) -> None:
    known = Client().get(path(player.public_code))
    unknown = Client().get(path(generate(CodeType.PLAYER)))

    assert known.status_code == unknown.status_code == 401
    assert known.json() == unknown.json()


def test_inactive_unknown_and_malformed_codes_get_the_same_404(
    player: Player, peaks: None
) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])
    viewer = stranger()

    for code in (player.public_code, generate(CodeType.PLAYER), "not-a-code"):
        response = viewer.get(path(code))
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


# The shape of the read


def test_the_answer_names_no_match_player_or_row(
    player: Player, opponent: Player, peaks: None, replay: RatingReplay
) -> None:
    text = signed_in(player.account).get(path(player.public_code)).content.decode()

    assert opponent.public_code not in text
    codes = Match.objects.values_list("public_code", flat=True)
    assert len(codes) == 3
    assert not [code for code in codes if code in text]
    assert '"id"' not in text
    assert player.display_name not in text


def test_the_query_count_does_not_depend_on_the_matches(
    player: Player, opponent: Player, peaks: None
) -> None:
    viewer = stranger()
    empty: Player = PlayerFactory.create()

    counts = []
    for code in (empty.public_code, player.public_code):
        with CaptureQueriesContext(connection) as queries:
            read(viewer, code)
        counts.append(len(queries.captured_queries))

    assert counts[0] == counts[1]


def test_a_read_records_no_audit_event(player: Player, peaks: None) -> None:
    before = AuditEvent.objects.count()

    read(stranger(), player.public_code)

    assert AuditEvent.objects.count() == before
