"""``prepare_club_members`` repairs what the release before Club members can
leave on this schema (#884, ADR 0173). Made-up data only.
"""

from datetime import date
from io import StringIO
from typing import Any

import pytest
from django.core.management import CommandError, call_command

from apps.accounts.deletion import delete_account
from apps.audit.models import AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, taken_down_club
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players.models import ClubMembership, Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

COMMAND = "prepare_club_members"
ON_MESSAGE = "Club members are on"


def _counts(removed: int, added: int, hidden: int) -> str:
    return (
        f"Memberships removed: {removed}\n"
        f"Memberships added: {added}\n"
        f"Players aged 13 to 17 whose Clubs were hidden: {hidden}\n"
    )


def _run(*options: str) -> str:
    out = StringIO()
    call_command(COMMAND, *options, stdout=out)
    return out.getvalue()


def _member(player: Player, *clubs: Club) -> None:
    for club in clubs:
        ClubMembership.objects.create(player=player, club=club)


def _clubs(player: Player) -> set[int]:
    return set(
        ClubMembership.objects.filter(player=player).values_list("club_id", flat=True)
    )


def _player_at(club: Club | None) -> Player:
    """A Player whose home club was set by a release that does not know
    memberships."""
    player: Player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(home_club=club)
    player.refresh_from_db()
    return player


def _show(player: Player) -> None:
    PlayerPrivacy.objects.filter(player=player).update(club_visibility="signed_in")


def _visibility(player: Player) -> str:
    return PlayerPrivacy.objects.get(player=player).club_visibility


def _minor() -> Player:
    made: Player = PlayerFactory.create(birth_year=date.today().year - 15)
    _show(made)
    return made


def _deleted_with_a_membership() -> Player:
    """A Player a match keeps, deleted by a release that does not know
    memberships."""
    player: Player = PlayerFactory.create()
    MatchParticipantFactory.create(player=player)
    delete_account(player.account, actor=player.account)
    _member(player, ClubFactory.create())
    return player


@pytest.fixture
def switch(settings: Any) -> Any:
    settings.CLUB_MEMBERS_ENABLED = False
    return settings


@pytest.fixture(autouse=True)
def _off(switch: Any) -> None:
    """Off, as before the first turn on."""


def test_it_puts_drifted_rows_right_and_can_run_again() -> None:
    home, earlier = ClubFactory.create(), ClubFactory.create()
    changed = _player_at(home)
    _member(changed, earlier)
    removed = _player_at(None)
    _member(removed, earlier)
    down = _player_at(taken_down_club())
    right = _player_at(home)
    _member(right, home)
    _show(right)
    deleted = _deleted_with_a_membership()
    minor = _minor()
    events = AuditEvent.objects.count()

    dry = _run("--dry-run")

    assert dry == "Dry run: nothing was changed.\n" + _counts(3, 2, 1)
    assert _clubs(changed) == {earlier.pk}
    assert _clubs(down) == set()
    assert _visibility(minor) == "signed_in"

    assert _run() == _counts(3, 2, 1)

    assert _clubs(changed) == {home.pk}
    assert _clubs(removed) == set()
    assert _clubs(down) == {down.home_club_id}
    assert _clubs(right) == {home.pk}
    assert _clubs(deleted) == set()
    assert (_visibility(minor), _visibility(right)) == ("private", "signed_in")
    # As in migration 0035.
    assert AuditEvent.objects.count() == events

    assert _run() == _counts(0, 0, 0)


@pytest.mark.parametrize("options", [[], ["--dry-run"]])
def test_it_refuses_while_club_members_are_on(options: list[str], switch: Any) -> None:
    switch.CLUB_MEMBERS_ENABLED = True
    player = PlayerFactory.create()
    _member(player, ClubFactory.create())

    with pytest.raises(CommandError, match=ON_MESSAGE):
        _run(*options)

    assert len(_clubs(player)) == 1


@pytest.mark.parametrize("enabled", [True, False])
def test_after_launch_keeps_the_clubs_players_joined(
    enabled: bool, switch: Any
) -> None:
    switch.CLUB_MEMBERS_ENABLED = enabled
    joined = _player_at(ClubFactory.create())
    _member(joined, ClubFactory.create())
    clubs = _clubs(joined)
    # Not deleted, only deactivated.
    inactive = PlayerFactory.create()
    inactive.account.is_active = False
    inactive.account.save()
    _member(inactive, ClubFactory.create())
    deleted = _deleted_with_a_membership()
    minor = _minor()

    dry = _run("--after-launch", "--dry-run")
    assert dry == "Dry run: nothing was changed.\n" + _counts(1, 0, 1)
    assert len(_clubs(deleted)) == 1

    assert _run("--after-launch") == _counts(1, 0, 1)

    assert _clubs(joined) == clubs
    assert len(_clubs(inactive)) == 1
    assert _clubs(deleted) == set()
    assert _visibility(minor) == "private"
