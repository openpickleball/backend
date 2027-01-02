"""``repair_club_members`` while the player hides their Clubs or deletes
their Account (#884, ADR 0173). It reads each row again under the Player lock.

Real transactions on two connections, as in ``test_membership_races``.
Made-up data only.
"""

import pytest

from apps.audit.models import AuditEvent
from apps.clubs.tests.factories import ClubFactory
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players.models import ClubMembership, Player
from apps.players.services import update_privacy
from apps.players.tests.test_membership_races import (
    _delete_account,
    _in_turn,
    _member,
)
from apps.players.tests.test_repair_club_members import (
    _counts,
    _minor,
    _run,
    _visibility,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


def test_a_player_who_hides_their_clubs_meanwhile_is_not_counted() -> None:
    player = _minor()

    def hide() -> object:
        return update_privacy(
            player=player,
            actor=player.account,
            changes={"club_visibility": "private"},
        )

    assert _in_turn(hide, _run) == _counts(0, 0)

    assert _visibility(player) == "private"


@pytest.mark.parametrize("kept", [True, False])
def test_an_account_deleted_meanwhile_leaves_nothing_to_repair(kept: bool) -> None:
    player = _minor()
    _member(player, ClubFactory.create())
    if kept:
        MatchParticipantFactory.create(player=player)

    assert _in_turn(_delete_account(player), _run) == _counts(0, 0)

    assert Player.objects.filter(pk=player.pk).exists() is kept
    assert not ClubMembership.objects.exists()
