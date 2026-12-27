"""A voided or corrected match never keeps a peak inflated (issue #174).

Organizers may use a peak for division eligibility, so these tests run the
real thing: matches in the ledger, the match workflow's own void, dispute,
and correction, and ``replay_ratings()`` with the engine. The peaks after
the replay must equal, value for value, those of a ledger that never had
the match, or had the right scores from the start.

A peak needs a reliability of ``RELIABLE_FROM`` (#866), so the players first
play enough matches to have one: comparing empty peaks proves nothing.
Made-up data only.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

import pytest
from django.db import transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event, EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    RatingFormat,
    Team,
)
from apps.matches.workflow import dispute_match, edit_match, void_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import (
    MatchUpdate,
    RatingReplayRequest,
    RatingState,
    ReplayReason,
)
from apps.ratings.peaks import FormatPeaks, player_peaks
from apps.ratings.reliability import RELIABLE_FROM
from apps.ratings.services import ReplayOutcome, replay_ratings
from apps.ratings.tests.builders import saved_match, varied_ledger

pytestmark = pytest.mark.django_db

TODAY = date(2026, 6, 30)
IN_WINDOW = date(2026, 3, 1)
BEFORE_WINDOW = date(2025, 3, 1)
Games = tuple[tuple[int, int], ...]
Peaks = dict[RatingFormat, FormatPeaks]
CRUSHING: Games = ((11, 0), (11, 0))
CLOSE_WIN: Games = ((11, 9), (9, 11), (11, 9))
CLOSE_LOSS: Games = ((9, 11), (11, 9), (9, 11))
LOSS: Games = ((4, 11), (3, 11))
# One match a day for each player. After 7 nobody has a reliability of 60,
# and one more match takes its four players there.
ROUNDS_BELOW_THE_MINIMUM = 7
ROUNDS_TO_BE_RELIABLE = 12
# Who meets whom among four teams, by round.
PAIRINGS = (((0, 1), (2, 3)), ((0, 2), (1, 3)), ((0, 3), (1, 2)))


@dataclass(frozen=True)
class World:
    """Eight players, and an Event whose Organizer has a member who may
    void and correct its matches."""

    players: list[Player]
    event: Event
    member: User
    first_day: date

    @property
    def me(self) -> Player:
        return self.players[0]

    def play(self, day: int, games: Games, *others: int) -> Match:
        """A mixed doubles match of ``me`` with a partner and against two
        opponents, ``day`` days after the first."""
        partner, one, two = (self.players[index] for index in others)
        match, _ = saved_match(
            players={Team.A: [self.me, partner], Team.B: [one, two]},
            games=games,
            event=self.event,
            played_on=self.first_day + timedelta(days=day),
        )
        assert match.rating_format == RatingFormat.MIXED_DOUBLES
        return match

    def warm_up(self, rounds: int = ROUNDS_TO_BE_RELIABLE) -> list[Match]:
        """``rounds`` days of mixed doubles before the first day, everyone
        in one match a day. Returns the matches of ``me``, in order."""
        men, women = self.players[::2], self.players[1::2]
        mine = []
        for number in range(rounds):
            teams = [[men[i], women[(i + number) % 4]] for i in range(4)]
            for one, two in PAIRINGS[number % 3]:
                match, _ = saved_match(
                    players={Team.A: teams[one], Team.B: teams[two]},
                    games=CLOSE_WIN if number % 2 else CLOSE_LOSS,
                    event=self.event,
                    played_on=self.first_day - timedelta(days=rounds - number),
                )
                if one == 0:
                    mine.append(match)
        return mine

    def peaks(self, player: Player | None = None) -> Peaks:
        chosen = player or self.me
        found = player_peaks(
            chosen, chosen.account, formats=tuple(RatingFormat), today=TODAY
        )
        return dict(found.formats)

    def every_peak(self) -> list[Peaks]:
        return [self.peaks(player) for player in self.players]


@pytest.fixture(params=[IN_WINDOW, BEFORE_WINDOW], ids=["in_window", "before_window"])
def world(request: pytest.FixtureRequest) -> World:
    organizer = verified_organizer()
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    return World(
        players=[
            PlayerFactory.create(gender_division="womens" if index % 2 else "mens")
            for index in range(8)
        ],
        event=EventFactory.create(kind=EventKind.TOURNAMENT, organizer=organizer),
        member=member,
        first_day=request.param,
    )


def replay() -> None:
    assert replay_ratings(as_of=TODAY) == ReplayOutcome.REPLAYED


def first_replay() -> None:
    RatingReplayRequest.objects.create(
        earliest_date=BEFORE_WINDOW - timedelta(days=30), reason=ReplayReason.VOID
    )
    replay()


def peaks_of(world: World, record: Callable[[], object]) -> list[Peaks]:
    """Every player's peaks after a replay of another ledger: the matches
    ``record`` adds, which are then taken back."""
    with transaction.atomic():
        record()
        first_replay()
        found = world.every_peak()
        transaction.set_rollback(True)
    assert not Match.objects.exists()
    return found


def highs(peaks: Peaks) -> dict[RatingFormat, float]:
    return {key: found.lifetime_high.rating for key, found in peaks.items()}


def check_window(world: World) -> None:
    """The window peak is the lifetime high, or null before the window:
    every match is on the same side of it. Every player has peaks."""
    for peaks in world.every_peak():
        assert set(peaks) == {RatingFormat.DOUBLES, RatingFormat.MIXED_DOUBLES}
        for found in peaks.values():
            if world.first_day == IN_WINDOW:
                assert found.window_peak == found.lifetime_high
            else:
                assert found.window_peak is None


def before(world: World) -> None:
    world.warm_up()
    world.play(0, CLOSE_WIN, 1, 2, 3)


def after_with_losses(world: World) -> None:
    world.play(20, LOSS, 3, 4, 5)
    world.play(30, LOSS, 5, 6, 7)


def after_with_wins(world: World) -> None:
    world.play(20, CLOSE_WIN, 3, 4, 5)
    world.play(30, CLOSE_WIN, 5, 6, 7)


def lower_in_both(lower: Peaks, higher: Peaks) -> bool:
    assert (
        set(lower)
        == set(higher)
        == {
            RatingFormat.DOUBLES,
            RatingFormat.MIXED_DOUBLES,
        }
    )
    return all(highs(lower)[key] < highs(higher)[key] for key in lower)


# Voids


def test_voiding_the_match_that_set_the_peak(world: World) -> None:
    def clean_ledger() -> None:
        before(world)
        after_with_losses(world)

    clean = peaks_of(world, clean_ledger)
    before(world)
    wrong = world.play(10, CRUSHING, 7, 2, 3)
    after_with_losses(world)
    first_replay()
    inflated = world.peaks()
    assert {found.lifetime_high.reached_on for found in inflated.values()} == {
        wrong.played_on
    }
    assert lower_in_both(clean[0], inflated)

    void_match(wrong, actor=world.member)

    # At once, before any replay: its own rows stop counting.
    at_once = world.peaks()
    assert MatchUpdate.objects.filter(match=wrong).count() == 2
    assert lower_in_both(at_once, inflated)
    assert wrong.played_on not in {
        found.lifetime_high.reached_on for found in at_once.values()
    }
    check_window(world)

    replay()

    assert not MatchUpdate.objects.filter(match=wrong).exists()
    assert world.every_peak() == clean
    check_window(world)


def test_voiding_a_match_behind_a_later_peak(world: World) -> None:
    def clean_ledger() -> None:
        before(world)
        after_with_wins(world)

    clean = peaks_of(world, clean_ledger)
    before(world)
    wrong = world.play(10, CRUSHING, 7, 2, 3)
    after_with_wins(world)
    first_replay()
    inflated = world.peaks()
    # A later match holds the peak, raised by the wrong one.
    last_day = world.first_day + timedelta(days=30)
    assert {found.lifetime_high.reached_on for found in inflated.values()} == {last_day}
    assert lower_in_both(clean[0], inflated)

    void_match(wrong, actor=world.member)
    replay()

    assert world.every_peak() == clean
    check_window(world)


def test_voiding_the_only_reliable_match_leaves_no_peak(world: World) -> None:
    world.warm_up(ROUNDS_BELOW_THE_MINIMUM)
    first_replay()
    assert MatchUpdate.objects.exists()
    assert world.every_peak() == [{}] * 8
    wrong = world.play(0, CRUSHING, 1, 2, 3)
    first_replay()
    assert {found.lifetime_high.reached_on for found in world.peaks().values()} == {
        wrong.played_on
    }

    void_match(wrong, actor=world.member)

    assert world.every_peak() == [{}] * 8
    replay()
    assert world.every_peak() == [{}] * 8


# The minimum reliability (#866)


def test_disputing_an_early_match_can_take_a_later_peak_away(world: World) -> None:
    # The later match was the one that made the rating reliable, and only
    # with every match before it.
    early = world.warm_up(ROUNDS_BELOW_THE_MINIMUM)[0]
    last = world.play(0, CRUSHING, 1, 2, 3)
    first_replay()
    peaks = world.peaks()
    assert {found.lifetime_high.reached_on for found in peaks.values()} == {
        last.played_on
    }

    dispute_match(early, actor=world.me.account)

    # The later match still counts, with the reliability the last replay gave.
    assert world.peaks() == peaks
    replay()
    assert MatchUpdate.objects.filter(match=last).count() == 2
    assert world.peaks() == {}


def test_a_player_with_only_self_reported_matches_has_no_peak() -> None:
    me: Player = PlayerFactory.create()
    for day in range(25):
        match, _ = saved_match(
            match_format=MatchFormat.SINGLES,
            players={Team.A: [me], Team.B: [PlayerFactory.create()]},
            confirm=[(Team.A, 0), (Team.B, 0)],
            played_on=IN_WINDOW + timedelta(days=day),
        )
        assert match.match_type == MatchType.SELF_REPORTED
    first_replay()

    state = RatingState.objects.get(player=me)
    reached = [
        row.players[me.public_code]["reliability_after"]
        for row in MatchUpdate.objects.all()
    ]
    # The engine's cap for a player with no verified match.
    assert len(reached) == 25
    assert max(reached) == 59.9
    assert state.rating_format == RatingFormat.SINGLES
    found = player_peaks(me, me.account, formats=tuple(RatingFormat), today=TODAY)
    assert found.formats == {}
    assert found.replay is None


# Corrections


@pytest.mark.parametrize("after", [after_with_losses, after_with_wins])
def test_a_correction_gives_the_corrected_matchs_values(
    world: World, after: Callable[[World], None]
) -> None:
    def right_ledger() -> None:
        before(world)
        world.play(10, LOSS, 7, 2, 3)
        after(world)

    right = peaks_of(world, right_ledger)
    before(world)
    wrong = world.play(10, CRUSHING, 7, 2, 3)
    after(world)
    first_replay()
    inflated = world.peaks()
    assert lower_in_both(right[0], inflated)

    dispute_match(wrong, actor=world.players[2].account)

    # A disputed match does not count.
    assert wrong.played_on not in {
        found.lifetime_high.reached_on for found in world.peaks().values()
    }

    corrected = edit_match(
        Match.objects.get(pk=wrong.pk),
        actor=world.member,
        reason="Made-up reason for a test.",
        format=MatchFormat.DOUBLES,
        team_a=[world.me, world.players[7]],
        team_b=[world.players[2], world.players[3]],
        games=LOSS,
        played_on=wrong.played_on,
    )
    assert corrected.status == MatchStatus.CONFIRMED
    assert wrong.played_on not in {
        found.lifetime_high.reached_on for found in world.peaks().values()
    }
    replay()

    assert MatchUpdate.objects.filter(match=corrected).count() == 2
    assert world.every_peak() == right
    check_window(world)


# Held, and the current rating


def test_a_held_match_sets_no_peak_before_or_after_the_replay(world: World) -> None:
    clean = peaks_of(world, world.warm_up)
    world.warm_up()
    first = world.play(0, CRUSHING, 1, 2, 3)
    held = world.play(10, CRUSHING, 7, 2, 3)
    first_replay()
    assert lower_in_both(clean[0], world.peaks())

    MatchFlag.objects.create(
        match=held, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=first
    )

    # The flag holds both matches here.
    assert world.every_peak() == clean
    first_replay()
    assert world.every_peak() == clean
    check_window(world)


def _mens_ledger(world: World) -> None:
    """Four men play each other in singles and in men's doubles until those
    ratings are reliable too."""
    men = world.players[::2]
    for day in range(18):
        for one, two in PAIRINGS[day % 3]:
            saved_match(
                match_format=MatchFormat.SINGLES,
                players={Team.A: [men[one]], Team.B: [men[two]]},
                games=CLOSE_WIN if day % 2 else LOSS,
                event=world.event,
                played_on=world.first_day + timedelta(days=day),
            )
        first, second = PAIRINGS[day % 3]
        match, _ = saved_match(
            players={
                Team.A: [men[index] for index in first],
                Team.B: [men[index] for index in second],
            },
            games=LOSS if day % 2 else CLOSE_WIN,
            event=world.event,
            played_on=world.first_day + timedelta(days=day),
        )
        assert match.rating_format == RatingFormat.DOUBLES_MEN


def test_the_lifetime_high_is_never_below_the_rating_after_a_replay(
    world: World,
) -> None:
    after_with_wins(world)
    world.warm_up()
    _mens_ledger(world)
    first_replay()
    last_rows: dict[tuple[str, str], float] = {}
    for row in MatchUpdate.objects.order_by("match__played_on", "match_id"):
        for code, values in row.players.items():
            last_rows[code, row.rating_format] = values["reliability_after"]
    # Every rating was reliable after its last match.
    assert min(last_rows.values()) >= RELIABLE_FROM
    states = RatingState.objects.select_related("player__account")
    assert {state.rating_format for state in states} >= {
        RatingFormat.SINGLES,
        RatingFormat.DOUBLES,
        RatingFormat.MIXED_DOUBLES,
        RatingFormat.DOUBLES_MEN,
    }

    for state in states:
        player = state.player
        peaks = player_peaks(
            player, player.account, formats=(RatingFormat(state.rating_format),)
        ).formats[RatingFormat(state.rating_format)]
        assert peaks.lifetime_high.rating >= state.rating


def test_a_few_first_matches_set_no_peak() -> None:
    varied_ledger()
    first_replay()

    states = RatingState.objects.select_related("player__account")
    assert states
    for state in states:
        found = player_peaks(
            state.player, state.player.account, formats=tuple(RatingFormat)
        )
        assert found.formats == {}
