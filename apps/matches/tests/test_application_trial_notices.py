"""The notices of direct matches, in and out of the application's trial
(#557, ADR 0128, ADR 0041).

A trial match's players are asked to confirm it, as for an Organizer's
trial match. Out of the trial a direct match counts at once, so its
players get the recorded match notice: they may dispute it, but it names
no app, claims no organizer, and offers no report of one (a direct match
has none). Each player gets one notice of each kind per match, whichever
path sends it. Made-up data only.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.core import mail
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.matches import notices
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    NoticeDigestEntry,
    SubmissionBatch,
)
from apps.matches.services import record_match
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import confirm_match, edit_match
from apps.notifications.models import Notification
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
# Two made-up words that no notice, name, or code can hold by chance.
APP_NAME = "Zanzibarro Quillfeather"
REQUEST = "A match is waiting for your confirmation on OPEN"
REQUESTS = "Matches waiting for your confirmation on OPEN"
RECORDED = "A match you played in was recorded on OPEN"
SEVERAL_RECORDED = "Matches you played in were recorded on OPEN"


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


def _record(players: list[Player], day: int = 1, **kwargs: Any) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=((11, 7),),
        played_on=date(2026, 6, day),
        **kwargs,
    ).match


def _direct(
    application: PartnerApplication, players: list[Player], day: int = 1, **kwargs: Any
) -> Match:
    return _record(
        players,
        day,
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        **kwargs,
    )


def _subjects() -> dict[str, list[str]]:
    sent: dict[str, list[str]] = {}
    for message in mail.outbox:
        assert_clean_message(message)
        [to] = message.to
        sent.setdefault(to, []).append(str(message.subject))
    return sent


def _sent() -> str:
    """Every part of every email sent so far, in lower case."""
    parts = []
    for message in mail.outbox:
        parts += [str(message.subject), str(message.body)]
        parts += [str(html) for html, _ in getattr(message, "alternatives", [])]
    return "\n".join(parts).lower()


def _names(application: PartnerApplication, text: str) -> bool:
    words = [*APP_NAME.lower().split(), application.client_id.lower()]
    return any(word in text.lower() for word in words)


def _notifications(account: User) -> list[str]:
    client = Client()
    client.force_login(account)
    response = client.get("/api/v1/me/notifications")
    assert response.status_code == 200
    assert "Zanzibarro" not in response.content.decode()
    return [item["kind"] for item in response.json()["items"]]


def test_a_trial_matchs_players_are_asked_to_confirm_it(
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    application = direct_application(name=APP_NAME)
    with django_capture_on_commit_callbacks(execute=True):
        match = _direct(application, players)

    assert _subjects() == {p.account.email: [REQUEST] for p in players}
    assert str(match.public_code).lower() in _sent()
    assert not _names(application, _sent())
    assert "organizer" not in _sent()
    assert not _names(application, caplog.text)
    for player in players:
        assert _notifications(player.account) == ["match_confirmation_requested"]


def test_a_trial_match_confirmed_before_the_notice_sends_nothing(
    players: list[Player],
) -> None:
    match = _direct(direct_application(), players)
    for player in players:
        confirm_match(match, actor=player.account)

    assert notices.send_trial_notice(match.pk) == 0
    assert mail.outbox == []


@pytest.mark.digest_waits
def test_a_waiting_request_is_dropped_once_the_players_team_confirmed(
    players: list[Player],
) -> None:
    match = _direct(direct_application(), players)
    assert notices.send_trial_notice(match.pk) == 2
    confirm_match(match, actor=players[0].account)

    run_digests()

    assert _subjects() == {players[1].account.email: [REQUEST]}
    assert not NoticeDigestEntry.objects.exists()


def test_a_match_out_of_the_trial_sends_the_recorded_notice(
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    application = direct_application(name=APP_NAME, trial=False)
    with django_capture_on_commit_callbacks(execute=True):
        match = _direct(application, players)

    assert _subjects() == {p.account.email: [RECORDED] for p in players}
    sent = _sent()
    assert str(match.public_code).lower() in sent
    assert "without your confirmation" in sent
    assert "dispute it from its page" in sent
    assert "organizer" not in sent
    assert "report" not in sent
    assert not _names(application, sent)
    assert not _names(application, caplog.text)
    for player in players:
        assert _notifications(player.account) == ["match_recorded"]


def test_a_confirmed_correction_sends_the_recorded_notice(
    players: list[Player], django_capture_on_commit_callbacks: Capture
) -> None:
    application = direct_application(trial=False)
    match = _direct(application, players)
    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=application,
            format=MatchFormat.SINGLES,
            team_a=players[:1],
            team_b=players[1:],
            games=((11, 2),),
            played_on=date(2026, 6, 1),
        )

    assert _subjects() == {p.account.email: [RECORDED] for p in players}


def test_a_trial_batch_sends_each_player_one_request(players: list[Player]) -> None:
    application = direct_application(name=APP_NAME)
    batch = SubmissionBatch.objects.create(submitted_by_application=application)
    other = PlayerFactory.create()
    _direct(application, players, 1, submission_batch=batch)
    _direct(application, [players[0], other], 2, submission_batch=batch)

    assert notices.send_batch_notices(batch.pk) == 3

    assert _subjects() == {
        players[0].account.email: [REQUESTS],
        players[1].account.email: [REQUEST],
        other.account.email: [REQUEST],
    }
    assert not _names(application, _sent())


def test_a_confirmed_batch_sends_each_player_one_recorded_notice(
    players: list[Player],
) -> None:
    application = direct_application(trial=False)
    batch = SubmissionBatch.objects.create(submitted_by_application=application)
    for day in (1, 2):
        _direct(application, players, day, submission_batch=batch)

    assert notices.send_batch_notices(batch.pk) == 2

    assert _subjects() == {p.account.email: [SEVERAL_RECORDED] for p in players}
    assert "organizer" not in _sent()


def test_a_released_batch_match_is_not_told_twice(players: list[Player]) -> None:
    """The batch's own task, running after a release, adds nothing: the
    release told the players (send_release_notices)."""
    application = direct_application()
    batch = SubmissionBatch.objects.create(submitted_by_application=application)
    match = _direct(application, players, submission_batch=batch)
    match.status = MatchStatus.CONFIRMED
    match.save(update_fields=["status"])

    assert notices.send_release_notices([match.pk]) == 2
    assert notices.send_batch_notices(batch.pk) == 0

    assert _subjects() == {p.account.email: [RECORDED] for p in players}
    assert "organizer" not in _sent()
    assert Notification.objects.count() == 2


def test_a_batch_with_both_kinds_of_match_speaks_for_both(
    event: Event, players: list[Player]
) -> None:
    """One email for an Event match and a direct match: it says an
    organizer may be reported only for a match an organizer recorded."""
    application = direct_application(name=APP_NAME, trial=False)
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    batch = SubmissionBatch.objects.create(submitted_by_application=application)
    _direct(application, players, 1, submission_batch=batch)
    _record(
        players,
        2,
        submitted_by_application=application,
        event=event,
        submission_batch=batch,
    )

    notices.send_batch_notices(batch.pk)

    assert _subjects() == {p.account.email: [SEVERAL_RECORDED] for p in players}
    sent = _sent()
    assert "an event organizer recorded matches" not in sent
    assert "if an event organizer recorded the match" in sent
    assert "report the organizer" in sent
    assert not _names(application, sent)


@pytest.mark.digest_waits
@pytest.mark.parametrize("with_event", [False, True])
def test_the_digests_recorded_section_claims_no_organizer_for_a_direct_match(
    with_event: bool, event: Event, players: list[Player]
) -> None:
    recorded = _direct(direct_application(name=APP_NAME, trial=False), players, 1)
    notices.send_recorded_notice(recorded.pk)
    if with_event:
        member = UserFactory.create()
        OrganizerMemberFactory.create(organizer=event.organizer, account=member)
        by_organizer = _record(players, 3, submitted_by_user=member, event=event)
        notices.send_recorded_notice(by_organizer.pk)
    # A second kind of notice, so the digest email is the one sent.
    waiting = _direct(direct_application(name=APP_NAME), players, 2)
    notices.send_trial_notice(waiting.pk)

    run_digests()

    assert _subjects() == {
        p.account.email: ["Updates on your matches on OPEN"] for p in players
    }
    for message in mail.outbox:
        body = str(message.body)
        assert str(recorded.public_code) in body
        assert str(waiting.public_code) in body
        section = body[body.index("RECORDED MATCHES") :]
        section = section[: section.index(str(recorded.public_code))]
        assert "organizer" not in section.lower()
        assert "without your confirmation" in section
    assert "zanzibarro" not in _sent()
