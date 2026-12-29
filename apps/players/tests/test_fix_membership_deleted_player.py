"""A change that finds its Player hard-deleted meanwhile is refused like any
other that is not the player's own, never a 500 (#884, ADR 0173).

A player with no match who deletes their Account is hard-deleted. Made-up
data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.test import Client

from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory
from apps.players import club_api
from apps.players.memberships import join_club, leave_club
from apps.players.models import Player
from apps.players.ownership import NotOwnPlayer
from apps.players.services import update_privacy, update_profile
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _on(settings: Any) -> None:
    settings.CLUB_MEMBERS_ENABLED = True


@pytest.fixture
def gone() -> Player:
    """A Player read just before it was hard-deleted."""
    made: Player = PlayerFactory.create()
    Player.objects.get(pk=made.pk).delete()
    return made


CHANGES: dict[str, Callable[[Player, Club], object]] = {
    "join": lambda player, club: join_club(
        player=player, actor=player.account, club=club
    ),
    "leave": lambda player, club: leave_club(
        player=player, actor=player.account, club_code=club.public_code
    ),
    "profile": lambda player, club: update_profile(
        player=player, actor=player.account, changes={"home_club": club}
    ),
    "privacy": lambda player, club: update_privacy(
        player=player, actor=player.account, changes={"club_visibility": "private"}
    ),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES.keys())
def test_a_change_to_a_deleted_player_is_refused(
    change: Callable[[Player, Club], object], gone: Player
) -> None:
    with pytest.raises(NotOwnPlayer):
        change(gone, ClubFactory.create())


@pytest.mark.parametrize(("method", "status"), [("put", 404), ("delete", 204)])
def test_the_membership_operations_never_answer_500(
    method: str, status: int, gone: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The request read the Player just before the delete committed.
    monkeypatch.setattr(club_api, "_own_player", lambda request: gone)
    client = Client(raise_request_exception=False)
    client.force_login(gone.account)
    path = f"/api/v1/clubs/{ClubFactory.create().public_code}/membership"

    assert getattr(client, method)(path).status_code == status
