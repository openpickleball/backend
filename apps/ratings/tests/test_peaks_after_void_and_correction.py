"""A voided or corrected match never keeps a peak inflated (issue #174).

Organizers may use a peak for division eligibility, so these tests run the
real thing: matches in the ledger, the match workflow's own void, dispute,
and correction, and ``replay_ratings()`` with the engine. The peaks after
the replay must equal, value for value, those of a ledger that never had
the match, or had the right scores from the start. Made-up data only.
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
LOSS: Games = ((4, 11), (3, 11))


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
        earliest_date=BEFORE_WINDOW, reason=ReplayReason.VOID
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
    every match is on the same side of it."""
    for peaks in world.every_peak():
        for found in peaks.values():
            if world.first_day == IN_WINDOW:
                assert found.window_peak == found.lifetime_high
            else:
                assert found.window_peak is None


def before(world: World) -> None:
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


def test_voiding_the_only_match_leaves_no_peak(world: World) -> None:
    wrong = world.play(0, CRUSHING, 1, 2, 3)
    first_replay()
    assert world.peaks()

    void_match(wrong, actor=world.member)

    assert world.every_peak() == [{}] * 8
    replay()
    assert world.every_peak() == [{}] * 8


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
    clean = peaks_of(world, lambda: before(world))
    before(world)
    first_replay()
    held = world.play(10, CRUSHING, 7, 2, 3)
    first_replay()
    assert lower_in_both(clean[0], world.peaks())

    MatchFlag.objects.create(
        match=held,
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=Match.objects.exclude(pk=held.pk).get(),
    )

    # The flag holds both matches here.
    assert world.every_peak() == [{}] * 8
    first_replay()
    assert world.every_peak() == [{}] * 8


def test_the_lifetime_high_is_never_below_the_rating_after_a_replay() -> None:
    varied_ledger()
    first_replay()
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
