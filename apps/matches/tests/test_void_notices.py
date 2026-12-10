"""The void notice: an Organizer voided a match its players played in (#566).

When a member of the Event's verified Organizer voids a match through
``void_match(as_organizer=True)``, each participant whose Account is
active gets one email and one ``match_voided`` notification, queued after
commit, and one push for them all. A failure is logged by row id and
class only and never fails the void. Made-up data only.
"""

import logging
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.db import transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.matches import notices
from apps.matches.emails import VOID_NOTICE, render_void_notice
from apps.matches.models import Match, MatchFormat, MatchStatus, Team
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.workflow import dispute_match, edit_match, void_match
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up reason for a test."
SUBJECT = "A match you played in was voided on OPEN"


@pytest.fixture
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _record(players: list[Player], event: Event, submitter: User) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=submitter,
        event=event,
    ).match


def _void_notices() -> list[Any]:
    return [message for message in mail.outbox if message.subject == SUBJECT]


@pytest.mark.parametrize("dispute", [False, True])
def test_each_player_gets_one_email_and_one_notification(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
    dispute: bool,
) -> None:
    match = _record(players, event, member)
    if dispute:
        match = dispute_match(match, actor=players[0].account)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    emailed = Counter(message.to[0] for message in _void_notices())
    assert emailed == Counter(player.account.email for player in players)
    notified = Counter(
        Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).values_list(
            "account__email", flat=True
        )
    )
    assert notified == emailed
    assert set(
        Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).values_list(
            "match_id", flat=True
        )
    ) == {match.pk}
    [call] = pushes.call_args_list
    assert len(call.args[0]) == len(players)


def test_an_inactive_account_gets_neither(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _record(players, event, member)
    gone = players[3].account
    gone.is_active = False
    gone.save(update_fields=["is_active"])

    with django_capture_on_commit_callbacks(execute=True):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    emailed = {message.to[0] for message in _void_notices()}
    assert emailed == {player.account.email for player in players[:3]}
    assert not Notification.objects.filter(
        account=gone, kind=NotificationKind.MATCH_VOIDED
    ).exists()


def test_a_rolled_back_void_sends_nothing(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _record(players, event, member)

    class Rollback(Exception):
        pass

    def void_then_fail() -> None:
        with transaction.atomic():
            void_match(match, actor=member, reason=REASON, as_organizer=True)
            raise Rollback

    with django_capture_on_commit_callbacks(execute=True), pytest.raises(Rollback):
        void_then_fail()

    assert _void_notices() == []
    assert not Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).exists()


def test_a_void_without_as_organizer_sends_no_void_notice(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _record(players, event, member)

    with django_capture_on_commit_callbacks(execute=True):
        void_match(match, actor=member)

    assert _void_notices() == []


def test_a_failed_notice_is_logged_by_id_and_never_fails_the_void(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    match = _record(players, event, member)

    with (
        mock.patch.object(notices, "queue_email", side_effect=RuntimeError("secret")),
        caplog.at_level(logging.WARNING, logger="apps.matches.notices"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED
    assert str(match.pk) in caplog.text
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text
    assert not Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).exists()


def test_the_notice_names_the_match_and_no_one_else(
    players: list[Player], event: Event, member: User
) -> None:
    match = void_match(
        _record(players, event, member),
        actor=member,
        reason=REASON,
        as_organizer=True,
    )

    message = render_void_notice(players[2].account, match, team=Team.B)

    assert message.subject == SUBJECT
    assert message.to == [players[2].account.email]
    body = str(message.body)
    assert str(match.public_code) in body
    # Team B's scores first.
    assert "7-11" in body
    assert REASON not in body
    for player in players:
        assert player.display_name not in body
    assert event.name not in body
    assert_clean_message(message)


def test_the_notice_refuses_a_match_that_is_not_voided(
    players: list[Player], event: Event, member: User
) -> None:
    match = _record(players, event, member)

    with pytest.raises(ValueError, match="voided"):
        render_void_notice(players[0].account, match, team=Team.A)


def test_the_notice_refuses_an_inactive_account(
    players: list[Player], event: Event, member: User
) -> None:
    match = void_match(
        _record(players, event, member),
        actor=member,
        reason=REASON,
        as_organizer=True,
    )
    account = players[0].account
    account.is_active = False

    with pytest.raises(ValueError, match="active"):
        render_void_notice(account, match, team=Team.A)


def test_the_template_prefix_is_the_void_notice() -> None:
    assert VOID_NOTICE == "matches/email/void_notice"


@pytest.mark.parametrize("settling", [False, True])
def test_a_correction_keeping_every_player_sends_no_void_notice_or_notification(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
    settling: bool,
) -> None:
    match = _record(players, event, member)
    if settling:
        match = dispute_match(match, actor=players[0].account)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=member,
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=players[2:],
            team_b=players[:2],
            games=((11, 2), (11, 3)),
            played_on=WORKFLOW_PLAYED_ON,
            as_organizer=not settling,
        )

    assert _void_notices() == []
    assert not Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).exists()
