"""The rating change of a match follows the newest calculation (#702, ADR 0166).

The match page and both of the player's own lists show them the change the
engine stored for the match: a live update's until a replay runs, then the
replay's. What others see does not follow a replay
(``test_fix_others_keep_live_rating_change.py``). These tests run the real thing, with the workflow,
live updates, and full replays. Made-up data only.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event, EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, RatingFormat, Team
from apps.matches.workflow import (
    dispute_match,
    edit_match,
    resolve_dispute,
    void_match,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate, RatingHistory
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.shown import (
    shown_change,
    shown_history_change,
    with_rating_before,
)
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

DAY = date(2026, 3, 1)
Games = tuple[tuple[int, int], ...]
WIN: Games = ((11, 4), (11, 6))
LOSS: Games = ((3, 11), (5, 11))
REASON = "Made-up reason for a test."


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@dataclass(frozen=True)
class World:
    """Two singles players, and an Event whose Organizer has a member who
    settles its matches."""

    me: Player
    rival: Player
    event: Event
    member: User

    def play(self, day: int, games: Games = WIN) -> Match:
        match, _ = saved_match(
            match_format=MatchFormat.SINGLES,
            players={Team.A: [self.me], Team.B: [self.rival]},
            games=games,
            event=self.event,
            played_on=DAY + timedelta(days=day),
        )
        return match

    def _get(self, path: str) -> Any:
        client = Client()
        client.force_login(self.me.account)
        response = client.get(f"/api/v1/{path}")
        assert response.status_code == 200, response.content
        return response.json()

    def change(self, match: Match) -> Any:
        """My change for ``match``, which each of my reads must agree on."""
        code = match.public_code
        page = self._get(f"matches/{code}")["rating_change"]
        for path in ("me/matches", f"players/{self.me.public_code}/matches"):
            listed = {
                item["code"]: item["rating_change"] for item in self._get(path)["items"]
            }
            assert listed[code] == page
        return page


@pytest.fixture
def world() -> World:
    organizer = verified_organizer()
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    me, rival = PlayerFactory.create(), PlayerFactory.create()
    return World(
        me=me,
        rival=rival,
        event=EventFactory.create(kind=EventKind.TOURNAMENT, organizer=organizer),
        member=member,
    )


def rate(match: Match) -> LiveUpdateOutcome:
    return update_ratings_for_match(match.pk)


def replay() -> None:
    assert replay_ratings() == ReplayOutcome.REPLAYED


def stored(world: World, match: Match, *, provisional: bool) -> dict[str, Any]:
    """The answer for what the engine stored last for ``match``."""
    row = MatchUpdate.objects.get(match=match, rating_format=RatingFormat.SINGLES)
    values = row.players[world.me.public_code]
    return {
        # As it is sent: the change of the shown ratings (ADR 0170).
        "delta": shown_change(
            values["rating_before"],
            values["rating_after"],
            delta=None,
            params_version="v2",
        ),
        "provisional": provisional,
        "demonstration": True,
    }


def test_a_late_match_and_the_one_it_moves_show_the_replays_change(
    world: World,
) -> None:
    first = world.play(10)
    assert rate(first) == LiveUpdateOutcome.UPDATED
    live = world.change(first)
    assert live == stored(world, first, provisional=True)
    late = world.play(0)
    assert rate(late) == LiveUpdateOutcome.LATE
    assert world.change(late) is None

    replay()

    assert world.change(late) == stored(world, late, provisional=False)
    after = world.change(first)
    assert after == stored(world, first, provisional=False)
    assert after["delta"] != live["delta"]
    # The rating history still holds what OPEN showed at the time.
    kept = with_rating_before(RatingHistory.objects.all()).get(
        match=first, player=world.me
    )
    assert shown_history_change(kept) == live["delta"]


def test_a_correction_shows_its_change_after_the_replay(world: World) -> None:
    wrong = world.play(0)
    later = world.play(5)
    for match in (wrong, later):
        assert rate(match) == LiveUpdateOutcome.UPDATED
    before = world.change(later)

    corrected = edit_match(
        wrong,
        actor=world.member,
        format=MatchFormat.SINGLES,
        team_a=[world.me],
        team_b=[world.rival],
        games=LOSS,
        played_on=wrong.played_on,
    )
    corrected = Match.objects.get(pk=corrected.pk)
    assert corrected.status == MatchStatus.CONFIRMED
    assert world.change(wrong) is None
    assert world.change(corrected) is None
    replay()

    assert world.change(wrong) is None
    assert world.change(corrected) == stored(world, corrected, provisional=False)
    assert world.change(corrected)["delta"] < 0
    after = world.change(later)
    assert after == stored(world, later, provisional=False)
    assert after["delta"] != before["delta"]


def test_a_void_hides_the_change_at_once_and_moves_the_rest_after(
    world: World,
) -> None:
    gone = world.play(0)
    later = world.play(5)
    for match in (gone, later):
        assert rate(match) == LiveUpdateOutcome.UPDATED
    before = world.change(later)

    void_match(gone, actor=world.member)

    # Its row stays until the replay.
    assert MatchUpdate.objects.filter(match=gone).exists()
    assert world.change(gone) is None
    assert world.change(later) == before
    replay()

    assert world.change(gone) is None
    after = world.change(later)
    assert after == stored(world, later, provisional=False)
    assert after["delta"] != before["delta"]


def test_a_match_that_counts_again_shows_its_change_after_the_replay(
    world: World,
) -> None:
    match = world.play(0)
    assert rate(match) == LiveUpdateOutcome.UPDATED
    dispute_match(match, actor=world.me.account)
    assert world.change(match) is None
    replay()

    resolve_dispute(
        Match.objects.get(pk=match.pk),
        actor=world.member,
        outcome=MatchStatus.CONFIRMED,
        reason=REASON,
    )
    # A live update cannot rate it again, and the replay dropped its row.
    assert rate(match) == LiveUpdateOutcome.REPLAY_NEEDED
    assert world.change(match) is None
    replay()

    assert world.change(match) == stored(world, match, provisional=False)


def test_a_match_that_counts_again_before_a_replay_shows_its_change_at_once(
    world: World,
) -> None:
    match = world.play(0)
    assert rate(match) == LiveUpdateOutcome.UPDATED
    before = world.change(match)
    dispute_match(match, actor=world.me.account)
    assert world.change(match) is None

    resolve_dispute(
        Match.objects.get(pk=match.pk),
        actor=world.member,
        outcome=MatchStatus.CONFIRMED,
        reason=REASON,
    )

    assert before is not None
    assert world.change(match) == before
