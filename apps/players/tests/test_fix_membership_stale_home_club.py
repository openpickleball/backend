"""A change to a player's Clubs that waited for a new home club sees that
home club, not the one from before the wait (#884, ADR 0173).

Real transactions on two connections, as in ``test_membership_races``.
Made-up data only.
"""

from typing import Any

import pytest

from apps.audit.models import AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory
from apps.players.models import ClubMembership, Player
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.test_membership_races import (
    _in_turn,
    _leave,
    _member,
    _set_home,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


@pytest.fixture(params=[True, False], ids=["from a club", "from none"])
def earlier(request: pytest.FixtureRequest) -> Club | None:
    return ClubFactory.create() if request.param else None


@pytest.fixture
def player(earlier: Club | None) -> Player:
    made: Player = PlayerFactory.create()
    if earlier is not None:
        _member(made, earlier, home=True)
    return made


@pytest.fixture(params=[True, False], ids=["switch on", "switch off"])
def enabled(request: pytest.FixtureRequest, settings: Any) -> bool:
    settings.CLUB_MEMBERS_ENABLED = request.param
    return bool(request.param)


def _state(player: Player) -> tuple[int | None, set[int]]:
    clubs = ClubMembership.objects.filter(player=player)
    return (
        Player.objects.get(pk=player.pk).home_club_id,
        set(clubs.values_list("club_id", flat=True)),
    )


def test_leaving_the_new_home_club_clears_it(
    player: Player, earlier: Club | None, enabled: bool
) -> None:
    club = ClubFactory.create()

    assert _in_turn(_set_home(player, club), _leave(player, club)) is True

    kept = {earlier.pk} if earlier is not None and enabled else set()
    assert _state(player) == (None, kept)


def test_removing_the_new_home_club_is_not_dropped(
    player: Player, earlier: Club | None, enabled: bool
) -> None:
    club = ClubFactory.create()

    _in_turn(_set_home(player, club), _set_home(player, None))

    kept = {club.pk} | ({earlier.pk} if earlier is not None else set())
    assert _state(player) == (None, kept if enabled else set())
