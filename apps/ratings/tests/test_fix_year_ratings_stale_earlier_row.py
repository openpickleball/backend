"""A voided match of an earlier year must not hide a later year's rating (#737).

History rows are placed by the date of their latest match, so once a
player has a match in a later year, no replay writes a row for the
earlier one again. When the player has no counted match left from before
the year, the old row is no rating to start from: the player was first
rated in the year. Made-up data only.
"""

from datetime import date

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event, EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.matches.workflow import void_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import saved_match
from apps.ratings.year_ratings import YearRating, year_ratings

pytestmark = pytest.mark.django_db

SINGLES = RatingFormat.SINGLES
LAST_YEAR = date(2025, 12, 20)
WINTER = date(2026, 1, 10)
SPRING = date(2026, 3, 1)
AS_OF = date(2026, 12, 31)


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def event() -> Event:
    return EventFactory.create(
        kind=EventKind.TOURNAMENT, organizer=verified_organizer()
    )


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def rated(me: Player, event: Event, on: date) -> Match:
    """A singles match of ``me`` that a live update has rated."""
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [me], Team.B: [PlayerFactory.create()]},
        played_on=on,
        event=event,
    )
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED
    return match


def newest(me: Player) -> RatingHistory:
    found = RatingHistory.objects.filter(player=me, rating_format=SINGLES).last()
    assert found is not None
    return found


def test_the_years_first_valid_rating_replaces_a_stale_earlier_one(
    me: Player, event: Event, member: User
) -> None:
    gone = rated(me, event, LAST_YEAR)
    rated(me, event, WINTER)
    void_match(gone, actor=member)
    assert replay_ratings(as_of=AS_OF) == ReplayOutcome.REPLAYED
    replayed = newest(me)
    assert (replayed.last_played, replayed.matches_played) == (WINTER, 1)
    rated(me, event, SPRING)

    assert year_ratings(me.account, 2026) == [
        YearRating(SINGLES, replayed, newest(me), first_rated=True)
    ]


def test_a_stale_earlier_rating_leaves_the_years_only_valid_one(
    me: Player, event: Event, member: User
) -> None:
    gone = rated(me, event, LAST_YEAR)
    rated(me, event, WINTER)
    void_match(gone, actor=member)
    assert replay_ratings(as_of=AS_OF) == ReplayOutcome.REPLAYED

    assert year_ratings(me.account, 2026) == [
        YearRating(SINGLES, None, newest(me), first_rated=True)
    ]


def test_a_rating_removed_in_the_year_starts_again_in_it(
    me: Player, event: Event, member: User
) -> None:
    both = [rated(me, event, LAST_YEAR), rated(me, event, WINTER)]
    for match in both:
        void_match(match, actor=member)
    assert replay_ratings(as_of=AS_OF) == ReplayOutcome.REPLAYED
    gone = newest(me)
    assert (gone.kind, gone.last_played) == (RatingChangeKind.REMOVED, WINTER)
    rated(me, event, SPRING)

    assert year_ratings(me.account, 2026) == [
        YearRating(SINGLES, None, newest(me), first_rated=True)
    ]
