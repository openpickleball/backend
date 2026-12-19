"""A player who turned off the recorded match emails (issue #303, ADR 0041).

``Player.recorded_match_emails`` off stops the recorded match email only,
on every path that records a match for the player. The in-app
notification is still made at once, other players still get their email,
and every other match notice is still sent. Notices already waiting for
the digest (ADR 0127) are dropped once the player turns them off. Made-up
data only.
"""

import logging
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any
from unittest import mock

import pytest
from django.conf import settings
from django.core import mail

from apps.accounts.models import User
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import notices, tasks
from apps.matches.models import Match, MatchFormat, NoticeDigestEntry, NoticeKind
from apps.matches.results_files import process_results_file
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.digest import run_digests
from apps.matches.tests.results_file_builders import row, upload
from apps.matches.tests.test_fix_trial_release_notice import _setup as trial_matches
from apps.matches.tests.void_dispute_builders import (
    REASON,
    event_match,
    member_of,
    organizer_void,
)
from apps.matches.workflow import (
    dispute_match,
    dispute_void,
    edit_match,
    release_organizer_matches,
    release_submission_batch,
    restore_voided_match,
)
from apps.notifications import services as notification_services
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification
from apps.players.models import Player
from apps.players.services import update_profile
from apps.players.tests.factories import PlayerFactory

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

Capture = Callable[..., Any]
RECORDED = NoticeKind.MATCH_RECORDED
ONE = "A match you played in was recorded on OPEN"
DIGEST = "Updates on your matches on OPEN"
VOIDED = "A match you played in was voided on OPEN"
SETTINGS_URL = f"{settings.FRONTEND_URL}/settings"
TURN_OFF = "You can turn off recorded match emails in your settings:"
ALWAYS = "These notices are always sent"
OTHER_GAMES = ((11, 2), (11, 3))


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    # The CSV test calls processing directly.
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


@pytest.fixture
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


def _set(player: Player, *, on: bool) -> None:
    """Change the setting as the player does."""
    stored = Player.objects.select_related("account").get(pk=player.pk)
    update_profile(
        player=stored,
        actor=stored.account,
        changes={"recorded_match_emails": on},
    )


def _off(*players: Player) -> None:
    for player in players:
        _set(player, on=False)


def _waiting(kind: str = RECORDED) -> Counter[int]:
    """How many entries of ``kind`` wait for each Account."""
    return Counter(
        NoticeDigestEntry.objects.filter(kind=kind).values_list("account_id", flat=True)
    )


def _notified(kind: str = RECORDED) -> Counter[int]:
    return Counter(
        Notification.objects.filter(kind=kind).values_list("account_id", flat=True)
    )


def _each(players: list[Player], count: int = 1) -> Counter[int]:
    return Counter({player.account_id: count for player in players})


def _to(player: Player) -> list[Any]:
    return [m for m in mail.outbox if m.to == [player.account.email]]


def _texts(message: Any) -> tuple[str, str]:
    """The message's text and HTML bodies."""
    [(html, _)] = message.alternatives
    return str(message.body), str(html)


# No entry, but the notification, on every path


def test_a_single_submission_stores_no_entry_but_notifies(
    event: Event,
    member: User,
    players: list[Player],
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    _off(players[0], players[2])

    with django_capture_on_commit_callbacks(execute=True):
        event_match(event, players, member)

    assert _waiting() == _each([players[1], players[3]])
    assert _notified() == _each(players)
    # The notifications of the players with it off are pushed too.
    [call] = pushes.call_args_list
    assert sorted(call.args[0]) == sorted(
        Notification.objects.values_list("pk", flat=True)
    )

    run_digests()

    assert {m.to[0] for m in mail.outbox} == {
        players[1].account.email,
        players[3].account.email,
    }


def test_an_upload_stores_no_entry_but_notifies_once_per_match(
    event: Event,
    member: User,
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    me, *others = [PlayerFactory.create() for _ in range(4)]
    _off(me)
    results_file = upload(member, event, [row(me, other, 5) for other in others])

    with django_capture_on_commit_callbacks(execute=True):
        process_results_file(results_file.pk)

    assert _waiting() == _each(others)
    assert _notified() == _each([me], 3) + _each(others)
    [call] = pushes.call_args_list
    assert len(call.args[0]) == 6


@pytest.mark.parametrize("batched", [False, True])
def test_a_release_stores_no_entry_but_notifies(
    moderator: User,
    django_capture_on_commit_callbacks: Capture,
    *,
    batched: bool,
) -> None:
    organizer, players, batch = trial_matches(batched=batched)
    _off(players[0])

    with django_capture_on_commit_callbacks(execute=True):
        if batch is not None:
            release_submission_batch(batch, actor=moderator, reason=REASON)
        else:
            release_organizer_matches(
                organizer,
                recorded_since=date(2026, 1, 1),
                actor=moderator,
                reason=REASON,
            )

    assert _waiting() == _each(players[1:], 2)
    assert _notified() == _each(players, 2)


def test_a_correction_stores_no_entry_but_notifies(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = event_match(event, players, member)
    _off(players[0])

    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=member,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 5), (11, 6)),
            played_on=WORKFLOW_PLAYED_ON,
        )

    assert _waiting() == _each(players[1:])
    assert _notified() == _each(players)


def test_a_duplicate_that_confirms_a_report_stores_no_entry_but_notifies(
    event: Event,
    member: User,
    pending: Match,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    _off(players[2])

    with django_capture_on_commit_callbacks(execute=True):
        assert event_match(event, players, member) == pending

    assert _waiting() == _each([*players[:2], players[3]])
    assert _notified() == _each(players)


def test_the_count_is_of_stored_notices(
    event: Event, member: User, players: list[Player]
) -> None:
    match = event_match(event, players, member)
    _off(players[0])

    assert notices.send_recorded_notice(match.pk) == 3


def test_an_inactive_account_still_gets_no_notification(
    event: Event, member: User, players: list[Player]
) -> None:
    match = event_match(event, players, member)
    _off(players[0])
    User.objects.filter(pk=players[0].account_id).update(is_active=False)

    notices.send_recorded_notice(match.pk)

    assert _waiting() == _each(players[1:])
    assert _notified() == _each(players[1:])


def test_a_failed_notification_stops_nobody_elses_notice(
    event: Event,
    member: User,
    players: list[Player],
    caplog: pytest.LogCaptureFixture,
) -> None:
    match = event_match(event, players, member)
    _off(players[0])
    real = notification_services.notify

    def fail_for_the_first(account: User, *args: Any, **kwargs: Any) -> list[int]:
        if account.pk == players[0].account_id:
            raise RuntimeError("made-up failure")
        return real(account, *args, **kwargs)

    with (
        mock.patch.object(
            notification_services, "notify", side_effect=fail_for_the_first
        ),
        caplog.at_level(logging.WARNING, logger="apps.matches.notices"),
    ):
        notices.send_recorded_notice(match.pk)

    assert _waiting() == _each(players[1:])
    assert _notified() == _each(players[1:])
    assert "RuntimeError" in caplog.text
    assert "made-up failure" not in caplog.text


# Every other notice, whatever the setting


def _hold(event: Event, member: User, players: list[Player]) -> str:
    """Two self-reports that may be one match, so both are held."""
    for games in (WORKFLOW_GAMES, OTHER_GAMES):
        record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=games,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=players[0].account,
        )
    return NoticeKind.MATCH_HELD


def _trial(event: Event, member: User, players: list[Player]) -> str:
    trial_event = EventFactory.create(organizer=verified_organizer(trial=True))
    OrganizerMemberFactory.create(organizer=trial_event.organizer, account=member)
    event_match(trial_event, players, member)
    return NoticeKind.MATCH_CONFIRMATION_REQUESTED


def _dispute(event: Event, member: User, players: list[Player]) -> str:
    dispute_match(event_match(event, players, member), actor=players[0].account)
    return NoticeKind.MATCH_DISPUTED


def _void(event: Event, member: User, players: list[Player]) -> str:
    organizer_void(event_match(event, players, member), member)
    return NoticeKind.MATCH_VOIDED


def _void_dispute(event: Event, member: User, players: list[Player]) -> str:
    match = organizer_void(event_match(event, players, member), member)
    dispute_void(match, actor=players[0].account)
    return NoticeKind.MATCH_VOID_DISPUTED


@pytest.mark.parametrize("cause", [_hold, _trial, _dispute, _void, _void_dispute])
def test_every_other_notice_is_stored_and_sent(
    cause: Callable[[Event, User, list[Player]], str],
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    _off(*players)

    with django_capture_on_commit_callbacks(execute=True):
        kind = cause(event, member, players)

    told = _waiting(kind)
    assert set(told) & {player.account_id for player in players}
    assert _notified(kind) == told
    assert _waiting() == Counter()

    result = run_digests()

    # What the player did may have made an earlier notice stale, but every
    # recipient of this kind got their email.
    assert {m.to[0] for m in mail.outbox} >= set(
        User.objects.filter(pk__in=told).values_list("email", flat=True)
    )
    assert result.failed == 0


# Entries already waiting


def test_turning_it_off_drops_the_waiting_entries(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        event_match(event, players, member)
    assert _waiting() == _each(players)
    _off(players[0])

    result = run_digests()

    assert (result.sent, result.dropped_stale, result.dropped) == (3, 1, 1)
    assert _to(players[0]) == []
    assert [m.subject for m in _to(players[1])] == [ONE]
    assert not NoticeDigestEntry.objects.exists()


def test_turning_it_off_keeps_the_accounts_other_waiting_notices(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    others = [PlayerFactory.create() for _ in range(3)]
    with django_capture_on_commit_callbacks(execute=True):
        recorded = event_match(event, [players[0], *others], member)
        voided = organizer_void(event_match(event, players, member), member)
    _off(players[0])

    run_digests()

    # Only the void is left, so it goes as the void notice, not a digest.
    [message] = _to(players[0])
    assert message.subject == VOIDED
    assert voided.public_code in message.body
    assert recorded.public_code not in message.body
    assert not NoticeDigestEntry.objects.exists()


def test_turning_it_back_on_sends_what_still_waits_and_nothing_older(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    others = [PlayerFactory.create() for _ in range(3)]
    with django_capture_on_commit_callbacks(execute=True):
        before = event_match(event, players, member)
    _off(players[0])
    with django_capture_on_commit_callbacks(execute=True):
        while_off = event_match(event, [players[0], *others], member)
    _set(players[0], on=True)

    run_digests()

    [message] = _to(players[0])
    assert message.subject == ONE
    assert before.public_code in message.body
    assert while_off.public_code not in message.body


# A voided match that another match replaced


@pytest.mark.parametrize("on", [True, False])
def test_a_replaced_void_is_told_when_the_new_match_is_not(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
    *,
    on: bool,
) -> None:
    match = event_match(event, players, member)
    _set(players[0], on=on)
    with django_capture_on_commit_callbacks(execute=True):
        organizer_void(match, member)
        dispute_void(match, actor=players[1].account)
        new = restore_voided_match(match, actor=member, reason=REASON)

    run_digests()

    [message] = _to(players[0])
    if on:
        # The recorded notice of the new match tells them.
        assert message.subject == ONE
        assert new.public_code in message.body
    else:
        assert message.subject == VOIDED
        assert match.public_code in message.body
    assert [m.subject for m in _to(players[2])] == [ONE]


# The emails say where to turn it off


def test_the_recorded_notice_links_to_the_setting(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        event_match(event, players, member)
    run_digests()

    [message] = _to(players[0])
    text, html = _texts(message)
    assert message.subject == ONE
    assert f"{TURN_OFF} {SETTINGS_URL}\n" in text
    assert html.count(TURN_OFF) == 1
    assert f'<a href="{SETTINGS_URL}"' in html
    # The URL shows as text too.
    assert f">{SETTINGS_URL}</a>" in html
    for body in (text, html):
        assert ALWAYS not in body
    assert_clean_message(message)


def test_a_digest_links_to_the_setting_in_its_recorded_section(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    others = [PlayerFactory.create() for _ in range(3)]
    with django_capture_on_commit_callbacks(execute=True):
        event_match(event, [players[0], *others], member)
        organizer_void(event_match(event, players, member), member)
    run_digests()

    [message] = _to(players[0])
    text, html = _texts(message)
    assert message.subject == DIGEST
    assert f"{TURN_OFF} {SETTINGS_URL}\n" in text
    assert text.index("RECORDED MATCHES") < text.index(TURN_OFF)
    assert html.index("Recorded matches</p>") < html.index(TURN_OFF)
    assert f'<a href="{SETTINGS_URL}"' in html
    assert f">{SETTINGS_URL}</a>" in html
    for body in (text, html):
        assert body.count(TURN_OFF) == 1
    assert_clean_message(message)


def test_a_digest_with_no_recorded_section_does_not_name_the_setting(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        match = organizer_void(event_match(event, players, member), member)
        dispute_void(match, actor=players[1].account)
    run_digests()

    [message] = _to(players[0])
    assert message.subject == DIGEST
    for body in _texts(message):
        assert TURN_OFF not in body
        assert SETTINGS_URL not in body


def test_the_void_notice_still_says_it_is_always_sent(
    event: Event,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        organizer_void(event_match(event, players, member), member)
    run_digests()

    [message] = _to(players[0])
    assert message.subject == VOIDED
    for body in _texts(message):
        assert ALWAYS in body
        assert SETTINGS_URL not in body
