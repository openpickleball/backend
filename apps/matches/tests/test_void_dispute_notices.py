"""The notices of a void dispute (#586, ADR 0131).

A void notice offers the dispute to a player who can make it. When a case
opens, the members who may settle it and the other players are told once.
When the void is upheld, the players who disputed it are told. No email
names a player, the Event, or the Organizer, or quotes a reason. Made-up
data only.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core import mail
from django.utils import timezone

from apps.accounts.models import User
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.matches.emails import render_void_dispute_notice, render_void_notice
from apps.matches.models import Match, NoticeDigestEntry, NoticeKind, Team, VoidDispute
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import raw_update, void_for_test
from apps.matches.tests.void_dispute_builders import (
    REASON,
    age_disputes,
    event_match,
    member_of,
    organizer_void,
)
from apps.matches.workflow import (
    correct_voided_match,
    dispute_void,
    expire_disputes_and_holds,
    restore_voided_match,
    uphold_void,
    withdraw_void_dispute,
)
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
VOIDED = "A match you played in was voided on OPEN"
PLAYER_SUBJECT = "A voided match you played in was disputed on OPEN"
MEMBER_SUBJECT = "A match your organizer voided was disputed on OPEN"
OFFER = "you can dispute the void from the match's page until"
OLD_TEXT = (
    "If you think the match should not have been voided, contact the organizer "
    "that ran the event. If you think the organizer is at fault, you can report "
    "the organizer to OPEN from the app."
)
KEPT = "A player disputed this void. The organizer reviewed it and kept the void."


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def voided(event: Event, players: list[Player], member: User) -> Match:
    return organizer_void(event_match(event, players, member), member)


def _date(days: int) -> str:
    day = datetime.now(UTC).date() + timedelta(days=days)
    return f"{day:%B} {day.day}, {day.year}"


def _sent(subject: str) -> dict[str, str]:
    """The body sent to each address under ``subject``, one email each."""
    found = [message for message in mail.outbox if message.subject == subject]
    bodies = {message.to[0]: str(message.body) for message in found}
    assert len(bodies) == len(found)
    return bodies


def _emails(players: list[Player]) -> set[str]:
    return {player.account.email for player in players}


def _notified(kind: str) -> set[str]:
    return set(
        Notification.objects.filter(kind=kind).values_list("account__email", flat=True)
    )


# The void notice


def test_the_void_notice_offers_the_dispute_until_its_last_day(
    event: Event,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = event_match(event, players, member)

    with django_capture_on_commit_callbacks(execute=True):
        organizer_void(match, member)

    bodies = _sent(VOIDED)
    assert set(bodies) == _emails(players)
    for body in bodies.values():
        assert f"{OFFER} {_date(30)} (UTC)" in body
        assert "report the organizer to OPEN" in body
        assert OLD_TEXT not in body


def test_a_void_nobody_can_dispute_keeps_the_usual_text(
    event: Event, players: list[Player], member: User
) -> None:
    other = event_match(event, players, member)
    void_for_test(other)
    other.refresh_from_db()
    late = organizer_void(
        event_match(event, players, member, games=((11, 1), (11, 2))),
        member,
        days_ago=31,
    )

    for match in (other, late):
        message = render_void_notice(players[0].account, match, team=Team.A)
        body = str(message.body)
        assert OLD_TEXT in body
        assert "dispute" not in body


def test_a_player_who_disputed_already_is_not_offered_it_again(
    voided: Match, players: list[Player]
) -> None:
    dispute_void(voided, actor=players[0].account)

    mine = render_void_notice(players[0].account, voided, team=Team.A)
    other = render_void_notice(players[1].account, voided, team=Team.A)

    assert OFFER not in str(mine.body)
    assert OFFER in str(other.body)


def test_upholding_tells_the_players_who_disputed(
    voided: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    for index in (0, 2, 3):
        dispute_void(voided, actor=players[index].account)
    withdraw_void_dispute(voided, actor=players[3].account)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        uphold_void(voided, actor=member, reason=REASON)

    bodies = _sent(VOIDED)
    assert set(bodies) == _emails([players[0], players[2]])
    assert _notified(NotificationKind.MATCH_VOIDED) == set(bodies)
    for body in bodies.values():
        assert KEPT in body
        assert OFFER not in body
        assert REASON not in body


# The void dispute notice


def test_opening_a_case_tells_the_settling_members_and_the_other_players(
    event: Event,
    voided: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    second = member_of(event)
    playing = member_of(event, players[1].account)
    member_of(event, mfa=False)
    member_of(event, hold_ends_at=timezone.now() + timedelta(hours=1))
    gone = players[3].account
    gone.is_active = False
    gone.save(update_fields=["is_active"])

    with django_capture_on_commit_callbacks(execute=True):
        dispute_void(voided, actor=players[0].account)

    to_members = _sent(MEMBER_SUBJECT)
    to_players = _sent(PLAYER_SUBJECT)
    assert set(to_members) == {member.email, second.email}
    # A member who plays in the match cannot settle it: told as a player.
    assert set(to_players) == {playing.email, players[2].account.email}
    assert _notified("match_void_disputed") == set(to_members) | set(to_players)
    for body in (*to_members.values(), *to_players.values()):
        assert _date(30) in body
        assert "stays voided" in body
        assert voided.public_code in body


def test_joining_and_withdrawing_tell_nobody(
    voided: Match,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    dispute_void(voided, actor=players[0].account)

    with django_capture_on_commit_callbacks(execute=True):
        dispute_void(voided, actor=players[1].account)
        withdraw_void_dispute(voided, actor=players[1].account)
        dispute_void(voided, actor=players[1].account)

    assert mail.outbox == []
    assert not Notification.objects.filter(kind="match_void_disputed").exists()


def test_a_case_opened_again_is_told_again(
    voided: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    dispute_void(voided, actor=players[0].account)
    withdraw_void_dispute(voided, actor=players[0].account)

    with django_capture_on_commit_callbacks(execute=True):
        dispute_void(voided, actor=players[1].account)

    assert set(_sent(MEMBER_SUBJECT)) == {member.email}
    # The player who withdrew cannot dispute it again, so is not told.
    assert set(_sent(PLAYER_SUBJECT)) == _emails(players[2:])


def _withdraw(match: Match, players: list[Player], member: User) -> None:
    withdraw_void_dispute(match, actor=players[0].account)


def _uphold(match: Match, players: list[Player], member: User) -> None:
    uphold_void(match, actor=member, reason=REASON)


def _expire(match: Match, players: list[Player], member: User) -> None:
    age_disputes(match, timezone.now() - timedelta(days=31))
    assert expire_disputes_and_holds() == 1


@pytest.mark.digest_waits
@pytest.mark.parametrize("close", [_withdraw, _uphold, _expire])
def test_a_waiting_notice_is_dropped_once_the_case_closes(
    voided: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
    close: Callable[[Match, list[Player], User], None],
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        dispute_void(voided, actor=players[0].account)
    waiting = NoticeDigestEntry.objects.filter(kind=NoticeKind.MATCH_VOID_DISPUTED)
    assert waiting.count() == 4
    close(voided, players, member)

    run_digests()

    assert mail.outbox == []
    assert not waiting.exists()


@pytest.mark.digest_waits
def test_a_waiting_notice_is_dropped_for_a_player_who_joined(
    voided: Match,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        dispute_void(voided, actor=players[0].account)
    dispute_void(voided, actor=players[1].account)

    run_digests()

    assert set(_sent(PLAYER_SUBJECT)) == _emails(players[2:])


# The match that replaces the void


def test_a_restored_match_is_told_as_a_recorded_match(
    voided: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    dispute_void(voided, actor=players[0].account)

    with django_capture_on_commit_callbacks(execute=True):
        new = restore_voided_match(voided, actor=member, reason=REASON)

    assert {message.to[0] for message in mail.outbox} == _emails(players)
    assert len(mail.outbox) == 4
    for message in mail.outbox:
        assert new.public_code in str(message.body)
        assert voided.public_code not in str(message.body)
    assert _notified(NotificationKind.MATCH_VOIDED) == set()


@pytest.mark.digest_waits
def test_a_waiting_void_notice_is_dropped_once_the_match_is_restored(
    event: Event,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = event_match(event, players, member)
    with django_capture_on_commit_callbacks(execute=True):
        organizer_void(match, member)
        dispute_void(match, actor=players[0].account)
        new = restore_voided_match(match, actor=member, reason=REASON)

    run_digests()

    for body in (str(message.body) for message in mail.outbox):
        assert "voided" not in body
        assert new.public_code in body
    assert {message.to[0] for message in mail.outbox} == _emails(players)


def test_a_player_the_correction_drops_gets_the_void_notice(
    voided: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    new_player = PlayerFactory.create()
    dispute_void(voided, actor=players[0].account)

    with django_capture_on_commit_callbacks(execute=True):
        correct_voided_match(
            voided,
            actor=member,
            reason=REASON,
            format="doubles",
            team_a=players[:2],
            team_b=[players[2], new_player],
            games=((11, 2), (11, 3)),
            played_on=voided.played_on,
        )

    [(address, body)] = _sent(VOIDED).items()
    assert address == players[3].account.email
    assert "dispute" not in body
    told = {m.to[0] for m in mail.outbox if m.subject != VOIDED}
    assert told == _emails([*players[:3], new_player])


# The emails


@pytest.mark.digest_waits
def test_the_digest_lists_the_void_and_its_dispute(
    event: Event,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    first = event_match(event, players, member)
    second = event_match(event, players, member, games=((11, 1), (11, 2)))
    with django_capture_on_commit_callbacks(execute=True):
        organizer_void(first, member)
        organizer_void(second, member)
        dispute_void(first, actor=players[0].account)

    mail.outbox.clear()
    run_digests()

    [message] = [m for m in mail.outbox if m.to == [players[1].account.email]]
    body = str(message.body)
    assert message.subject == "Updates on your matches on OPEN"
    assert "VOIDED MATCHES" in body
    assert "DISPUTED VOIDS" in body
    assert body.count(f"You can dispute this void until {_date(30)} (UTC).") == 2
    assert f"Ends on its own: {_date(30)}" in body
    assert_clean_message(message)
    for player in players:
        assert player.display_name not in body
    for text in (REASON, event.name, event.organizer.name):
        assert text not in body


@pytest.mark.parametrize("as_member", [True, False])
def test_the_notice_names_the_match_and_no_one_else(
    event: Event, voided: Match, players: list[Player], member: User, as_member: bool
) -> None:
    dispute_void(voided, actor=players[0].account)
    ends_on = datetime.now(UTC).date() + timedelta(days=30)

    message = render_void_dispute_notice(
        member if as_member else players[2].account,
        voided,
        team=None if as_member else Team.B,
        ends_on=ends_on,
    )

    body = str(message.body)
    assert_clean_message(message)
    assert ("7-11" in body) is not as_member
    for player in players:
        assert player.display_name not in body
        assert player.public_code not in body
    for text in (REASON, event.name, event.organizer.name):
        assert text not in body


def test_the_notice_refuses_what_it_is_not_for(
    voided: Match, players: list[Player]
) -> None:
    account = players[1].account
    today = datetime.now(UTC).date()

    with pytest.raises(ValueError, match="open dispute"):
        render_void_dispute_notice(account, voided, team=Team.A, ends_on=today)
    VoidDispute.objects.create(match=voided, player=players[0])
    account.is_active = False
    with pytest.raises(ValueError, match="active account"):
        render_void_dispute_notice(account, voided, team=Team.A, ends_on=today)
    account.is_active = True
    raw_update(voided, status="confirmed")
    voided.refresh_from_db()
    with pytest.raises(ValueError, match="open dispute"):
        render_void_dispute_notice(account, voided, team=Team.A, ends_on=today)
