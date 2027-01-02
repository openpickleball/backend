"""What an Account deletion shows in the numbers of players (#815, ADR 0165,
OD8). Made-up data only."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.operations import registry
from apps.operations.models import DailySample
from apps.operations.services import take_samples
from apps.operations.tests.registering import restored_registry
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.services import recompute_ratings
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

RATED = ("provisional_ratings", "settled_ratings")
SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


def _ratings_by_day() -> list[dict[tuple[str, str], float]]:
    rows = DailySample.objects.filter(metric__in=RATED).order_by("day")
    days = sorted(set(rows.values_list("day", flat=True)))
    return [
        {(row.metric, row.label): row.last for row in rows if row.day == day}
        for day in days
    ]


@pytest.mark.parametrize("replayed", [False, True])
def test_od8_a_deletion_moves_no_daily_number_of_ratings(replayed: bool) -> None:
    """A Player with a match stays, and the ratings with it. One without a match
    goes, but has no rating."""
    tournament = EventFactory.create(kind=EventKind.TOURNAMENT)
    _, singles = saved_match(
        match_format=MatchFormat.SINGLES, divisions=SINGLES, event=tournament
    )
    _, doubles = saved_match(event=tournament)
    recompute_ratings()
    rated = [singles[Team.A][0], doubles[Team.B][0]]
    unrated = PlayerFactory.create()
    now = timezone.now()
    ours = [
        one
        for one in registry.collectors()
        if {metric.name for metric in one.metrics} & set(RATED)
    ]

    with restored_registry(empty=True):
        registry._collectors.extend(ours)
        take_samples(now)
        for player in rated:
            assert delete_account(player.account, actor=player.account).player_kept
        gone = delete_account(unrated.account, actor=unrated.account)
        assert gone.player_kept is False
        if replayed:
            recompute_ratings()
        take_samples(now + timedelta(days=1))

    before, after = _ratings_by_day()
    assert before["settled_ratings", "singles"] == 2
    assert before["settled_ratings", "doubles"] == 4
    assert after == before
    # So the total of Players holds more than those with an Account that is left.
    assert Player.objects.filter(pk__in=[one.pk for one in rated]).count() == 2
    assert not Player.objects.filter(pk=unrated.pk).exists()
