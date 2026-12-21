"""Account deletion removes the Player's stored rating percentiles (#57).

A ``RatingPercentile`` row holds a Player's personal data (ADR 0109).
A Player with a rating is kept, cleared, after Account deletion, so its
rows do not cascade away: the deletion must remove them at once, not
leave them to the next refresh. The under-13 removal runs the same
steps. Made-up data only.
"""

from datetime import date

import pytest

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction
from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingPercentile
from apps.ratings.percentiles import refresh_percentiles
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db


def _rated_players() -> list[Player]:
    """Twenty-one adults with stored singles and doubles percentiles."""
    players = [PlayerFactory.create() for _ in range(21)]
    for value, player in enumerate(players):
        for rating_format in (RatingFormat.SINGLES, RatingFormat.DOUBLES):
            make_state(
                player,
                rating_format=rating_format,
                rating=float(value),
                established=True,
                calculated_as_of=date(2026, 3, 31),
            )
    refresh_percentiles()
    return players


def test_account_deletion_removes_the_players_percentiles() -> None:
    players = _rated_players()
    gone = players[0]
    assert RatingPercentile.objects.filter(player=gone).count() == 2

    result = delete_account(gone.account, actor=gone.account)

    assert result.player_kept is True
    assert Player.objects.filter(pk=gone.pk).exists()
    assert not RatingPercentile.objects.filter(player=gone).exists()
    # Other players' values stay until the next refresh.
    assert RatingPercentile.objects.exclude(player=gone).count() == 40


def test_an_under_13_removal_removes_the_players_percentiles() -> None:
    players = _rated_players()
    gone = players[0]

    delete_account(
        gone.account,
        actor=UserFactory.create(),
        action=AuditAction.PLAYER_UNDERAGE_REMOVE,
    )

    assert not RatingPercentile.objects.filter(player=gone).exists()
