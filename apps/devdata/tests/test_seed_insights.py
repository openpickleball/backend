"""``seed_dev_data --insights`` and ``--seed`` (#727): made-up Insights data.

Every test runs in the default rolling-back transaction. One test runs the
full level, and makes every check of it, since that run is the slow one.
"""

import re
from collections import Counter
from datetime import date
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.deleted import is_deleted_email
from apps.clubs.models import Club, Organizer
from apps.devdata.insights import LEVEL_ODDS_GAP
from apps.devdata.management.commands.seed_dev_data import DEV_LOGINS
from apps.events.models import Event, EventKind
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    open_duplicate_flags,
)
from apps.network.models import NetworkSnapshot
from apps.players.age import age_on, is_adult, is_minor
from apps.players.models import GenderDivision, Player, PlayerPrivacy, Visibility
from apps.ratings.engine_adapter import load_config
from apps.ratings.models import RatingPercentile, RatingState
from apps.ratings.percentiles import (
    PERCENTILE_MINIMUM_POPULATION,
    percentile_population,
)

pytestmark = pytest.mark.match_age_limit

OFFICIAL = (MatchFormat.SINGLES, MatchFormat.DOUBLES)
# The launch minimums from the Insights proposal (docs/insights), with
# no code constant yet.
RATING_SPREAD_MINIMUM = 50
MATCHES_PER_FORMAT_MINIMUM = 100
GROUP_HEADROOM = 30
AGE_BANDS = ((18, 29), (30, 39), (40, 49), (50, 59))


@pytest.fixture
def debug_on(settings: Settings) -> None:
    settings.DEBUG = True


def _printed_logins(out: str) -> list[tuple[str, str]]:
    return re.findall(r"^\s+(\S+@\S+)\s+(\S+)$", out, flags=re.MULTILINE)


def _held() -> "Q":
    flags = open_duplicate_flags()
    return Q(status=MatchStatus.CONFIRMED) & (
        Q(pk__in=flags.values("match")) | Q(pk__in=flags.values("duplicate_of"))
    )


def _uncounted() -> dict[str, int]:
    return {
        "pending": Match.objects.filter(status=MatchStatus.PENDING).count(),
        "disputed": Match.objects.filter(status=MatchStatus.DISPUTED).count(),
        "voided": Match.objects.filter(status=MatchStatus.VOIDED).count(),
        "held": Match.objects.filter(_held()).count(),
    }


def _players_in(matches: Any) -> set[int]:
    return set(matches.values_list("participants__player", flat=True))


def _login_players(out: str) -> list[Player]:
    return [
        Player.objects.select_related("account", "privacy").get(public_code=code)
        for _, code in _printed_logins(out)
    ]


def _close_games(player: Player) -> int:
    close = 0
    for match in Match.objects.counted().filter(participants__player=player):
        for game in match.games.all():
            if abs(game.team_a_score - game.team_b_score) == 2:
                close += 1
    return close


def _fingerprint() -> dict[str, Any]:
    """What a seed run made, without OPEN Codes, row ids, or secrets.

    Players are named by their place in creation order.
    """
    players = list(Player.objects.select_related("privacy").order_by("pk"))
    place = {player.pk: index for index, player in enumerate(players)}
    flagged = set(open_duplicate_flags().values_list("match", flat=True)) | set(
        open_duplicate_flags().values_list("duplicate_of", flat=True)
    )
    matches = []
    for match in Match.objects.order_by("pk").prefetch_related("participants", "games"):
        matches.append(
            (
                sorted((p.team, place[p.player_id]) for p in match.participants.all()),
                match.played_on,
                [
                    (g.team_a_score, g.team_b_score)
                    for g in match.games.order_by("game_number")
                ],
                match.format,
                match.status,
                match.pk in flagged,
            )
        )
    return {
        "players": [
            (
                player.first_name,
                player.last_name,
                player.birth_year,
                player.birth_month,
                player.gender_division,
                player.city,
                player.region,
                tuple(getattr(player.privacy, name) for name in PlayerPrivacy.FIELDS),
            )
            for player in players
        ],
        "matches": matches,
        "ratings": sorted(
            (
                place[state.player_id],
                state.rating_format,
                state.rating,
                state.reliability,
                state.established,
            )
            for state in RatingState.objects.all()
        ),
    }


class _RolledBack(Exception):
    pass


def _run_and_roll_back(*args: str) -> dict[str, Any]:
    """Run the command in a savepoint, read what it made, and roll it back,
    so the next run sees the same empty database."""
    result: dict[str, Any] = {}
    try:
        with transaction.atomic():
            call_command("seed_dev_data", *args)
            result = _fingerprint()
            raise _RolledBack
    except _RolledBack:
        pass
    assert not Player.objects.exists()
    return result


def test_the_made_up_levels_are_in_the_units_of_the_ratings() -> None:
    """A gap in level gives the scores that the engine expects from the same
    gap in rating, so ratings spread out like the levels (ADR 0178)."""
    assert set(load_config().scale_by_scoring.values()) == {LEVEL_ODDS_GAP}


@pytest.mark.django_db
@pytest.mark.usefixtures("debug_on")
def test_refuses_players_with_insights() -> None:
    with pytest.raises(CommandError, match="--players"):
        call_command("seed_dev_data", "--insights", "sparse", "--players", "8")

    assert not Player.objects.exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("debug_on")
def test_refuses_an_unknown_level() -> None:
    with pytest.raises(CommandError):
        call_command("seed_dev_data", "--insights", "huge")


@pytest.mark.django_db
@pytest.mark.usefixtures("debug_on")
def test_empty(capsys: pytest.CaptureFixture[str]) -> None:
    call_command("seed_dev_data", "--insights", "empty", "--seed", "1")

    out = capsys.readouterr().out
    assert Club.objects.exists()
    assert Organizer.objects.exists()
    assert not Organizer.objects.filter(verified_at__isnull=True).exists()
    assert Event.objects.exists()
    assert 0 < Player.objects.count() <= 10
    assert not Match.objects.exists()
    assert not RatingState.objects.exists()
    assert len(_printed_logins(out)) == min(Player.objects.count(), DEV_LOGINS)
    assert "0 counted matches" in out
    charts = _community_charts()
    assert charts["live_predictions"] == charts["upset_rate"] == "sparse"


@pytest.mark.django_db
@pytest.mark.usefixtures("debug_on")
def test_sparse(capsys: pytest.CaptureFixture[str]) -> None:
    call_command("seed_dev_data", "--insights", "sparse", "--seed", "1")

    out = capsys.readouterr().out
    counted = Match.objects.counted()
    assert 20 <= Player.objects.count() <= 30
    assert 0 < counted.count() < MATCHES_PER_FORMAT_MINIMUM
    per_player = Counter(counted.values_list("participants__player", flat=True))
    assert per_player
    assert max(per_player.values()) <= 4
    assert not RatingState.objects.filter(established=True).exists()
    assert RatingState.objects.exists()
    charts = _community_charts()
    assert charts["matches_by_weekday"] == charts["matches_by_format"] == "sparse"
    assert charts["live_predictions"] == charts["upset_rate"] == "sparse"
    assert charts["rating_spread:singles"] == "sparse"
    assert charts["rating_spread:doubles"] == "sparse"
    for name in ("ratings_by_age", "ratings_by_division"):
        assert charts[f"{name}:singles"] == charts[f"{name}:doubles"] == "sparse"
    _assert_special_cases(out)
    assert len(_printed_logins(out)) == DEV_LOGINS
    assert f"{counted.count()} counted matches" in out


def _community_charts() -> dict[str, str]:
    """The status of each chart of the weekly (#722) and the monthly (#733)
    community release, with the format after the name of a chart of ratings."""
    assert CommunityRelease.objects.count() == len(ReleaseCadence.values)
    return {
        ":".join(filter(None, (chart["chart"], chart["rating_format"]))): chart[
            "status"
        ]
        for release in CommunityRelease.objects.all()
        for chart in release.charts
    }


def _assert_special_cases(out: str) -> None:
    """Minors, opt-outs, one deleted player, and each uncounted case."""
    counted = Match.objects.counted()
    in_counted = _players_in(counted)
    first_login = _login_players(out)[0]

    minors = [
        player
        for player in Player.objects.select_related("privacy")
        if player.birth_year is not None
        and is_minor(player.birth_year, player.birth_month)
    ]
    assert minors
    for minor in minors:
        assert minor.pk in in_counted
        for name in PlayerPrivacy.SETTINGS:
            assert getattr(minor.privacy, name) == Visibility.PRIVATE

    opted_out = PlayerPrivacy.objects.filter(
        ranking_visibility=Visibility.PRIVATE,
        stats_visibility=Visibility.PRIVATE,
        player__birth_year__isnull=False,
    ).exclude(player__in=[minor.pk for minor in minors])
    assert opted_out.exists()
    for privacy in opted_out:
        assert is_adult(privacy.player.birth_year, privacy.player.birth_month)
        assert privacy.player.pk in in_counted

    deleted = list(
        get_user_model().objects.filter(is_active=False).select_related("player")
    )
    assert len(deleted) == 1
    assert is_deleted_email(deleted[0].email)
    deleted_player = deleted[0].player
    assert deleted_player.birth_year is None
    assert deleted_player.pk in in_counted

    uncounted = _uncounted()
    for case, number in uncounted.items():
        assert number >= 2, case
    for case_query in (
        Q(status=MatchStatus.PENDING),
        Q(status=MatchStatus.DISPUTED),
        Q(status=MatchStatus.VOIDED),
        _held(),
    ):
        assert Match.objects.filter(
            case_query, participants__player=first_login
        ).exists(), case_query
    assert f"{uncounted['pending']} pending" in out
    assert f"{uncounted['held']} held" in out


@pytest.mark.django_db
@pytest.mark.usefixtures("debug_on")
def test_a_seed_repeats_its_data() -> None:
    first = _run_and_roll_back("--insights", "sparse", "--seed", "7")
    again = _run_and_roll_back("--insights", "sparse", "--seed", "7")
    other = _run_and_roll_back("--insights", "sparse", "--seed", "8")

    assert first["players"]
    assert first["ratings"]
    assert first == again
    assert first["players"] != other["players"]
    assert first["matches"] != other["matches"]


@pytest.mark.django_db
@pytest.mark.usefixtures("debug_on")
def test_a_seed_repeats_the_default_data() -> None:
    first = _run_and_roll_back("--players", "8", "--seed", "7")
    again = _run_and_roll_back("--players", "8", "--seed", "7")
    other = _run_and_roll_back("--players", "8", "--seed", "8")

    assert len(first["players"]) == 8
    assert len(first["matches"]) == 16
    # With a seed the ratings come from one replay, not from live updates,
    # which never run here (their on-commit callbacks never fire).
    assert first["ratings"]
    assert first == again
    assert first != other


@pytest.mark.django_db
@pytest.mark.usefixtures("debug_on")
def test_full(capsys: pytest.CaptureFixture[str]) -> None:
    call_command("seed_dev_data", "--insights", "full", "--seed", "1")

    out = capsys.readouterr().out
    counted = Match.objects.counted()
    today = timezone.localdate()

    for rating_format in OFFICIAL:
        population = percentile_population(rating_format)
        assert population.count() >= 60
        assert population.count() > RATING_SPREAD_MINIMUM
        assert population.count() > PERCENTILE_MINIMUM_POPULATION
        assert RatingPercentile.objects.filter(rating_format=rating_format).count() == (
            population.count()
        )
        in_format = counted.filter(format=rating_format)
        assert in_format.count() >= MATCHES_PER_FORMAT_MINIMUM
    assert (
        len({(d.year, d.month) for d in counted.values_list("played_on", flat=True)})
        >= 6
    )
    assert {d.weekday() for d in counted.values_list("played_on", flat=True)} == set(
        range(7)
    )
    assert set(counted.values_list("match_type", flat=True)) == {EventKind.TOURNAMENT}

    logins = _login_players(out)
    assert len(logins) == DEV_LOGINS
    for player in logins:
        assert is_adult(player.birth_year, player.birth_month)
        mine = counted.filter(participants__player=player)
        assert mine.count() >= 5
        for rating_format in OFFICIAL:
            assert mine.filter(format=rating_format).count() >= 3
            assert percentile_population(rating_format).filter(player=player).exists()
        assert _close_games(player) >= 5

    # Headroom for the group charts: adults in the doubles population.
    doubles = [
        state.player
        for state in percentile_population(MatchFormat.DOUBLES).select_related(
            "player__privacy"
        )
        if is_adult(state.player.birth_year, state.player.birth_month)
    ]
    shown = Visibility.SIGNED_IN
    divisions = Counter(
        p.gender_division
        for p in doubles
        if p.privacy.gender_division_visibility == shown
    )
    assert divisions[GenderDivision.MENS] >= GROUP_HEADROOM
    assert divisions[GenderDivision.WOMENS] >= GROUP_HEADROOM
    regions = Counter(
        p.region
        for p in doubles
        if p.privacy.city_region_visibility == shown
        and p.privacy.area_ranking_visibility == shown
    )
    assert sum(1 for n in regions.values() if n >= GROUP_HEADROOM) >= 4
    january = date(today.year, 1, 1)
    bands = Counter(
        band
        for p in doubles
        if p.privacy.age_group_visibility == shown
        for band in AGE_BANDS
        if band[0] <= age_on(p.birth_year, p.birth_month, january) <= band[1]
    )
    for band in AGE_BANDS:
        assert bands[band] >= GROUP_HEADROOM, band

    # Ratings come from one full replay, so none is provisional.
    assert not RatingState.objects.filter(
        Q(calculated_as_of__isnull=True) | Q(live_updates_since_recalculation__gt=0)
    ).exists()
    assert NetworkSnapshot.objects.exists()
    assert _community_charts() == {
        "rating_spread:singles": "published",
        "rating_spread:doubles": "published",
        "ratings_by_age:singles": "published",
        "ratings_by_age:doubles": "published",
        "ratings_by_division:singles": "published",
        "ratings_by_division:doubles": "published",
        "matches_by_month": "published",
        "matches_by_weekday": "published",
        "matches_by_format": "published",
        "live_predictions": "published",
        "upset_rate": "published",
    }
    _assert_special_cases(out)
