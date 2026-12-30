"""The change sent for a match is that of the shown ratings (#863, ADR 0170).

A change under parameter set ``v2`` is the shown rating after minus the shown
one before, each at two decimals. Under ``v1`` it is the engine's ``delta``.
The set is that of the match's stored update: its replay's, or for a live
update that of the history rows written with it, never the setting's or the
newest replay's. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.auth import get_user_model
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, MatchFormat, Team
from apps.players.models import Player
from apps.ratings.explanations import CANNOT_EXPLAIN, own_match_change
from apps.ratings.match_changes import player_rating_changes, viewer_rating_changes
from apps.ratings.models import MatchUpdate, RatingChangeKind, RatingReplay
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_replay

pytestmark = pytest.mark.django_db

LIVE = RatingChangeKind.LIVE_UPDATE
UP_LITTLE = "Your rating went up, by less than 0.01."


@pytest.fixture
def played() -> tuple[Match, Player]:
    """A mixed doubles match, which moves the doubles rating, and a player."""
    match, players = saved_match()
    return match, players[Team.A][0]


def _rated(
    match: Match,
    before: float,
    after: float,
    *,
    replay: RatingReplay | None = None,
    live_params: str | None = None,
) -> None:
    """What production stores for ``match`` in doubles: every player moves
    from ``before`` to ``after``. A live update's history rows have the set
    ``live_params``."""
    players = [row.player for row in match.participants.select_related("player")]
    delta = round(after - before, 5)
    MatchUpdate(
        match=match,
        replay=replay,
        rating_format=MatchFormat.DOUBLES,
        expected_a=0.5,
        actual_a=0.7,
        win_probability_a=0.5,
        players={
            str(player.public_code): {
                "rating_before": before,
                "rating_after": after,
                "delta": delta,
                "reliability_after": 70.0,
            }
            for player in players
        },
    ).save()
    if live_params is not None:
        for player in players:
            make_history(
                player,
                rating=after,
                params_version=live_params,
                kind=LIVE,
                match=match,
                delta=delta,
            )


def _own(match: Match, player: Player) -> tuple[float, float]:
    """The player's change on their match list, and on the match itself."""
    listed = viewer_rating_changes(player.account, [match.pk])[match.pk]
    alone = own_match_change(player, player.account, match).change
    assert alone is not None
    return listed.delta, alone.delta


@pytest.mark.parametrize(
    ("params_version", "sent"), [("v2", 0.01), (None, 0.01), ("v1", 0.03)]
)
def test_a_replays_change_goes_by_the_replays_set(
    played: tuple[Match, Player], params_version: str | None, sent: float
) -> None:
    match, player = played
    # The live rows are of another set, and a replay with no set stays so.
    _rated(
        match,
        1.8,
        1.83,
        replay=make_replay(params_version=params_version),
        live_params="v1" if params_version != "v1" else "v2",
    )
    assert _own(match, player) == (sent, sent)


@pytest.mark.parametrize(
    ("live_params", "replay_params", "sent"), [("v2", "v1", 0.01), ("v1", "v2", 0.03)]
)
def test_a_live_change_goes_by_its_own_history_rows(
    played: tuple[Match, Player],
    settings: Any,
    live_params: str,
    replay_params: str,
    sent: float,
) -> None:
    """Never by the newest replay, nor by the setting."""
    settings.OPEN_ENGINE_PARAMETER_SET = replay_params
    match, player = played
    make_replay(params_version=replay_params)
    # A category row of another set: the change is about doubles only.
    make_history(
        player,
        kind=LIVE,
        match=match,
        delta=0.5,
        rating_format=match.rating_format,
        params_version=replay_params,
    )
    _rated(match, 1.8, 1.83, live_params=live_params)
    assert _own(match, player) == (sent, sent)


def test_someone_elses_view_shows_the_change_of_the_history(
    played: tuple[Match, Player],
) -> None:
    match, player = played
    viewer = UserFactory.create()
    make_history(player, rating=1.8, params_version="v2")
    _rated(match, 1.8, 1.83, live_params="v2")
    changes = player_rating_changes(player, viewer, [match.pk])
    assert changes[match.pk].delta == 0.01


def test_a_change_across_two_sets_is_not_listed(played: tuple[Match, Player]) -> None:
    match, player = played
    make_history(player, rating=3.0, params_version="v1")
    _rated(match, 1.8, 1.83, live_params="v2")
    assert player_rating_changes(player, UserFactory.create(), [match.pk]) == {}


def test_the_text_goes_by_the_real_direction_and_the_sent_size(
    played: tuple[Match, Player], django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    match, player = played
    _rated(match, 1.5, 1.52, live_params="v2")
    with django_assert_num_queries(1):
        found = own_match_change(player, player.account, match)
    assert found.change is not None
    assert found.change.delta == 0.0
    assert found.explanation is not None
    assert UP_LITTLE in found.explanation


def test_a_change_that_is_sent_is_not_called_little(
    played: tuple[Match, Player],
) -> None:
    """3.004 to 3.006 is sent as 3.00 to 3.01."""
    match, player = played
    _rated(match, 3.004, 3.006, live_params="v2")
    found = own_match_change(player, player.account, match)
    assert found.change is not None
    assert found.change.delta == 0.01
    assert found.explanation is not None
    assert "You did better than expected, so your rating went up." in found.explanation


def test_a_match_with_a_hidden_player_has_the_sent_change_too(
    played: tuple[Match, Player],
) -> None:
    match, player = played
    _rated(match, 1.8, 1.83, live_params="v2")
    rival = match.participants.exclude(player=player).select_related("player")[0]
    get_user_model().objects.filter(pk=rival.player.account_id).update(is_active=False)
    found = own_match_change(player, player.account, match)
    assert found.change is not None
    assert (found.change.delta, found.explanation) == (0.01, CANNOT_EXPLAIN)
