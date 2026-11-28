"""The notice for a trial match asks its players to confirm it (#371).

A match recorded during its Organizer's trial does not count until a
player on each team confirms it, so its players get the match
confirmation request in place of the recorded match notice (ADR 0041,
ADR 0064). Made-up data only.
"""

from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import pytest
from django.core import mail

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import notices, tasks
from apps.matches.models import Match, MatchFormat
from apps.matches.results_files import process_results_file
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.results_file_builders import row, upload
from apps.matches.workflow import confirm_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
ONE_REQUEST = "A match is waiting for your confirmation on OPEN"
SEVERAL_REQUESTS = "Matches waiting for your confirmation on OPEN"
RECORDED = "A match you played in was recorded on OPEN"


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


@pytest.fixture
def trial_event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    return made


@pytest.fixture
def member(trial_event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=trial_event.organizer, account=account)
    return account


def _record(event: Event, member: User, players: list[Player]) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    ).match


def _subjects() -> dict[str, list[str]]:
    sent: dict[str, list[str]] = {}
    for message in mail.outbox:
        [to] = message.to
        sent.setdefault(to, []).append(str(message.subject))
    return sent


def test_each_player_of_a_trial_match_gets_a_confirmation_request(
    trial_event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        match = _record(trial_event, member, players)
    assert _subjects() == {p.account.email: [ONE_REQUEST] for p in players}
    for message in mail.outbox:
        assert_clean_message(message)
        assert match.public_code in str(message.body)


def test_the_organizer_member_gets_no_notice(
    trial_event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _record(trial_event, member, players)
    assert member.email not in _subjects()


def test_a_trial_match_confirmed_before_the_notice_sends_nothing(
    trial_event: Event, member: User, players: list[Player]
) -> None:
    match = _record(trial_event, member, players)
    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)
    assert notices.send_trial_notice(match.pk) == 0
    assert mail.outbox == []


def test_a_trusted_match_still_gets_the_recorded_notice(
    players: list[Player], django_capture_on_commit_callbacks: Capture
) -> None:
    event = EventFactory.create(organizer=verified_organizer())
    account = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    with django_capture_on_commit_callbacks(execute=True):
        _record(event, account, players)
    assert _subjects() == {p.account.email: [RECORDED] for p in players}


def test_a_trial_upload_sends_each_player_one_request(
    trial_event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    a, b, c = (PlayerFactory.create() for _ in range(3))
    results_file = upload(member, trial_event, [row(a, b, 5), row(a, c, 7)])
    with django_capture_on_commit_callbacks(execute=True):
        process_results_file(results_file.pk)
    assert _subjects() == {
        a.account.email: [SEVERAL_REQUESTS],
        b.account.email: [ONE_REQUEST],
        c.account.email: [ONE_REQUEST],
    }
    for message in mail.outbox:
        assert_clean_message(message)


def test_a_correction_during_the_trial_asks_for_confirmation(
    players: list[Player], django_capture_on_commit_callbacks: Capture
) -> None:
    from apps.matches.workflow import edit_match

    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    account = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    match = _record(event, account, players)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=account,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 1), (11, 2)),
            played_on=WORKFLOW_PLAYED_ON,
        )
    assert _subjects() == {p.account.email: [ONE_REQUEST] for p in players}
