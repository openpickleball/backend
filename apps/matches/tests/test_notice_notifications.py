"""In-app notifications next to the match notices (issue #369, ADR 0075).

Each Account that gets a match notice email also gets one in-app
notification per match the email lists, made in the same callback or
batch task, and none when the change rolls back. The notifications of
one callback or task go to one ``send_push`` task. Made-up data only.
"""

from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.db import transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import tasks
from apps.matches.models import Match, MatchFormat
from apps.matches.results_files import process_results_file
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.results_file_builders import row, upload
from apps.matches.workflow import dispute_match
from apps.notifications import services as notification_services
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
OTHER_GAMES = ((11, 2), (11, 3))


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    # The CSV tests call processing directly.
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


@pytest.fixture
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _emailed() -> Counter[str]:
    """How many notice emails each address got."""
    return Counter(message.to[0] for message in mail.outbox)


def _notified(kind: str) -> Counter[str]:
    """How many notifications of ``kind`` each Account's address got."""
    return Counter(
        Notification.objects.filter(kind=kind).values_list("account__email", flat=True)
    )


def _matches_of(account: User) -> list[int]:
    return sorted(
        Notification.objects.filter(account=account).values_list("match_id", flat=True)
    )


def _record(
    players: list[Player],
    *,
    event: Event | None = None,
    submitter: User | None = None,
    games: tuple[tuple[int, int], ...] = WORKFLOW_GAMES,
) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=games,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=submitter or players[0].account,
        event=event,
    ).match


def test_a_dispute_notifies_exactly_the_emailed_accounts(
    players: list[Player],
    confirmed: Match,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        dispute_match(confirmed, actor=players[0].account)

    assert _notified(NotificationKind.MATCH_DISPUTED) == _emailed()
    assert set(_emailed()) == {players[2].account.email, players[3].account.email}
    assert set(Notification.objects.values_list("match_id", flat=True)) == {
        confirmed.pk
    }
    [call] = pushes.call_args_list
    assert sorted(call.args[0]) == sorted(
        Notification.objects.values_list("pk", flat=True)
    )


def test_a_rolled_back_dispute_notifies_nobody(
    players: list[Player],
    confirmed: Match,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    class Rollback(Exception):
        pass

    def dispute_then_fail() -> None:
        with transaction.atomic():
            dispute_match(confirmed, actor=players[0].account)
            raise Rollback

    with django_capture_on_commit_callbacks(execute=True), pytest.raises(Rollback):
        dispute_then_fail()

    assert not Notification.objects.exists()
    pushes.assert_not_called()


def test_a_hold_notifies_each_emailed_account_once_per_held_match(
    players: list[Player],
    confirmed: Match,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        newer = _record(players, games=OTHER_GAMES)

    # One digest email lists both held matches (#37); a notification
    # each.
    assert _notified(NotificationKind.MATCH_HELD) == Counter(
        {email: 2 for email in _emailed()}
    )
    assert set(_emailed().values()) == {1}
    for player in players:
        assert _matches_of(player.account) == sorted([newer.pk, confirmed.pk])
    [call] = pushes.call_args_list
    assert len(call.args[0]) == 2 * len(players)


def test_a_recorded_event_match_notifies_each_player(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        match = _record(players, event=event, submitter=member)

    assert _notified(NotificationKind.MATCH_RECORDED) == _emailed()
    assert set(_emailed()) == {player.account.email for player in players}
    for player in players:
        assert _matches_of(player.account) == [match.pk]
    pushes.assert_called_once()


def test_an_upload_notifies_once_per_match_and_pushes_once(
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    me, *others = [PlayerFactory.create() for _ in range(4)]
    results_file = upload(member, event, [row(me, other, 5) for other in others])

    with django_capture_on_commit_callbacks(execute=True):
        process_results_file(results_file.pk)

    matches = list(Match.objects.order_by("pk"))
    assert len(matches) == 3
    # One email lists three matches; the in-app list gets three entries.
    assert _emailed()[me.account.email] == 1
    assert _matches_of(me.account) == [match.pk for match in matches]
    assert set(_notified(NotificationKind.MATCH_RECORDED)) == set(_emailed())
    for other in others:
        assert len(_matches_of(other.account)) == 1
    [call] = pushes.call_args_list
    assert len(call.args[0]) == 6


def test_a_trial_match_notifies_with_the_confirmation_request(
    players: list[Player],
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    trial_event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    submitter: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=trial_event.organizer, account=submitter)

    with django_capture_on_commit_callbacks(execute=True):
        match = _record(players, event=trial_event, submitter=submitter)

    assert _notified(NotificationKind.MATCH_CONFIRMATION_REQUESTED) == _emailed()
    assert set(_emailed()) == {player.account.email for player in players}
    for player in players:
        assert _matches_of(player.account) == [match.pk]


def test_an_inactive_account_gets_neither(
    players: list[Player],
    pending: Match,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    gone = players[1].account
    gone.is_active = False
    gone.save(update_fields=["is_active"])

    with django_capture_on_commit_callbacks(execute=True):
        dispute_match(pending, actor=players[2].account)

    assert set(_emailed()) == {players[0].account.email}
    assert _notified(NotificationKind.MATCH_DISPUTED) == _emailed()


def test_a_failed_notification_never_stops_the_email(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with (
        mock.patch.object(
            notification_services, "notify", side_effect=RuntimeError("made up")
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        _record(players, event=event, submitter=member)

    assert set(_emailed()) == {player.account.email for player in players}
    pushes.assert_not_called()


def test_a_failed_email_makes_no_notification(
    players: list[Player],
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    from apps.matches import notices

    with (
        mock.patch.object(notices, "_store", side_effect=RuntimeError("made up")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        _record(players, event=event, submitter=member)

    assert not Notification.objects.exists()
    pushes.assert_not_called()
