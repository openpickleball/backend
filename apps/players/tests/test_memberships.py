"""Joining and leaving Clubs, and who a Club's visible members are (#884,
ADR 0173), in ``apps.players.memberships`` and the home club's part of
``apps.players.services``. Made-up data only.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, taken_down_club
from apps.matches.models import MatchParticipant, Team
from apps.players.memberships import (
    CLUB_LIMIT_MESSAGE,
    CLUBS_PER_PLAYER,
    ClubLimitReached,
    ClubMembersOff,
    ClubNotShown,
    join_club,
    leave_club,
    own_clubs,
    shows_clubs_q,
    visible_members,
)
from apps.players.models import ClubMembership, Player, PlayerPrivacy, Visibility
from apps.players.services import NotOwnPlayer, create_player, update_profile
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def club_members_on(settings: Any) -> None:
    settings.CLUB_MEMBERS_ENABLED = True


@pytest.fixture
def player() -> Player:
    made: Player = PlayerFactory.create()
    return made


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create()
    return made


on = pytest.mark.usefixtures("club_members_on")
in_both_states = pytest.mark.parametrize("enabled", [True, False])


def _join(player: Player, club: Club) -> bool:
    return join_club(player=player, actor=player.account, club=club)


def _leave(player: Player, club: Club) -> bool:
    return leave_club(player=player, actor=player.account, club_code=club.public_code)


def _set_home(player: Player, club: Club | None) -> None:
    update_profile(player=player, actor=player.account, changes={"home_club": club})


def _fill(player: Player, count: int) -> list[Club]:
    clubs: list[Club] = ClubFactory.create_batch(count)
    for club in clubs:
        ClubMembership.objects.create(player=player, club=club)
    return clubs


def _clubs(player: Player) -> set[int]:
    return set(
        ClubMembership.objects.filter(player=player).values_list("club_id", flat=True)
    )


def _home(player: Player) -> int | None:
    return Player.objects.get(pk=player.pk).home_club_id


def _take_down(club: Club) -> None:
    Club.objects.filter(pk=club.pk).update(taken_down_at=timezone.now())


def _put_back(club: Club) -> None:
    Club.objects.filter(pk=club.pk).update(taken_down_at=None)


def _changed(player: Player) -> list[list[str]]:
    """The fields each profile change event names, oldest first."""
    events = AuditEvent.objects.filter(
        action=AuditAction.PLAYER_PROFILE_CHANGE,
        target_content_type=ContentType.objects.get_for_model(Player),
        target_object_id=str(player.pk),
    ).order_by("pk")
    return [event.after["changed_fields"] for event in events if event.after]


# Joining


@on
def test_a_player_joins_up_to_ten_clubs(player: Player) -> None:
    clubs = ClubFactory.create_batch(CLUBS_PER_PLAYER + 1)

    assert CLUBS_PER_PLAYER == 10
    assert all(_join(player, club) for club in clubs[:10])
    with pytest.raises(ClubLimitReached) as refused:
        _join(player, clubs[10])

    assert str(refused.value) == CLUB_LIMIT_MESSAGE
    assert _clubs(player) == {club.pk for club in clubs[:10]}
    assert _changed(player) == [["clubs"]] * 10


@on
def test_joining_again_changes_nothing_at_the_limit_too(player: Player) -> None:
    clubs = _fill(player, CLUBS_PER_PLAYER)

    assert _join(player, clubs[0]) is False

    assert len(_clubs(player)) == CLUBS_PER_PLAYER
    assert _changed(player) == []


@on
def test_nobody_else_joins_or_leaves_for_the_player(player: Player, club: Club) -> None:
    ClubMembership.objects.create(player=player, club=club)
    other = UserFactory.create()

    with pytest.raises(NotOwnPlayer):
        join_club(player=player, actor=other, club=ClubFactory.create())
    with pytest.raises(NotOwnPlayer):
        leave_club(player=player, actor=other, club_code=club.public_code)

    assert _clubs(player) == {club.pk}


@on
def test_a_club_taken_down_or_deleted_meanwhile_is_refused(player: Player) -> None:
    down, gone = ClubFactory.create(), ClubFactory.create()
    _take_down(down)
    Club.objects.filter(pk=gone.pk).delete()

    for club in (down, gone):
        with pytest.raises(ClubNotShown):
            _join(player, club)

    assert _clubs(player) == set()


def test_nobody_joins_while_it_is_off(player: Player, club: Club) -> None:
    with pytest.raises(ClubMembersOff):
        _join(player, club)

    assert _clubs(player) == set()


@on
def test_an_event_never_holds_the_club(player: Player, club: Club) -> None:
    _join(player, club)
    _set_home(player, club)
    _leave(player, club)

    for event in AuditEvent.objects.all():
        text = json.dumps([event.before, event.after, event.reason])
        assert club.public_code not in text
        assert club.name not in text
    assert _changed(player) == [["clubs"], ["home_club"], ["clubs", "home_club"]]


# Leaving


@in_both_states
def test_leaving_twice_is_safe(
    player: Player, club: Club, enabled: bool, settings: Any
) -> None:
    settings.CLUB_MEMBERS_ENABLED = enabled
    ClubMembership.objects.create(player=player, club=club)

    assert _leave(player, club) is True
    assert _leave(player, club) is False

    assert _clubs(player) == set()
    assert _changed(player) == [["clubs"]]


@in_both_states
def test_leaving_the_home_club_clears_it(
    player: Player, club: Club, enabled: bool, settings: Any
) -> None:
    settings.CLUB_MEMBERS_ENABLED = enabled
    _set_home(player, club)

    _leave(player, club)

    assert _home(player) is None
    assert _clubs(player) == set()


@on
def test_leaving_another_club_keeps_the_home_club(player: Player, club: Club) -> None:
    other = ClubFactory.create()
    _set_home(player, club)
    _join(player, other)

    _leave(player, other)

    assert _home(player) == club.pk
    assert _clubs(player) == {club.pk}


@on
def test_leaving_a_home_club_with_no_membership_clears_it(
    player: Player, club: Club
) -> None:
    # The release before this one stored a home club alone.
    Player.objects.filter(pk=player.pk).update(home_club=club)

    assert _leave(player, club) is True

    assert _home(player) is None
    assert _changed(player) == [["home_club"]]


# The home club


@in_both_states
def test_a_home_club_is_joined(
    player: Player, club: Club, enabled: bool, settings: Any
) -> None:
    settings.CLUB_MEMBERS_ENABLED = enabled

    _set_home(player, club)

    assert _clubs(player) == {club.pk}
    assert _changed(player) == [["clubs", "home_club"]]


def test_a_new_players_home_club_is_joined(club: Club) -> None:
    player = create_player(
        account=UserFactory.create(),
        first_name="Robin",
        last_name="Quill",
        birth_year=1985,
        birth_month=3,
        gender_division="womens",
        home_club=club,
    )

    assert _clubs(player) == {club.pk}
    assert _changed(player) == []


@on
def test_a_home_club_past_the_limit_changes_nothing(player: Player) -> None:
    clubs = _fill(player, CLUBS_PER_PLAYER)
    _set_home(player, clubs[0])

    with pytest.raises(ValidationError) as refused:
        update_profile(
            player=player,
            actor=player.account,
            changes={"home_club": ClubFactory.create(), "city": "Elm"},
        )

    assert refused.value.message_dict == {"home_club": [CLUB_LIMIT_MESSAGE]}
    assert refused.value.error_dict["home_club"][0].code == "club_limit"
    stored = Player.objects.get(pk=player.pk)
    assert (stored.home_club_id, stored.city) == (clubs[0].pk, player.city)
    assert _clubs(player) == {club.pk for club in clubs}


@on
def test_a_resent_home_club_is_never_refused_at_the_limit(
    player: Player, club: Club
) -> None:
    """The release before this one can leave a home club with no membership.
    An app that sends it again with another change must not be stuck."""
    Player.objects.filter(pk=player.pk).update(home_club=club)
    full = {other.pk for other in _fill(player, 10)}

    update_profile(
        player=player,
        actor=player.account,
        changes={"home_club": club, "city": "Elm"},
    )

    player.refresh_from_db()
    assert (player.home_club_id, player.city) == (club.pk, "Elm")
    assert _clubs(player) == full
    assert _changed(player) == [["city"]]


def test_a_joined_club_becomes_the_home_club_at_the_limit(player: Player) -> None:
    clubs = _fill(player, CLUBS_PER_PLAYER)

    _set_home(player, clubs[3])

    assert _home(player) == clubs[3].pk
    assert _changed(player) == [["home_club"]]


@on
def test_changing_and_removing_the_home_club_keeps_the_memberships(
    player: Player, club: Club
) -> None:
    other = ClubFactory.create()
    _set_home(player, club)
    _set_home(player, other)
    _set_home(player, None)

    assert _home(player) is None
    assert _clubs(player) == {club.pk, other.pk}
    assert _changed(player)[-1] == ["home_club"]


def test_while_off_the_earlier_home_club_is_left(player: Player, club: Club) -> None:
    """The player can neither see nor leave it then, so it would be listed
    the day the switch is turned on."""
    other = ClubFactory.create()
    _set_home(player, club)

    _set_home(player, other)
    assert _clubs(player) == {other.pk}
    _set_home(player, None)

    assert _clubs(player) == set()
    assert _changed(player) == [["clubs", "home_club"]] * 3


def test_while_off_a_full_player_can_change_their_home_club(player: Player) -> None:
    clubs = _fill(player, CLUBS_PER_PLAYER)
    Player.objects.filter(pk=player.pk).update(home_club=clubs[0])
    other = ClubFactory.create()

    _set_home(player, other)

    assert _clubs(player) == {club.pk for club in clubs[1:]} | {other.pk}


@in_both_states
def test_a_resent_home_club_gets_its_missing_membership(
    player: Player, club: Club, enabled: bool, settings: Any
) -> None:
    # As after a rollback to the release before this one.
    settings.CLUB_MEMBERS_ENABLED = enabled
    Player.objects.filter(pk=player.pk).update(home_club=club)

    _set_home(player, club)
    _set_home(player, club)

    assert _clubs(player) == {club.pk}
    assert _changed(player) == [["clubs"]]


# A Club that is taken down


@on
def test_a_taken_down_club_does_not_count_until_it_is_put_back(
    player: Player,
) -> None:
    clubs = _fill(player, CLUBS_PER_PLAYER)
    _take_down(clubs[0])
    extra = ClubFactory.create()

    _join(player, extra)
    assert clubs[0] not in own_clubs(player)
    _put_back(clubs[0])

    assert len(own_clubs(player)) == CLUBS_PER_PLAYER + 1
    with pytest.raises(ClubLimitReached):
        _join(player, ClubFactory.create())
    _leave(player, extra)
    with pytest.raises(ClubLimitReached):
        _join(player, extra)
    _leave(player, clubs[1])
    assert _join(player, extra) is True


@on
def test_a_player_leaves_a_taken_down_club(player: Player, club: Club) -> None:
    _set_home(player, club)
    _take_down(club)

    _leave(player, club)
    _put_back(club)

    assert _clubs(player) == set()
    assert _home(player) is None


# The player's own Clubs


@in_both_states
def test_own_clubs_come_home_first_then_by_name(
    player: Player, enabled: bool, settings: Any
) -> None:
    settings.CLUB_MEMBERS_ENABLED = enabled
    names = ["beta Courts", "Alpha Courts", "Zulu Courts", "alpha courts"]
    clubs = [ClubFactory.create(name=name) for name in names]
    for club in clubs:
        ClubMembership.objects.create(player=player, club=club)
    Player.objects.filter(pk=player.pk).update(home_club=clubs[2])
    ClubMembership.objects.create(player=player, club=taken_down_club())
    player.refresh_from_db()

    alphas = sorted([clubs[1], clubs[3]], key=lambda club: club.public_code)
    assert own_clubs(player) == [clubs[2], *alphas, clubs[0]]


# Who is shown


@on
def test_visible_members_follow_both_settings(club: Club) -> None:
    shown = PlayerFactory.create()
    club_hidden, search_hidden, inactive, no_row, minor = (
        PlayerFactory.create(),
        PlayerFactory.create(),
        PlayerFactory.create(),
        PlayerFactory.create(),
        PlayerFactory.create(minor=True),
    )
    for member in (shown, club_hidden, search_hidden, inactive, no_row, minor):
        ClubMembership.objects.create(player=member, club=club)
    ClubMembership.objects.create(
        player=PlayerFactory.create(), club=ClubFactory.create()
    )
    privacy = PlayerPrivacy.objects
    privacy.filter(player=club_hidden).update(club_visibility=Visibility.PRIVATE)
    privacy.filter(player=search_hidden).update(search_visibility=Visibility.PRIVATE)
    privacy.filter(player=no_row).delete()
    type(inactive.account).objects.filter(pk=inactive.account_id).update(
        is_active=False
    )

    assert list(visible_members(club.pk)) == [shown]
    shows = Player.objects.filter(shows_clubs_q())
    assert set(shows) & {
        shown,
        club_hidden,
        search_hidden,
        inactive,
        no_row,
        minor,
    } == {
        shown,
        search_hidden,
    }


def test_nobody_is_visible_while_it_is_off(player: Player, club: Club) -> None:
    _set_home(player, club)

    assert not visible_members(club.pk).exists()


def test_shows_clubs_takes_a_path_to_the_player() -> None:
    shown = [PlayerFactory.create() for _ in range(3)]
    hidden = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=hidden).update(
        club_visibility=Visibility.PRIVATE
    )
    saved_match(players={Team.A: [hidden, shown[0]], Team.B: shown[1:]})

    found = MatchParticipant.objects.filter(shows_clubs_q("player__"))

    assert {row.player_id for row in found} == {player.pk for player in shown}


# One module

_USE = re.compile(
    r"\bClubMembership\.objects\b|\.club_memberships\b|\b(club_)?memberships__"
)
# Every other read or write of the table has to ask first who may see it.
KNOWN_USES = {"apps/players/memberships.py"}


def test_memberships_are_used_in_one_module() -> None:
    found = {
        path.relative_to(REPO).as_posix()
        for folder in ("apps", "config")
        for path in (REPO / folder).rglob("*.py")
        if not {"tests", "migrations"} & set(path.parts)
        and _USE.search(path.read_text())
    }

    assert found == KNOWN_USES
