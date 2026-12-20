"""Storing Rating Notices (#58, ADR 0145).

A rating change that comes from the player's own matches marks the
player's ``RatingNotice``; the daily sender emails it later. Nothing is
stored while ``RATING_CHANGE_EMAILS_ENABLED`` is off, for a doubles
category, for a replay that only moved numbers, or for a replay under
another engine version, spec version, or parameter set. Made-up data only.
"""

import logging
from datetime import date, timedelta
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, Team
from apps.matches.tests.factories import void_for_test
from apps.players.models import GenderDivision, Player
from apps.ratings import notices
from apps.ratings.models import (
    RatingHistory,
    RatingNotice,
    RatingReplayRequest,
    RatingState,
    ReplayReason,
)
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import MIXED, PLAYED_ON, saved_match
from apps.ratings.tests.notices import replayed, verified_player

pytestmark = pytest.mark.django_db

MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}
AS_OF = date(2026, 3, 31)


@pytest.fixture(autouse=True)
def _emails_on(settings: Settings) -> None:
    settings.RATING_CHANGE_EMAILS_ENABLED = True


def _singles(**kwargs: Any) -> tuple[Match, dict[Team, list[Player]]]:
    if "players" not in kwargs:
        kwargs["divisions"] = MENS_SINGLES
    return saved_match(
        match_format=MatchFormat.SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        **kwargs,
    )


def _replay(as_of: date) -> None:
    RatingReplayRequest.objects.create(
        earliest_date=PLAYED_ON, reason=ReplayReason.SCHEDULED
    )
    assert replay_ratings(as_of=as_of) == ReplayOutcome.REPLAYED


def test_a_live_update_marks_the_first_change() -> None:
    match, players = _singles()
    [player] = players[Team.A]

    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    notice = RatingNotice.objects.get(player=player)
    assert notice.singles_since == RatingHistory.objects.get(player=player)
    assert notice.doubles_since is None
    assert notice.waiting_since is not None
    assert notice.sent_on is None


def test_a_later_change_keeps_the_first_marker() -> None:
    player = verified_player()
    first = replayed(player, 3.4, matches_played=1)
    waiting_since = RatingNotice.objects.get(player=player).waiting_since

    replayed(player, 3.5, matches_played=2)
    singles = replayed(player, 3.1, matches_played=1, rating_format="singles")

    notice = RatingNotice.objects.get(player=player)
    assert notice.doubles_since == first
    assert notice.singles_since == singles
    assert notice.waiting_since == waiting_since


def test_a_category_never_marks_a_notice() -> None:
    match, players = saved_match(
        divisions=MIXED, event=EventFactory.create(kind=EventKind.TOURNAMENT)
    )
    player = players[Team.A][0]

    update_ratings_for_match(match.pk)

    formats = RatingHistory.objects.filter(player=player).values_list(
        "rating_format", flat=True
    )
    assert set(formats) == {"mixed_doubles", "doubles"}
    notice = RatingNotice.objects.get(player=player)
    assert notice.singles_since is None
    assert notice.doubles_since is not None
    assert notice.doubles_since.rating_format == "doubles"


@pytest.mark.parametrize(
    "rating_format", ["mixed_doubles", "doubles_men", "doubles_women"]
)
def test_a_category_alone_stores_nothing(rating_format: str) -> None:
    player = verified_player()

    replayed(player, 3.4, matches_played=1, rating_format=rating_format)

    assert not RatingNotice.objects.exists()


def test_nothing_is_stored_while_the_flag_is_off(
    settings: Settings,
) -> None:
    settings.RATING_CHANGE_EMAILS_ENABLED = False
    match, players = _singles()

    update_ratings_for_match(match.pk)

    assert RatingState.objects.filter(player=players[Team.A][0]).exists()
    assert not RatingNotice.objects.exists()


def test_a_replay_that_only_moved_the_date_stores_nothing() -> None:
    match, _ = _singles()
    update_ratings_for_match(match.pk)
    RatingNotice.objects.all().delete()
    _replay(AS_OF)
    rows = RatingHistory.objects.count()

    _replay(AS_OF + timedelta(days=200))

    assert RatingHistory.objects.count() > rows
    assert not RatingNotice.objects.exists()


def test_a_replay_that_counts_a_late_match_marks_its_players_only() -> None:
    first, players = _singles()
    _singles()
    _replay(AS_OF)
    RatingNotice.objects.all().delete()
    # Played before the first match, so only a replay can count it.
    _singles(players=players, played_on=first.played_on - timedelta(days=3))
    _replay(AS_OF)

    marked = set(RatingNotice.objects.values_list("player_id", flat=True))
    assert marked == {player.pk for team in Team for player in players[team]}


@pytest.mark.parametrize(
    "change",
    [
        {"provenance": {"engine_version": "9.9.10"}},
        {"spec_version": "spec-test-2"},
        {"provenance": {"parameter_fingerprint": "fedcba9876543210"}},
    ],
    ids=["engine", "spec", "parameters"],
)
def test_a_replay_under_other_rules_stores_nothing(change: dict[str, Any]) -> None:
    player = verified_player()
    replayed(player, 3.4, matches_played=1)
    RatingNotice.objects.all().delete()

    replayed(player, 3.9, matches_played=2, **change)

    assert not RatingNotice.objects.exists()


def test_a_live_update_after_an_engine_release_is_marked() -> None:
    match, players = _singles()
    update_ratings_for_match(match.pk)
    [player] = players[Team.A]
    state = RatingState.objects.get(player=player)
    state.engine_version = "0.0.1"
    state.save()
    RatingNotice.objects.all().delete()
    later, _ = _singles(players=players, played_on=PLAYED_ON + timedelta(days=1))

    assert update_ratings_for_match(later.pk) == LiveUpdateOutcome.UPDATED

    assert RatingNotice.objects.filter(player=player).exists()


def test_a_player_who_turned_the_emails_off_is_not_marked() -> None:
    player = verified_player()
    Player.objects.filter(pk=player.pk).update(rating_change_emails=False)

    # ``player`` still says on: the stored row decides.
    replayed(player, 3.4, matches_played=1)

    assert not RatingNotice.objects.exists()


def test_an_inactive_account_is_not_marked() -> None:
    player = verified_player()
    User.objects.filter(pk=player.account_id).update(is_active=False)

    replayed(player, 3.4, matches_played=1)

    assert not RatingNotice.objects.exists()


def test_a_player_aged_13_to_17_is_marked_like_an_adult() -> None:
    player = verified_player(minor=True)

    replayed(player, 3.4, matches_played=1)

    assert RatingNotice.objects.filter(player=player).exists()


def test_a_removed_rating_stores_nothing() -> None:
    match, _ = _singles()
    update_ratings_for_match(match.pk)
    RatingNotice.objects.all().delete()
    void_for_test(match)
    _replay(AS_OF)

    assert not RatingState.objects.exists()
    assert not RatingNotice.objects.exists()


def test_a_replay_with_unchanged_matches_adds_no_query(settings: Settings) -> None:
    match, _ = _singles()
    update_ratings_for_match(match.pk)
    _replay(AS_OF)
    counts = []
    for enabled, days in ((False, 100), (True, 200)):
        settings.RATING_CHANGE_EMAILS_ENABLED = enabled
        with CaptureQueriesContext(connection) as captured:
            _replay(AS_OF + timedelta(days=days))
        counts.append(len(captured))

    assert counts[0] == counts[1]


def test_a_failed_store_keeps_the_rating_change(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    player = verified_player()

    def fail(*args: object) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT made_up_secret FROM made_up_table")

    monkeypatch.setattr(notices, "_mark", fail)

    with caplog.at_level(logging.WARNING, logger="apps.ratings.notices"):
        history = replayed(player, 3.4, matches_played=1)

    # The transaction still works: the failure stayed in its savepoint.
    assert RatingState.objects.get(player=player).rating == 3.4
    assert RatingHistory.objects.filter(pk=history.pk).exists()
    assert not RatingNotice.objects.exists()
    [line] = caplog.messages
    assert line == (
        f"Could not store the rating notice for player {player.pk} (ProgrammingError)."
    )
    assert caplog.records[0].exc_info is None


def test_the_soft_time_limit_still_stops_the_rating_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = verified_player()

    def out_of_time(*args: object) -> None:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(notices, "_mark", out_of_time)

    with pytest.raises(SoftTimeLimitExceeded):
        replayed(player, 3.4, matches_played=1)


def test_the_notice_names_no_player() -> None:
    player = verified_player()
    replayed(player, 3.4, matches_played=1)

    notice = RatingNotice.objects.get(player=player)

    assert str(notice) == f"Rating notice {notice.pk}"
