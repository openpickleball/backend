"""A player's stored rating before and after a calendar year (#737).

``year_ratings`` picks stored ``RatingHistory`` rows by the date of the
latest match in them, and leaves a format out when the row it would show
holds a match that no longer counts. Rows are made by the live update and
the replay where the workflow matters, and by hand elsewhere. Made-up
data only.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest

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
from apps.matches.tests.factories import raw_update
from apps.matches.workflow import edit_match, void_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import (
    RatingChangeKind,
    RatingHistory,
    RatingReplayRequest,
    ReplayReason,
)
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_replay
from apps.ratings.year_ratings import YearRating, month_ratings, year_ratings

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

Capture = Callable[..., AbstractContextManager[list[Callable[[], None]]]]
YEAR = 2026
LAST_YEAR = date(2025, 11, 2)
SPRING = date(2026, 3, 1)
SUMMER = date(2026, 6, 1)
AS_OF = date(2026, 12, 31)
SINGLES = RatingFormat.SINGLES
DOUBLES = RatingFormat.DOUBLES


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


def single(me: Player, on: date, **values: Any) -> Match:
    """A confirmed singles match of ``me`` against a made-up player."""
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [me], Team.B: [PlayerFactory.create()]},
        played_on=on,
        **values,
    )
    return match


def row(me: Player, last_played: date | None, played: int, **values: Any) -> Any:
    """A stored singles history row of ``me``, recorded now."""
    values.setdefault("rating_format", SINGLES)
    return make_history(me, last_played=last_played, matches_played=played, **values)


def live(me: Player, match: Match, played: int, **values: Any) -> RatingHistory:
    found: RatingHistory = row(
        me,
        match.played_on,
        played,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        delta=0.1,
        **values,
    )
    return found


def removed(me: Player, last_played: date, played: int) -> RatingHistory:
    found: RatingHistory = row(
        me, last_played, played, kind=RatingChangeKind.REMOVED, replay=make_replay()
    )
    return found


def of(me: Player, year: int = YEAR) -> list[YearRating]:
    return year_ratings(me.account, year)


# Which rows


def test_no_history_gives_no_rating(me: Player) -> None:
    single(me, SPRING)

    assert of(me) == []


def test_before_and_after_are_the_newest_rows_around_the_year(me: Player) -> None:
    single(me, date(2025, 10, 1))
    row(me, date(2025, 10, 1), 1)
    single(me, LAST_YEAR)
    before = row(me, LAST_YEAR, 2)
    single(me, SPRING)
    row(me, SPRING, 3)
    single(me, SUMMER)
    after = row(me, SUMMER, 4)
    single(me, date(2027, 1, 5))
    row(me, date(2027, 1, 5), 5)

    assert of(me) == [
        YearRating(SINGLES, before=before, after=after, first_rated=False)
    ]


def test_the_year_is_the_calendar_year_of_the_latest_match(me: Player) -> None:
    single(me, date(2025, 12, 31))
    eve = row(me, date(2025, 12, 31), 1)
    single(me, date(2026, 1, 1))
    first_day = row(me, date(2026, 1, 1), 2)
    single(me, date(2026, 12, 31))
    last_day = row(me, date(2026, 12, 31), 3)
    single(me, date(2027, 1, 1))
    next_year = row(me, date(2027, 1, 1), 4)

    assert of(me, 2025) == [YearRating(SINGLES, None, eve, first_rated=True)]
    assert of(me, 2026) == [YearRating(SINGLES, eve, last_day, first_rated=False)]
    assert of(me, 2027) == [YearRating(SINGLES, last_day, next_year, first_rated=False)]
    assert first_day.pk != last_day.pk


def test_rows_recorded_at_one_instant_are_ordered_by_id(me: Player) -> None:
    single(me, LAST_YEAR)
    older = row(me, LAST_YEAR, 1)
    before = row(me, LAST_YEAR, 1, created_at=older.created_at)
    single(me, SPRING)
    first = row(me, SPRING, 2)
    after = row(me, SPRING, 2, created_at=first.created_at)

    [found] = of(me)
    assert (found.before, found.after) == (before, after)


def test_a_year_with_no_row_in_it_has_no_rating(me: Player) -> None:
    single(me, LAST_YEAR)
    row(me, LAST_YEAR, 1)

    assert of(me) == []


def test_a_row_with_no_last_played_is_ignored(me: Player) -> None:
    single(me, SPRING)
    after = row(me, SPRING, 1)
    row(me, None, 0)

    assert of(me) == [YearRating(SINGLES, None, after, first_rated=True)]


def test_both_official_formats_are_listed_and_no_category(me: Player) -> None:
    partner, first, second = (PlayerFactory.create() for _ in range(3))
    saved_match(
        players={Team.A: [me, partner], Team.B: [first, second]}, played_on=SPRING
    )
    doubles = row(me, SPRING, 1, rating_format=DOUBLES)
    row(me, SPRING, 1, rating_format=RatingFormat.MIXED_DOUBLES)
    single(me, SPRING)
    singles = row(me, SPRING, 1)

    assert of(me) == [
        YearRating(SINGLES, None, singles, first_rated=True),
        YearRating(DOUBLES, None, doubles, first_rated=True),
    ]


def test_another_players_rows_are_never_read(me: Player) -> None:
    match = single(me, SPRING)
    opponent = match.participants.get(team=Team.B).player
    row(opponent, SPRING, 1)

    assert of(me) == []


def test_an_account_with_no_player_has_no_rating() -> None:
    assert year_ratings(UserFactory.create(), YEAR) == []


# First rated in the year


def test_first_rated_starts_at_the_oldest_row_of_the_year(me: Player) -> None:
    single(me, SPRING)
    first = row(me, SPRING, 1)
    single(me, SPRING)
    row(me, SPRING, 2)
    single(me, SUMMER)
    after = row(me, SUMMER, 3)

    assert of(me) == [YearRating(SINGLES, first, after, first_rated=True)]


def test_a_rating_removed_before_the_year_starts_again(me: Player) -> None:
    gone = single(me, LAST_YEAR)
    row(me, LAST_YEAR, 1)
    raw_update(gone, status=MatchStatus.VOIDED)
    removed(me, LAST_YEAR, 1)
    single(me, SPRING)
    first = row(me, SPRING, 1)
    single(me, SUMMER)
    after = row(me, SUMMER, 2)

    assert of(me) == [YearRating(SINGLES, first, after, first_rated=True)]


def test_a_removed_row_is_never_the_first_rating(me: Player) -> None:
    gone = single(me, SPRING)
    raw_update(gone, status=MatchStatus.VOIDED)
    single(me, SPRING)
    # As stored it passes the count, so only its kind leaves it out.
    removed(me, SPRING, 1)
    first = row(me, SPRING, 1)
    single(me, SUMMER)
    after = row(me, SUMMER, 2)

    assert of(me) == [YearRating(SINGLES, first, after, first_rated=True)]


def test_a_first_row_whose_match_was_voided_is_skipped(me: Player) -> None:
    gone = single(me, SPRING)
    live(me, gone, 1)
    single(me, SPRING)
    first = row(me, SPRING, 1)
    single(me, SUMMER)
    after = row(me, SUMMER, 2)
    raw_update(gone, status=MatchStatus.VOIDED)

    assert of(me) == [YearRating(SINGLES, first, after, first_rated=True)]


# Only ratings of matches that count


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_an_after_with_a_match_that_stopped_counting_leaves_the_format_out(
    me: Player, status: MatchStatus
) -> None:
    single(me, SPRING)
    row(me, SPRING, 1)
    gone = single(me, SUMMER)
    row(me, SUMMER, 2)
    raw_update(gone, status=status)

    # Never the older row, which still matches the ledger.
    assert of(me) == []


def test_an_after_with_a_held_match_leaves_the_format_out(me: Player) -> None:
    earlier, later = single(me, SPRING), single(me, SPRING)
    row(me, SPRING, 2)
    MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )

    assert of(me) == []


def test_a_before_with_a_match_that_stopped_counting_leaves_the_format_out(
    me: Player,
) -> None:
    # Another match still counts from before the year, so there was a
    # rating then, and none stored is right.
    single(me, LAST_YEAR)
    gone = single(me, LAST_YEAR)
    row(me, LAST_YEAR, 2)
    single(me, SPRING)
    # The replay's row: right for the ledger as it is now.
    row(me, SPRING, 2)
    raw_update(gone, status=MatchStatus.VOIDED)

    assert of(me) == []


def test_a_removed_after_leaves_the_format_out(me: Player) -> None:
    single(me, SPRING)
    row(me, SPRING, 1)
    removed(me, SPRING, 1)

    assert of(me) == []


def test_a_live_update_of_a_match_that_stopped_counting_never_passes(
    me: Player,
) -> None:
    # The other match keeps the count equal: only the row's own match tells.
    single(me, SPRING)
    gone = single(me, SPRING)
    live(me, gone, 1)
    raw_update(gone, status=MatchStatus.VOIDED)

    assert of(me) == []


def test_a_match_recorded_after_the_row_does_not_hide_a_voided_one(
    me: Player,
) -> None:
    gone = single(me, SPRING)
    row(me, SPRING, 1)
    raw_update(gone, status=MatchStatus.VOIDED)
    single(me, SPRING)

    assert of(me) == []


def test_a_match_played_after_the_row_does_not_hide_a_voided_one(me: Player) -> None:
    single(me, SUMMER)
    gone = single(me, SPRING)
    row(me, SPRING, 1)
    raw_update(gone, status=MatchStatus.VOIDED)

    assert of(me) == []


def test_a_doubles_match_does_not_hide_a_voided_singles_match(me: Player) -> None:
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [me, others[0]], Team.B: others[1:]}, played_on=SPRING)
    gone = single(me, SPRING)
    row(me, SPRING, 1)
    raw_update(gone, status=MatchStatus.VOIDED)

    assert of(me) == []


def test_a_rating_with_fewer_matches_than_count_now_is_shown(me: Player) -> None:
    single(me, SPRING)
    late = single(me, SPRING, status=MatchStatus.PENDING)
    after = row(me, SPRING, 1)
    raw_update(late, status=MatchStatus.CONFIRMED)

    assert of(me) == [YearRating(SINGLES, None, after, first_rated=True)]


# The real live update and replay


def tournament() -> tuple[Event, User]:
    """A verified Organizer's tournament, and a member of the Organizer."""
    event: Event = EventFactory.create(
        kind=EventKind.TOURNAMENT, organizer=verified_organizer()
    )
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    return event, member


def replay() -> None:
    if not RatingReplayRequest.objects.exists():
        RatingReplayRequest.objects.create(
            earliest_date=LAST_YEAR, reason=ReplayReason.VOID
        )
    assert replay_ratings(as_of=AS_OF) == ReplayOutcome.REPLAYED


def newest(me: Player) -> RatingHistory:
    found = RatingHistory.objects.filter(player=me, rating_format=SINGLES).last()
    assert found is not None
    return found


def rate(match: Match) -> None:
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED


def test_live_updates_give_the_rating_before_and_after(me: Player) -> None:
    event, _ = tournament()
    rate(single(me, LAST_YEAR, event=event))
    before = newest(me)
    rate(single(me, SPRING, event=event))
    rate(single(me, SUMMER, event=event))
    after = newest(me)

    assert of(me) == [YearRating(SINGLES, before, after, first_rated=False)]


def test_a_void_leaves_the_format_out_until_the_replay(me: Player) -> None:
    event, member = tournament()
    rate(single(me, LAST_YEAR, event=event))
    before = newest(me)
    rate(single(me, SPRING, event=event))
    gone = single(me, SUMMER, event=event)
    rate(gone)
    old = newest(me)

    void_match(gone, actor=member)
    assert of(me) == []

    replay()
    after = newest(me)
    assert (after.pk > old.pk, after.last_played) == (True, SPRING)
    assert of(me) == [YearRating(SINGLES, before, after, first_rated=False)]


def test_voiding_the_years_only_match_leaves_the_format_out(me: Player) -> None:
    event, member = tournament()
    rate(single(me, LAST_YEAR, event=event))
    gone = single(me, SPRING, event=event)
    rate(gone)

    void_match(gone, actor=member)
    replay()

    # The replay's row is about last year's match: no row left in the year.
    assert newest(me).last_played == LAST_YEAR
    assert of(me) == []


def test_a_correction_gives_the_replayed_rating(
    me: Player, django_capture_on_commit_callbacks: Capture
) -> None:
    event, member = tournament()
    rate(single(me, SPRING, event=event))
    first = newest(me)
    wrong = single(me, SUMMER, event=event)
    rate(wrong)
    rival = wrong.participants.get(team=Team.B).player

    edit_match(
        Match.objects.get(pk=wrong.pk),
        actor=member,
        reason="",
        format=MatchFormat.SINGLES,
        team_a=[me],
        team_b=[rival],
        games=((4, 11), (6, 11)),
        played_on=SUMMER,
    )
    assert of(me) == []

    replay()
    after = newest(me)
    assert after.kind == RatingChangeKind.REPLAY
    assert of(me) == [YearRating(SINGLES, first, after, first_rated=True)]


# Queries


def test_the_queries_do_not_grow_with_matches_or_rows(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    single(me, LAST_YEAR)
    row(me, LAST_YEAR, 1)
    single(me, SPRING)
    row(me, SPRING, 2)
    with django_assert_num_queries(4):
        assert len(of(me)) == 1

    for played in range(3, 9):
        single(me, SUMMER)
        row(me, SUMMER, played)
        row(me, SUMMER, played)
    with django_assert_num_queries(4):
        assert len(of(me)) == 1


# Across a change of parameter set (ADR 0178)


@pytest.mark.parametrize(
    "ratings_around", [of, lambda me: month_ratings(me.account, YEAR, 3)]
)
def test_a_rating_of_another_parameter_set_is_not_put_beside_the_new_one(
    me: Player, ratings_around: Callable[[Player], list[YearRating]]
) -> None:
    """The player was rated before the period, so they are not first rated."""
    single(me, LAST_YEAR)
    row(me, LAST_YEAR, 1, params_version="v1")
    single(me, SPRING)
    after = row(me, SPRING, 2, params_version="v2")

    assert ratings_around(me) == [
        YearRating(SINGLES, before=None, after=after, first_rated=False)
    ]


def test_a_first_rating_of_another_parameter_set_is_left_out(me: Player) -> None:
    single(me, SPRING)
    row(me, SPRING, 1, params_version="v1")
    single(me, SUMMER)
    after = row(me, SUMMER, 2, params_version="v2")

    assert of(me) == [YearRating(SINGLES, before=None, after=after, first_rated=True)]


def test_an_older_rating_of_the_new_set_is_not_used_instead(me: Player) -> None:
    """The rating before the year is the one stored last, whatever its set."""
    single(me, date(2025, 10, 1))
    row(me, date(2025, 10, 1), 1, params_version="v2")
    single(me, LAST_YEAR)
    row(me, LAST_YEAR, 2, params_version="v1")
    single(me, SPRING)
    after = row(me, SPRING, 3, params_version="v2")

    assert of(me) == [YearRating(SINGLES, before=None, after=after, first_rated=False)]
