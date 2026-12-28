"""A Club joined or left at the same moment as another change (#884, ADR
0173): two joins never pass the limit, and a take down, a Club delete, and
Account deletion never leave a membership behind or wait for each other.

Real transactions on two connections, each order certain, as in
``test_club_take_down_races``. Made-up data only.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from django.contrib import admin
from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.club_moderation import take_down_club
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.clubs.tests.test_club_take_down_races import _run_in_turn
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players.memberships import (
    CLUBS_PER_PLAYER,
    ClubLimitReached,
    ClubNotShown,
    join_club,
    leave_club,
)
from apps.players.models import ClubMembership, Player
from apps.players.ownership import NotOwnPlayer
from apps.players.services import update_profile
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)

Change = Callable[[], object]


@pytest.fixture(autouse=True)
def _on_with_no_audit_rows(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    settings.CLUB_MEMBERS_ENABLED = True
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


def _staff() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def _join(player: Player, club: Club) -> Change:
    return lambda: join_club(player=player, actor=player.account, club=club)


def _leave(player: Player, club: Club) -> Change:
    return lambda: leave_club(
        player=player, actor=player.account, club_code=club.public_code
    )


def _set_home(player: Player, club: Club | None) -> Change:
    return lambda: update_profile(
        player=player, actor=player.account, changes={"home_club": club}
    )


def _take_down(club: Club) -> Change:
    actor = _staff()
    return lambda: take_down_club(club.pk, actor=actor, reason="Made-up reason.")


def _delete_club(club: Club) -> Change:
    """As the admin's delete page does."""
    request = RequestFactory().post("/")
    request.user = _staff()

    def change() -> None:
        with transaction.atomic():
            # Its own instance: a delete empties the primary key.
            stored = Club.objects.get(pk=club.pk)
            admin.site.get_model_admin(Club).delete_model(request, stored)

    return change


def _delete_account(player: Player) -> Change:
    return lambda: delete_account(player.account, actor=player.account)


def _in_turn(first: Change, second: Change) -> object:
    """What ``second`` returned or raised, once it waited for ``first``."""
    outcome: list[object] = []

    def run() -> None:
        try:
            outcome.append(second())
        except (ClubLimitReached, ClubNotShown, NotOwnPlayer) as error:
            outcome.append(error)

    assert _run_in_turn(first, second=run) is None
    [result] = outcome
    return result


def _member(player: Player, club: Club, *, home: bool = False) -> None:
    ClubMembership.objects.create(player=player, club=club)
    if home:
        Player.objects.filter(pk=player.pk).update(home_club=club)


def test_two_joins_at_nine_make_ten() -> None:
    player = PlayerFactory.create()
    for club in ClubFactory.create_batch(CLUBS_PER_PLAYER - 1):
        _member(player, club)

    second = _in_turn(
        _join(player, ClubFactory.create()), _join(player, ClubFactory.create())
    )

    assert isinstance(second, ClubLimitReached)
    assert ClubMembership.objects.filter(player=player).count() == CLUBS_PER_PLAYER


def test_the_same_join_twice_at_once_makes_one() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()

    assert _in_turn(_join(player, club), _join(player, club)) is False

    assert ClubMembership.objects.count() == 1


def test_a_join_that_waited_for_a_take_down_is_refused() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    take_down = _take_down(club)

    assert isinstance(_in_turn(take_down, _join(player, club)), ClubNotShown)

    assert not ClubMembership.objects.exists()


def test_a_take_down_that_waited_for_a_join_keeps_the_membership() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    take_down = _take_down(club)

    assert _in_turn(_join(player, club), take_down) is True

    assert ClubMembership.objects.count() == 1
    assert Club.objects.get(pk=club.pk).taken_down_at is not None
    assert timezone.now() >= ClubMembership.objects.get().joined_at


def test_a_join_that_waited_for_a_club_delete_is_refused() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    delete = _delete_club(club)

    assert isinstance(_in_turn(delete, _join(player, club)), ClubNotShown)

    assert not ClubMembership.objects.exists()


def test_a_club_delete_that_waited_for_a_join_deletes_the_membership() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    delete = _delete_club(club)

    _in_turn(_join(player, club), delete)

    assert not Club.objects.filter(pk=club.pk).exists()
    assert not ClubMembership.objects.exists()


@pytest.mark.parametrize("home", [True, False])
def test_a_leave_that_waited_for_a_club_delete_finds_nothing(home: bool) -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    _member(player, club, home=home)
    delete = _delete_club(club)

    assert _in_turn(delete, _leave(player, club)) is False

    assert Player.objects.get(pk=player.pk).home_club_id is None


def test_a_club_delete_and_a_leave_never_wait_for_each_other() -> None:
    """The delete waits for the player's own row before it takes any
    membership row, so a player who holds theirs can still remove one."""
    player, club = PlayerFactory.create(), ClubFactory.create()
    _member(player, club, home=True)
    delete = _delete_club(club)
    raised: list[BaseException] = []

    def run() -> None:
        try:
            delete()
        except DatabaseError as error:
            raised.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    try:
        with transaction.atomic():
            Player.objects.select_for_update().get(pk=player.pk)
            thread.start()
            wait_until_blocked_by_this_connection()
            assert _leave(player, club)() is True
    finally:
        if thread.ident is not None:
            thread.join(timeout=WAIT_SECONDS)

    assert raised == []
    assert not Club.objects.filter(pk=club.pk).exists()


def test_a_join_that_waited_for_account_deletion_is_refused() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    # A match keeps the Player, so only the Account's state refuses it.
    MatchParticipantFactory.create(player=player)

    second = _in_turn(_delete_account(player), _join(player, club))

    assert isinstance(second, NotOwnPlayer)
    assert not ClubMembership.objects.filter(player=player).exists()


def test_account_deletion_that_waited_for_a_join_deletes_the_membership() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    MatchParticipantFactory.create(player=player)

    _in_turn(_join(player, club), _delete_account(player))

    assert Player.objects.filter(pk=player.pk).exists()
    assert not ClubMembership.objects.filter(player=player).exists()
