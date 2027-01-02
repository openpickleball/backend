"""Made-up development data for the Insights screens (#727).

``seed_insights(level=...)`` fills an empty database for one of three
levels, so each Insights state can be seen:

- ``empty``: Clubs, verified Organizers, Events, and a few Players, with
  no match and no rating.
- ``sparse``: some matches, under most minimums: each Player is in at most
  four counted matches, so no rating is established.
- ``full``: past every launch chart's minimum in the Insights proposal
  and ADR 0153, with room to spare: established singles and doubles
  ratings for well over 50 players, in at least four rating groups after
  ADR 0153 merges its bands (each player has a hidden level that sets
  their games' point shares),
  over 100 counted matches in each format across the past year, and at
  least 30 players in each gender division, in each of five regions (the
  state chart hides one more beside the empty states, and four stay), and
  in each of four age groups. The live predictions and the upset rate
  (#735) show too. Time of day is not built.

Sparse and full also have players aged 13 to 17 (with their private
defaults), adults who turned their ranking and stats private, one player
who deleted their Account after playing, and pending, disputed, voided,
and held matches, at least one of each with the first dev login Player.

Every record goes through the factories and services, as in
``apps.devdata.seed``: matches through ``record_match()``, each status
change through the workflow services, the opt-outs through
``update_privacy()``, and the deletion through ``delete_account()``.
Ratings come from one ``recompute_ratings()`` after the last match, not
from live updates, so they are the same in every run with one seed; then
the percentiles and the network snapshot are refreshed, and the
community charts are released: the weekly ones, the rating spread included
(#722, #723), the live predictions and the upset rate, which have a release
of their own (#735, ADR 0164), and the monthly ones, the ratings by age and
by division (#733).

The scheduled matches are dated over the past year, past the 30-day
limit on a new match (#594, ADR 0133). Each passes the day it was played
as ``received_on``, the path a CSV upload takes for its upload day, so
every match is still checked against that limit as of that day. Each
stays inside its Event's dates. The uncounted matches are recent and
recorded as of today.

Each match gets its own sequence number, so the engine orders a day's
matches the same way in every run.

This module imports factory_boy and Faker through ``apps.devdata.seed``,
so only ``seed_dev_data`` imports it, after its DEBUG check.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from itertools import count
from random import Random
from typing import TYPE_CHECKING

from django.utils import timezone
from faker import Faker

from apps.accounts.deletion import delete_account
from apps.devdata.seed import (
    CLUBS,
    ORGANIZERS,
    PLAYERS_PER_TEAM,
    DevLogin,
    Source,
    build_sources,
    reset_account_sequence,
    verify_login_address,
)
from apps.events.models import EventKind
from apps.insights.community import (
    release_monthly_charts,
    release_prediction_charts,
    release_weekly_charts,
)
from apps.insights.models import CommunityRelease
from apps.matches.models import (
    BestOf,
    GameTarget,
    Match,
    MatchFormat,
    MatchStatus,
    ScoringType,
    Team,
    open_duplicate_flags,
)
from apps.matches.services import record_match
from apps.matches.workflow import dispute_match, void_match
from apps.network.services import refresh_network_snapshot
from apps.players.age import age_on
from apps.players.models import GenderDivision, Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.percentiles import refresh_percentiles
from apps.ratings.services import recompute_ratings

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Five regions and four age groups (age on January 1, lowest and highest),
# so each group chart has enough groups. The ages stay a year inside each
# group, and the youngest is 19, an adult on every day of the year.
REGIONS = 5
AGE_GROUPS = ((19, 28), (31, 38), (41, 48), (51, 58))
# The minors' ages today. The factory's own minor may be 13 today and 12
# a year ago, and full dates matches up to a year back, so the seeded
# minors are 15 or 16: at least 14 on every day a match may be dated, and
# still under 18 today.
MINOR_AGES = (15, 16)
DIVISIONS = (GenderDivision.MENS, GenderDivision.WOMENS)
# A close game is won by 2 (the Insights proposal).
CLOSE_LOSER_SCORE = int(GameTarget.ELEVEN) - 2
# Each Player's hidden level, drawn evenly from this range, sets each
# game's point share, so ratings spread out as they would among real
# players. Only the scores are made here; the engine does the rating math
# from them (hard rule 2). A level gap of LEVEL_ODDS_GAP gives the stronger
# side about 10 points to every 1 of the other's, and each game's share
# varies around that by SHARE_NOISE. It is the point scale of parameter set
# v2, so levels are in the units of the ratings and ratings spread as far as
# the levels do. A smaller one pushes ratings to the ends of the scale.
LEVELS = (2.0, 6.0)
LEVEL_ODDS_GAP = 2.28
SHARE_NOISE = 0.08
# The uncounted matches are played this many days ago, at most and least.
RECENT_DAYS = (20, 2)

type _LineupKey = tuple[frozenset[frozenset[int]], date]


class Level(StrEnum):
    """How much Insights data to make."""

    EMPTY = "empty"
    SPARSE = "sparse"
    FULL = "full"


@dataclass(frozen=True)
class _Preset:
    """One level's sizes.

    ``adults`` are the Players who keep their default settings, the dev
    logins first. Each round of a format puts every Player in one match
    of it, so the pool size must divide by the players a match of each
    format with rounds needs (``ValueError`` otherwise).
    """

    adults: int
    minors: int
    opted_out: int
    deleted: int
    doubles_rounds: int
    singles_rounds: int
    days: int
    uncounted: bool

    def __post_init__(self) -> None:
        rounds = (
            (MatchFormat.DOUBLES, self.doubles_rounds),
            (MatchFormat.SINGLES, self.singles_rounds),
        )
        for match_format, number in rounds:
            needed = 2 * PLAYERS_PER_TEAM[match_format]
            if number and self.players % needed:
                raise ValueError(
                    f"The pool must divide by {needed} for {match_format} rounds."
                )

    @property
    def players(self) -> int:
        return self.adults + self.minors + self.opted_out + self.deleted


PRESETS = {
    Level.EMPTY: _Preset(
        adults=6,
        minors=0,
        opted_out=0,
        deleted=0,
        doubles_rounds=0,
        singles_rounds=0,
        days=30,
        uncounted=False,
    ),
    Level.SPARSE: _Preset(
        adults=16,
        minors=4,
        opted_out=3,
        deleted=1,
        doubles_rounds=2,
        singles_rounds=2,
        days=90,
        uncounted=True,
    ),
    Level.FULL: _Preset(
        adults=180,
        minors=8,
        opted_out=7,
        deleted=1,
        doubles_rounds=14,
        singles_rounds=14,
        # Inside the activity calendar's default year (``activity_range``)
        # whether that year ends today or tomorrow.
        days=364,
        uncounted=True,
    ),
}


@dataclass(frozen=True)
class InsightsSummary:
    """What one run added, and the dev logins, in creation order."""

    players: int
    minors: int
    opted_out: int
    deleted: int
    clubs: int
    organizers: int
    events: int
    counted: int
    pending: int
    disputed: int
    voided: int
    held: int
    established_singles: int
    established_doubles: int
    logins: tuple[DevLogin, ...]


def _birth_for_age(rng: Random, age: int, on: date) -> tuple[int, int]:
    """A birth year and month that make a Player ``age`` on ``on``."""
    month = rng.randint(1, 12)
    for year in range(on.year - age - 1, on.year - age + 1):
        if age_on(year, month, on) == age:
            return year, month
    raise RuntimeError("No birth year gives that age.")


class _Builder:
    """One run's records, with the shared random generator and counters."""

    def __init__(self, preset: _Preset, password: str, logins: int) -> None:
        self.preset = preset
        self.password = password
        self.logins = logins
        self.rng: Random = Faker().random
        self.today = timezone.localdate()
        self.sequence: Iterator[int] = count(1)
        self.used: set[_LineupKey] = set()
        self.matches: list[int] = []
        self.login_matches: dict[int, int] = {}
        self.level: dict[int, float] = {}

    # Players

    def _player(self, **fields: object) -> Player:
        player: Player = PlayerFactory.create(account__password=self.password, **fields)
        verify_login_address(player.account)
        self.level[player.pk] = self.rng.uniform(*LEVELS)
        return player

    def players(self) -> tuple[list[Player], list[Player], list[Player], list[Player]]:
        """The adults (logins first), minors, opted-out adults, and the
        player to delete, made in that order."""
        faker = Faker()
        regions = [str(faker.unique.state())[:100] for _ in range(REGIONS)]
        january = date(self.today.year, 1, 1)
        adults = []
        for index in range(self.preset.adults):
            low, high = AGE_GROUPS[(index // REGIONS) % len(AGE_GROUPS)]
            year, month = _birth_for_age(self.rng, self.rng.randint(low, high), january)
            adults.append(
                self._player(
                    region=regions[index % REGIONS],
                    birth_year=year,
                    birth_month=month,
                    gender_division=DIVISIONS[
                        (index // (REGIONS * len(AGE_GROUPS))) % len(DIVISIONS)
                    ],
                )
            )
        minors = []
        for _ in range(self.preset.minors):
            year, month = _birth_for_age(
                self.rng, self.rng.choice(MINOR_AGES), self.today
            )
            minors.append(self._player(minor=True, birth_year=year, birth_month=month))
        opted_out = [self._player() for _ in range(self.preset.opted_out)]
        for player in opted_out:
            update_privacy(
                player=player,
                actor=player.account,
                changes={
                    "ranking_visibility": Visibility.PRIVATE,
                    "stats_visibility": Visibility.PRIVATE,
                },
            )
        deleted = [self._player() for _ in range(self.preset.deleted)]
        for player in adults[: self.logins]:
            self.login_matches[player.pk] = 0
        return adults, minors, opted_out, deleted

    # Matches

    def _key(
        self, team_a: Sequence[Player], team_b: Sequence[Player], on: date
    ) -> _LineupKey:
        return (
            frozenset(
                {frozenset(p.pk for p in team_a), frozenset(p.pk for p in team_b)}
            ),
            on,
        )

    def _date(
        self,
        team_a: Sequence[Player],
        team_b: Sequence[Player],
        first_day: date,
        last_day: date,
    ) -> date:
        """A day no earlier match of this lineup used: a repeat would be
        held or refused as a possible duplicate."""
        span = (last_day - first_day).days
        while True:
            played_on = first_day + timedelta(days=self.rng.randint(0, span))
            key = self._key(team_a, team_b, played_on)
            if key not in self.used:
                self.used.add(key)
                return played_on

    def _share(self, team_a: Sequence[Player], team_b: Sequence[Player]) -> float:
        """Team A's usual share of the points, from the teams' mean levels."""

        def mean(team: Sequence[Player]) -> float:
            return sum(self.level[player.pk] for player in team) / len(team)

        gap = mean(team_b) - mean(team_a)
        return 1 / (1 + 10 ** (gap / LEVEL_ODDS_GAP))

    def _games(self, best_of: int, share: float, close: bool) -> list[tuple[int, int]]:
        """Scores to 11, game by game until a team has won the match.

        Each game's share of points for team A varies around ``share``;
        the side over half wins the game, and the loser's points follow
        from the share. A game is won by 2 when ``close``.
        """
        needed = best_of // 2 + 1
        win = int(GameTarget.ELEVEN)
        games: list[tuple[int, int]] = []
        won = {Team.A: 0, Team.B: 0}
        while max(won.values()) < needed:
            game_share = min(max(self.rng.gauss(share, SHARE_NOISE), 0.01), 0.99)
            winner = Team.A if game_share >= 0.5 else Team.B
            winner_share = max(game_share, 1 - game_share)
            loser = (
                CLOSE_LOSER_SCORE
                if close
                else min(
                    round(win * (1 - winner_share) / winner_share), CLOSE_LOSER_SCORE
                )
            )
            won[winner] += 1
            games.append((win, loser) if winner == Team.A else (loser, win))
        return games

    def _close(self, team_a: Sequence[Player], team_b: Sequence[Player]) -> bool:
        """Every second match of each dev login Player is close, so each
        has close games to show."""
        close = False
        for player in (*team_a, *team_b):
            if player.pk in self.login_matches:
                close = close or self.login_matches[player.pk] % 2 == 0
                self.login_matches[player.pk] += 1
        return close

    def record(
        self,
        match_format: MatchFormat,
        team_a: Sequence[Player],
        team_b: Sequence[Player],
        played_on: date,
        *,
        submitter: "_User",
        source: Source | None = None,
        received_on: date | None = None,
        best_of: int | None = None,
    ) -> Match:
        best_of = best_of if best_of is not None else self.rng.choice(list(BestOf))
        recorded = record_match(
            format=match_format,
            team_a=team_a,
            team_b=team_b,
            games=self._games(
                best_of, self._share(team_a, team_b), self._close(team_a, team_b)
            ),
            played_on=played_on,
            best_of=best_of,
            game_target=GameTarget.ELEVEN,
            scoring_type=ScoringType.SIDE_OUT,
            submitted_by_user=submitter,
            event=None if source is None else source.event,
            club=None if source is None else source.club,
            sequence=next(self.sequence),
            received_on=received_on,
        )
        if not recorded.created:
            raise RuntimeError("A seeded match was not created.")
        self.matches.append(recorded.match.pk)
        return recorded.match

    def schedule(self, pool: list[Player], sources: list[Source]) -> None:
        """Each round puts every Player in one match of the format, at the
        sources in turn, on a day of the source's Event."""
        rounds = (
            (MatchFormat.DOUBLES, self.preset.doubles_rounds),
            (MatchFormat.SINGLES, self.preset.singles_rounds),
        )
        turn = count()
        for match_format, number in rounds:
            size = PLAYERS_PER_TEAM[match_format]
            for _ in range(number):
                order = self.rng.sample(pool, len(pool))
                for start in range(0, len(order) - 2 * size + 1, 2 * size):
                    team_a = order[start : start + size]
                    team_b = order[start + size : start + 2 * size]
                    source = sources[next(turn) % len(sources)]
                    played_on = self._date(
                        team_a, team_b, source.first_day, source.last_day
                    )
                    match = self.record(
                        match_format,
                        team_a,
                        team_b,
                        played_on,
                        submitter=source.submitter,
                        source=source,
                        received_on=played_on,
                    )
                    if (
                        match.status != MatchStatus.CONFIRMED
                        or not Match.objects.counted().filter(pk=match.pk).exists()
                    ):
                        raise RuntimeError("A scheduled match does not count.")

    def uncounted(
        self, first: Player, others: list[Player], sources: list[Source]
    ) -> None:
        """Two each of pending, disputed, voided, and held matches, the
        first of each with ``first``. All singles, recent, and recorded
        as of today, with lineups no other match used."""
        organizer_a, organizer_b = sources[0], sources[1]
        recent = (
            self.today - timedelta(days=RECENT_DAYS[0]),
            self.today - timedelta(days=RECENT_DAYS[1]),
        )
        picks: Iterator[Player] = iter(self.rng.sample(others, len(others)))

        def opponent() -> Player:
            return next(picks)

        def day(a: Player, b: Player) -> date:
            return self._date([a], [b], *recent)

        singles = MatchFormat.SINGLES
        # Pending: a player's own report, not confirmed yet.
        for player in (first, opponent()):
            rival = opponent()
            self.record(
                singles, [player], [rival], day(player, rival), submitter=player.account
            )
        # Disputed: a report its opponent disputes, and an Event match that
        # ``first`` disputes.
        player, rival = opponent(), opponent()
        report = self.record(
            singles, [player], [rival], day(player, rival), submitter=player.account
        )
        dispute_match(report, actor=rival.account)
        rival = opponent()
        confirmed = self.record(
            singles,
            [first],
            [rival],
            day(first, rival),
            submitter=organizer_a.submitter,
            source=organizer_a,
        )
        dispute_match(confirmed, actor=first.account)
        # Voided by a member of the Event's Organizer who did not play.
        for player in (first, opponent()):
            rival = opponent()
            match = self.record(
                singles,
                [player],
                [rival],
                day(player, rival),
                submitter=organizer_b.submitter,
                source=organizer_b,
            )
            void_match(match, actor=organizer_b.submitter)
        # Held: two Organizers send one lineup and day with other scores,
        # so the second is a possible duplicate of the first and both wait.
        for player in (first, opponent()):
            rival = opponent()
            played_on = day(player, rival)
            for source, best_of in (
                (organizer_a, BestOf.ONE),
                (organizer_b, BestOf.THREE),
            ):
                self.record(
                    singles,
                    [player],
                    [rival],
                    played_on,
                    submitter=source.submitter,
                    source=source,
                    best_of=best_of,
                )


def seed_insights(*, level: Level, password: str, logins: int) -> InsightsSummary:
    """Add one level of made-up Insights records and return what was added.

    The first ``logins`` adults are the dev login Players, whose matches
    are made to show every Insights card. The group standing (#738) shows by
    division only: no age band reaches 50 counted players, so by age it says
    ``not_enough_players``.

    Meant for an empty database: the minimums are counted over the whole
    network. Every Player's Account gets ``password`` and a verified login
    address. Each Match is recorded in its own ``record_match()`` call
    with no outer transaction, because its advisory locks last until the
    outermost transaction ends.
    """
    preset = PRESETS[level]
    builder = _Builder(preset, password, logins)
    reset_account_sequence()
    first_day = builder.today - timedelta(days=preset.days)
    last_day = builder.today - timedelta(days=1)
    sources = build_sources(
        event=lambda _: (EventKind.TOURNAMENT, first_day, last_day),
        first_day=lambda start: start,
    )
    adults, minors, opted_out, deleted = builder.players()
    pool = [*adults, *minors, *opted_out, *deleted]
    builder.schedule(pool, sources)
    if preset.uncounted:
        builder.uncounted(adults[0], [*adults[1:], *minors, *opted_out], sources)
    for player in deleted:
        delete_account(player.account, actor=player.account)
    recompute_ratings()
    refresh_percentiles()
    refresh_network_snapshot()
    # A week or a month gets one release (ADR 0153, CS21), and the local beat
    # or an earlier seed may have made it without these matches. Development
    # only.
    CommunityRelease.objects.all().delete()
    release_weekly_charts()
    release_prediction_charts()
    release_monthly_charts()

    ours = Match.objects.filter(pk__in=builder.matches)
    flags = open_duplicate_flags()
    established = RatingState.objects.filter(player__in=pool, established=True)
    return InsightsSummary(
        players=len(pool),
        minors=len(minors),
        opted_out=len(opted_out),
        deleted=len(deleted),
        clubs=CLUBS,
        organizers=ORGANIZERS,
        events=ORGANIZERS,
        counted=Match.objects.counted().filter(pk__in=builder.matches).count(),
        pending=ours.filter(status=MatchStatus.PENDING).count(),
        disputed=ours.filter(status=MatchStatus.DISPUTED).count(),
        voided=ours.filter(status=MatchStatus.VOIDED).count(),
        held=ours.filter(status=MatchStatus.CONFIRMED)
        .filter(
            pk__in=[
                *flags.values_list("match", flat=True),
                *flags.values_list("duplicate_of", flat=True),
            ]
        )
        .count(),
        established_singles=established.filter(
            rating_format=MatchFormat.SINGLES
        ).count(),
        established_doubles=established.filter(
            rating_format=MatchFormat.DOUBLES
        ).count(),
        logins=tuple(
            DevLogin(email=player.account.email, player_code=player.public_code)
            for player in adults
        ),
    )
