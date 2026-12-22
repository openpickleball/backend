"""Community stats from real records: who is counted, and who may ask (#721).

``apps.insights.disclosure`` reads no row. These tests give it what its
callers must give it: ``percentile_population()`` with each player's own
settings, and ``Match.objects.counted()``. Made-up data only.
"""

import secrets
from collections import Counter
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.insights.disclosure import (
    AgePlayer,
    Disclosure,
    DivisionPlayer,
    PublishedChart,
    StatePlayer,
    WithheldChart,
    matches_by_format,
    matches_by_month,
    players_by_state,
    rating_spread,
    ratings_by_age,
    ratings_by_division,
)
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
)
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.age import is_adult
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.percentiles import percentile_population
from apps.ratings.tests.factories import make_state
from config.api import api

pytestmark = pytest.mark.django_db

AS_OF = date(2026, 3, 31)
MONTH = date(2026, 3, 1)
SHOWN = Visibility.SIGNED_IN
INSIGHTS = "/api/v1/insights/"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def rated(rating: float, **player: Any) -> Player:
    """An adult in rankings with an established, replayed doubles rating."""
    made: Player = PlayerFactory.create(**player)
    make_state(
        made,
        rating_format=RatingFormat.DOUBLES,
        rating=rating,
        established=True,
        calculated_as_of=AS_OF,
        live_updates_since_recalculation=0,
    )
    return made


def fifty_players() -> list[Player]:
    """The fewest players a rating spread needs, in three bands."""
    return [rated(3.0 + 0.5 * (number % 3)) for number in range(50)]


def spread() -> Disclosure:
    return rating_spread(
        percentile_population("doubles").values_list("rating", flat=True),
        rating_format="doubles",
        version=None,
    )


def is_published(result: Disclosure) -> bool:
    return isinstance(result.chart, PublishedChart)


def set_privacy(player: Player, **changes: str) -> None:
    update_privacy(player=player, actor=player.account, changes=changes)


# CS1 and CS5: the rankings


def test_cs05_a_player_who_leaves_rankings_leaves_the_next_release() -> None:
    players = fifty_players()
    assert is_published(spread())

    set_privacy(players[0], ranking_visibility=Visibility.PRIVATE)

    assert isinstance(spread().chart, WithheldChart)


def _provisional(player: Player) -> None:
    state = RatingState.objects.get(player=player)
    state.live_updates_since_recalculation = 1
    state.save()


def _not_established(player: Player) -> None:
    state = RatingState.objects.get(player=player)
    state.established = False
    state.save()


def _inactive(player: Player) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])


@pytest.mark.parametrize("change", [_provisional, _not_established, _inactive])
def test_cs01_only_the_percentile_population_is_counted(change: Any) -> None:
    players = fifty_players()
    assert is_published(spread())

    change(players[0])

    assert not is_published(spread())


def test_cs01_singles_and_doubles_are_counted_apart() -> None:
    fifty_players()

    singles = rating_spread(
        percentile_population("singles").values_list("rating", flat=True),
        rating_format="singles",
        version=None,
    )

    assert not is_published(singles)


def test_cs03_a_player_under_18_is_not_in_the_spread() -> None:
    players = fifty_players()
    set_privacy(players[0], ranking_visibility=Visibility.PRIVATE)
    rated(3.0, minor=True)
    assert not is_published(spread())

    rated(3.0)
    assert is_published(spread())


# CS2: the detail's own setting


def detail_charts() -> dict[str, Disclosure]:
    """The three detail charts, from the population and its settings."""
    today = timezone.now().date()
    rows = list(percentile_population("doubles").select_related("player__privacy"))
    people = [(row.rating, row.player, row.player.privacy) for row in rows]
    return {
        "age": ratings_by_age(
            [
                AgePlayer(
                    birth_year=player.birth_year,
                    rating=rating,
                    shows_age=privacy.age_group_visibility == SHOWN,
                )
                for rating, player, privacy in people
            ],
            rating_format="doubles",
            release_year=today.year,
            previous=(),
        ),
        "division": ratings_by_division(
            [
                DivisionPlayer(
                    division=player.gender_division,
                    rating=rating,
                    shows_division=privacy.gender_division_visibility == SHOWN,
                    adult_on_release_day=is_adult(
                        player.birth_year, player.birth_month, today
                    ),
                )
                for rating, player, privacy in people
            ],
            rating_format="doubles",
            previous=(),
        ),
        "state": players_by_state(
            [
                StatePlayer(
                    state=player.region,
                    shows_region=privacy.city_region_visibility == SHOWN,
                    shows_in_area_rankings=privacy.area_ranking_visibility == SHOWN,
                    adult_on_release_day=is_adult(
                        player.birth_year, player.birth_month, today
                    ),
                )
                for _, player, privacy in people
            ],
            rating_format="doubles",
            previous=(),
        ),
    }


def test_cs02_hiding_one_detail_leaves_only_that_chart() -> None:
    this_year = timezone.now().year
    # 25 in each division and in each of four states and four age bands.
    players = [
        rated(
            3.0,
            gender_division=("mens", "womens")[number % 2],
            region=("Florida", "Ohio", "Texas", "Utah")[number // 25],
            birth_year=this_year - (25, 35, 45, 55)[number // 25],
        )
        for number in range(100)
    ]
    for player in players:
        set_privacy(
            player,
            age_group_visibility=SHOWN,
            gender_division_visibility=SHOWN,
            city_region_visibility=SHOWN,
            area_ranking_visibility=SHOWN,
        )
    before = detail_charts()
    assert {name for name, chart in before.items() if is_published(chart)} == {
        "age",
        "division",
        "state",
    }

    set_privacy(players[0], area_ranking_visibility=Visibility.PRIVATE)

    after = detail_charts()
    assert not is_published(after["state"])
    assert after["age"] == before["age"]
    assert after["division"] == before["division"]

    set_privacy(players[0], age_group_visibility=Visibility.PRIVATE)

    after_age = detail_charts()
    assert after_age["age"] != before["age"]
    assert after_age["division"] == before["division"]


# CS4: every counted match


def played(status: MatchStatus = MatchStatus.CONFIRMED) -> Match:
    match: Match = MatchFactory.create(
        games=False, participants=False, format=MatchFormat.DOUBLES, played_on=MONTH
    )
    raw_update(match, status=status)
    return match


def by_month() -> Disclosure:
    months = Match.objects.counted().values_list("played_on", flat=True)
    counts = Counter(played_on.replace(day=1) for played_on in months)
    return matches_by_month(counts, first=MONTH, last=MONTH)


def test_cs04_a_match_chart_counts_confirmed_matches_that_are_not_held() -> None:
    matches = [played() for _ in range(9)]
    played(MatchStatus.PENDING)
    played(MatchStatus.DISPUTED)
    played(MatchStatus.VOIDED)
    assert not is_published(by_month())

    matches.append(played())
    assert is_published(by_month())

    MatchFlag.objects.create(
        match=matches[0],
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=matches[1],
    )
    assert not is_published(by_month())


def test_cs04_match_format_is_what_a_format_chart_counts() -> None:
    played()
    formats = Counter(Match.objects.counted().values_list("format", flat=True))

    # Refused if it were a category format.
    assert not is_published(matches_by_format(formats))


# CS23: every community stats operation, now and later


def insights_paths() -> list[str]:
    paths = api.get_openapi_schema()["paths"]
    return sorted(path for path in paths if path.startswith(INSIGHTS))


def test_cs23_every_operation_needs_an_active_account_and_is_not_stored() -> None:
    account = PlayerFactory.create().account
    client = Client()
    client.force_login(account)
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=" ".join(Scope),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    partner = {"Authorization": f"Bearer {raw}"}

    paths = insights_paths()
    assert paths
    for path in paths:
        assert set(api.get_openapi_schema()["paths"][path]) == {"get"}
        answer = client.get(path)
        assert answer.status_code == 200, path
        assert "no-store" in answer["Cache-Control"], path
        assert Client().get(path).status_code == 401, path
        assert Client().get(path, headers=partner).status_code == 401, path

    account.is_active = False
    account.save(update_fields=["is_active"])
    for path in paths:
        assert client.get(path).status_code == 401, path
