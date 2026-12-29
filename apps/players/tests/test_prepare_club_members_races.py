"""``prepare_club_members`` while a player changes their home club, or the
Club is deleted (#884, ADR 0173). It reads each row again under its locks.

Real transactions on two connections, as in ``test_membership_races``.
Made-up data only.
"""

from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command

from apps.audit.models import AuditEvent
from apps.clubs.tests.factories import ClubFactory
from apps.players.models import ClubMembership, Player
from apps.players.tests.test_membership_races import (
    _delete_club,
    _in_turn,
    _member,
    _set_home,
)
from apps.players.tests.test_prepare_club_members import _player_at

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _off_with_no_audit_rows(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    settings.CLUB_MEMBERS_ENABLED = False
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


def _prepare() -> str:
    out = StringIO()
    call_command("prepare_club_members", stdout=out)
    return out.getvalue()


def _state(player: Player) -> tuple[int | None, set[int]]:
    clubs = ClubMembership.objects.filter(player=player)
    return (
        Player.objects.get(pk=player.pk).home_club_id,
        set(clubs.values_list("club_id", flat=True)),
    )


@pytest.mark.parametrize("removes", [True, False])
def test_a_home_club_changed_meanwhile_wins(removes: bool) -> None:
    # Drifted both ways: no membership of the home club, one of another.
    player = _player_at(ClubFactory.create())
    _member(player, ClubFactory.create())
    club = None if removes else ClubFactory.create()

    _in_turn(_set_home(player, club), _prepare)

    assert _state(player) == ((None, set()) if club is None else (club.pk, {club.pk}))


def test_a_club_deleted_meanwhile_gets_no_membership() -> None:
    club = ClubFactory.create()
    player = _player_at(club)

    _in_turn(_delete_club(club), _prepare)

    assert _state(player) == (None, set())
