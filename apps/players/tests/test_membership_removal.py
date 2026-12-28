"""What removes Club memberships, and the data export that lists them (#884,
ADR 0173): Account deletion, the under-13 removal, and a Club's delete.
Made-up data only.
"""

from typing import Any

import pytest
from django.contrib import admin
from django.test import RequestFactory

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, taken_down_club
from apps.exports.builder import build_export
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players.memberships import stored_memberships
from apps.players.models import ClubMembership, Player
from apps.players.tests.factories import PlayerFactory
from apps.players.underage import remove_underage_player

pytestmark = pytest.mark.django_db


def _in_clubs(**kwargs: Any) -> Player:
    """A player in two Clubs, one of them taken down and their home club."""
    player: Player = PlayerFactory.create(**kwargs)
    down = taken_down_club()
    for club in (ClubFactory.create(), down):
        ClubMembership.objects.create(player=player, club=club)
    Player.objects.filter(pk=player.pk).update(home_club=down)
    player.refresh_from_db()
    return player


@pytest.mark.parametrize("kept", [True, False])
def test_account_deletion_deletes_the_memberships(kept: bool) -> None:
    player, other = _in_clubs(), _in_clubs()
    if kept:
        MatchParticipantFactory.create(player=player)

    result = delete_account(player.account, actor=player.account)

    assert result.player_kept is kept
    assert set(ClubMembership.objects.values_list("player_id", flat=True)) == {other.pk}
    assert Club.objects.count() >= 2


def test_the_under_13_removal_deletes_the_memberships() -> None:
    player = _in_clubs(minor=True)
    MatchParticipantFactory.create(player=player)
    moderator = UserFactory.create(is_superuser=True)

    remove_underage_player(player, moderator=moderator)

    assert Player.objects.filter(pk=player.pk).exists()
    assert not ClubMembership.objects.exists()


@pytest.mark.parametrize("bulk", [True, False])
def test_deleting_a_club_in_the_admin_ends_its_memberships(bulk: bool) -> None:
    player = _in_clubs()
    club = Club.objects.get(home_players=player)
    request = RequestFactory().post("/")
    request.user = UserFactory.create(is_superuser=True)
    model_admin = admin.site.get_model_admin(Club)

    if bulk:
        model_admin.delete_queryset(request, Club.objects.filter(pk=club.pk))
    else:
        model_admin.delete_model(request, club)

    player.refresh_from_db()
    assert player.home_club_id is None
    assert ClubMembership.objects.filter(player=player).count() == 1


def test_the_export_lists_every_membership() -> None:
    player = _in_clubs()

    exported = build_export(player.account).club_memberships

    assert [row.model_dump() for row in exported] == [
        {"club": club.public_code, "name": club.name, "joined_at": joined_at}
        for club, joined_at in stored_memberships(player)
    ]
    assert len(exported) == 2


def test_the_export_of_an_account_with_no_player_lists_none() -> None:
    assert build_export(UserFactory.create()).club_memberships == []
