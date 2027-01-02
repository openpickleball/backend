"""``repair_club_members`` repairs what the release before Club members can
leave on this schema (#884, ADR 0173, ADR 0174). Made-up data only.
"""

from datetime import date
from io import StringIO

import pytest
from django.core.management import call_command

from apps.accounts.deletion import delete_account
from apps.audit.models import AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players.memberships import leave_club
from apps.players.models import ClubMembership, Player, PlayerPrivacy
from apps.players.services import update_profile
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

COMMAND = "repair_club_members"


def _counts(removed: int, hidden: int) -> str:
    return (
        f"Memberships removed: {removed}\n"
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


def test_it_repairs_only_what_is_wrong_and_can_run_again() -> None:
    joined = _player_at(ClubFactory.create())
    _member(joined, ClubFactory.create())
    _show(joined)
    clubs = _clubs(joined)
    # Not deleted, only deactivated.
    inactive = PlayerFactory.create()
    inactive.account.is_active = False
    inactive.account.save()
    _member(inactive, ClubFactory.create())
    deleted = _deleted_with_a_membership()
    minor = _minor()
    _member(minor, ClubFactory.create())
    events = AuditEvent.objects.count()

    assert _run("--dry-run") == "Dry run: nothing was changed.\n" + _counts(1, 1)
    assert len(_clubs(deleted)) == 1
    assert _visibility(minor) == "signed_in"

    assert _run() == _counts(1, 1)

    assert _clubs(joined) == clubs
    assert _visibility(joined) == "signed_in"
    assert len(_clubs(inactive)) == 1
    assert _clubs(deleted) == set()
    # Hidden, and still in the Club: only the player leaves it.
    assert (_visibility(minor), len(_clubs(minor))) == ("private", 1)
    # As in migration 0035.
    assert AuditEvent.objects.count() == events

    assert _run() == _counts(0, 0)


def test_it_leaves_a_home_club_changed_by_the_release_before_alone() -> None:
    """It cannot be told from a choice made since, so the player settles it:
    they can leave the earlier Club, and saving the new one joins it."""
    earlier, home = ClubFactory.create(), ClubFactory.create()
    changed = _player_at(home)
    _member(changed, earlier)

    assert _run() == _counts(0, 0)

    assert _clubs(changed) == {earlier.pk}
    update_profile(player=changed, actor=changed.account, changes={"home_club": home})
    leave_club(player=changed, actor=changed.account, club_code=earlier.public_code)
    assert _clubs(changed) == {home.pk}
