"""Made-up matches, ratings, and releases for the community chart tests
(#722, #723, #733, #735), and a second way to build the detail charts: the state
chart, which no release builds yet, and the others to compare with."""

from collections.abc import Collection, Mapping
from datetime import UTC, date, datetime, time
from typing import Any

from apps.accounts.tests.factories import UserFactory
from apps.insights.community import chosen_team
from apps.insights.disclosure import (
    AgePlayer,
    CommunityChart,
    Disclosure,
    DivisionPlayer,
    PublishedChart,
    StatePlayer,
    players_by_state,
    ratings_by_age,
    ratings_by_division,
)
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.matches.models import (
    Game,
    Match,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.players.age import is_adult
from apps.players.models import Player, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.percentiles import percentile_population
from apps.ratings.tests.factories import make_state

SHOWN = Visibility.SIGNED_IN


def matches(count: int, played_on: date, **values: Any) -> list[Match]:
    """Counted matches with no players: the match charts never read one."""
    submitter = UserFactory.create()
    return [
        MatchFactory.create(
            **{
                "status": MatchStatus.CONFIRMED,
                "format": MatchFormat.DOUBLES,
                "played_on": played_on,
                "submitted_by_user": submitter,
                "participants": False,
                "games": False,
                **values,
            }
        )
        for _ in range(count)
    ]


def record(played: Match, day: date, at: time = time(12)) -> None:
    """As if ``played`` had been recorded on ``day``, in UTC."""
    raw_update(played, created_at=datetime.combine(day, at, UTC))


def store_update(
    played: Match,
    chance_a: float | None,
    replay: RatingReplay | None,
    rating_format: str | None = None,
) -> None:
    """What a replay, or a live update with no ``replay``, stores for a match:
    team A's chance to win. No chart reads the players' values."""
    MatchUpdate.objects.create(
        match=played,
        replay=replay,
        rating_format=rating_format or played.format,
        expected_a=0.5,
        actual_a=0.5,
        win_probability_a=chance_a,
        players={},
    )


def play_game(played: Match, winner: Team | None) -> None:
    """The one game of a match. With no ``winner`` it is even, which no real
    counted match is."""
    a, b = {Team.A: (11, 7), Team.B: (7, 11), None: (7, 7)}[winner]
    Game.objects.create(match=played, game_number=1, team_a_score=a, team_b_score=b)


def predicted_matches(
    count: int,
    chance: float,
    replay: RatingReplay | None,
    *,
    wins: int = 0,
    team: Team | None = None,
    played_on: date = date(2026, 6, 1),
    recorded_on: date | None = None,
    **values: Any,
) -> list[Match]:
    """Counted matches in which ``team`` had ``chance`` to win, and won the
    first ``wins`` of them. Without a ``team`` it is the one that the live
    predictions count. Recorded on the day they were played, unless told."""
    played = matches(count, played_on, **values)
    for number, match in enumerate(played):
        side = team or chosen_team(match.public_code)
        other = Team.B if side == Team.A else Team.A
        record(match, recorded_on or played_on)
        play_game(match, side if number < wins else other)
        store_update(match, chance if side == Team.A else 1 - chance, replay)
    return played


def rate(
    player: Player,
    rating: float,
    rating_format: str = RatingFormat.DOUBLES,
    **values: Any,
) -> None:
    """An established rating from a replay, with no live update since."""
    make_state(
        player,
        **{
            "rating_format": rating_format,
            "rating": rating,
            "established": True,
            "calculated_as_of": date(2026, 6, 28),
            "live_updates_since_recalculation": 0,
            **values,
        },
    )


def rated(
    count: int, rating: float, rating_format: str = RatingFormat.DOUBLES, **player: Any
) -> list[Player]:
    """``count`` adults in rankings, each with this rating in one format."""
    players: list[Player] = PlayerFactory.create_batch(count, **player)
    for made in players:
        rate(made, rating, rating_format)
    return players


def detail_charts(
    today: date, previous: Mapping[str, Collection[str]] | None = None
) -> list[Disclosure]:
    """The doubles charts by age, division, and state, from the population and
    each player's own settings. ``previous`` is the last release's
    ``large_enough``."""
    kept = previous or {}
    rows = percentile_population("doubles").select_related("player__privacy")
    people = [
        (
            row.rating,
            row.player,
            row.player.privacy,
            is_adult(row.player.birth_year, row.player.birth_month, today),
        )
        for row in rows
    ]
    return [
        ratings_by_age(
            [
                AgePlayer(
                    birth_year=player.birth_year,
                    rating=rating,
                    shows_age=privacy.age_group_visibility == SHOWN,
                )
                for rating, player, privacy, _ in people
            ],
            rating_format="doubles",
            release_year=today.year,
            previous=kept.get("ratings_by_age:doubles", ()),
            version=None,
        ),
        ratings_by_division(
            [
                DivisionPlayer(
                    division=player.gender_division,
                    rating=rating,
                    shows_division=privacy.gender_division_visibility == SHOWN,
                    adult_on_release_day=adult,
                )
                for rating, player, privacy, adult in people
            ],
            rating_format="doubles",
            previous=kept.get("ratings_by_division:doubles", ()),
            version=None,
        ),
        players_by_state(
            [
                StatePlayer(
                    state=player.region,
                    shows_region=privacy.city_region_visibility == SHOWN,
                    shows_in_area_rankings=privacy.area_ranking_visibility == SHOWN,
                    adult_on_release_day=adult,
                )
                for _, player, privacy, adult in people
            ],
            rating_format="doubles",
            previous=kept.get("players_by_state:doubles", ()),
        ),
    ]


def made_up_chart(
    chart: CommunityChart,
    *,
    rating_format: str | None = None,
    large_enough: tuple[str, ...] = (),
) -> Disclosure:
    return Disclosure(
        chart=PublishedChart(
            chart=chart, rating_format=rating_format, demonstration=False, groups=()
        ),
        large_enough=large_enough,
    )


def stored(cadence: str = ReleaseCadence.WEEKLY) -> CommunityRelease:
    return CommunityRelease.objects.get(cadence=cadence)
