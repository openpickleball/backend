"""Account deletion deletes the player's Rating Notice (#58, ADR 0145).

The row ties a player to a rating change and the day of their last
email, so it goes in the deletion's transaction, also when the Player is
kept. Other players' notices stay. Made-up data only.
"""

import pytest
from django.core import mail
from pytest_django.fixtures import Settings

from apps.accounts.deletion import delete_account
from apps.players.models import Player
from apps.ratings.models import RatingNotice
from apps.ratings.tests.notices import replayed, run_notices, verified_player

pytestmark = pytest.mark.django_db


def test_a_kept_player_loses_the_notice_and_others_stay(settings: Settings) -> None:
    settings.RATING_CHANGE_EMAILS_ENABLED = True
    gone, other = verified_player(), verified_player()
    for player in (gone, other):
        replayed(player, 3.5, matches_played=1)

    result = delete_account(gone.account, actor=gone.account)
    run_notices()

    assert result.player_kept is True
    assert list(RatingNotice.objects.values_list("player_id", flat=True)) == [other.pk]
    assert [m.to for m in mail.outbox] == [[other.account.email]]


def test_a_notice_does_not_keep_a_player() -> None:
    player = verified_player()
    RatingNotice.objects.create(player=player)

    result = delete_account(player.account, actor=player.account)

    assert result.player_kept is False
    assert not Player.objects.filter(pk=player.pk).exists()
    assert not RatingNotice.objects.exists()
