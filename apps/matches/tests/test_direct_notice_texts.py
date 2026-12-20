"""What players are told about a direct match names no app (#561, ADR 0128).

A match page shows the name of the app that sent a direct match. Notices
and emails never do, as they name no Organizer (ADR 0041), and a direct
match has no Organizer to report (ADR 0037), so nothing offers that. The
notices go through the real notice functions and the digest. A recorded
notice for an Event match is the control: the same search finds "report"
in it. Made-up data only.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.core import mail
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import notices
from apps.matches.models import Match, MatchFormat, MatchType
from apps.matches.services import record_match
from apps.matches.tests.digest import run_digests, run_hold_notices
from apps.matches.tests.factories import direct_application, mark_confirmed
from apps.matches.workflow import dispute_match
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]

PLAYED_ON = date(2026, 6, 1)
GAMES = ((11, 7),)
OTHER_GAMES = ((11, 5),)
# Two made-up words that no notice, name, or code can hold by chance.
APP_NAME = "Zanzibarro Quillfeather"


@pytest.fixture
def app() -> PartnerApplication:
    return direct_application(name=APP_NAME)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


def _record(players: list[Player], **kwargs: Any) -> Match:
    values: dict[str, Any] = {"games": GAMES, "played_on": PLAYED_ON}
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        **{**values, **kwargs},
    ).match


def _direct(app: PartnerApplication, players: list[Player], **kwargs: Any) -> Match:
    return _record(
        players, submitted_by_application=app, match_type=MatchType.LEAGUE, **kwargs
    )


def _sent() -> str:
    """Every part of every email sent so far, in lower case."""
    parts = []
    for message in mail.outbox:
        parts += [str(message.subject), str(message.body)]
        parts += [str(html) for html, _ in getattr(message, "alternatives", [])]
    return "\n".join(parts).lower()


def _names_the_app(text: str) -> bool:
    return any(word.lower() in text for word in APP_NAME.split())


def _notifications(account: User) -> str:
    client = Client()
    client.force_login(account)
    response = client.get("/api/v1/me/notifications")
    assert response.status_code == 200
    assert response.json()["items"]
    return response.content.decode().lower()


def test_a_dispute_notice_names_no_app_and_offers_no_report(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)
    dispute_match(match, actor=players[0].account)

    notices.send_dispute_notices(match.pk, "A")

    assert str(match.public_code).lower() in _sent()
    for text in (_sent(), _notifications(players[1].account)):
        assert not _names_the_app(text)
        assert "report" not in text


def test_a_hold_notice_names_no_app_and_offers_no_report(
    app: PartnerApplication,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    mark_confirmed(_record(players, submitted_by_user=players[0].account))
    with django_capture_on_commit_callbacks() as callbacks:
        match = _direct(app, players, games=OTHER_GAMES)

    run_hold_notices(callbacks)

    assert str(match.public_code).lower() in _sent()
    for text in (_sent(), _notifications(players[0].account)):
        assert not _names_the_app(text)
        assert "report" not in text


@pytest.mark.digest_waits
def test_a_digest_of_both_names_no_app_and_offers_no_report(
    app: PartnerApplication,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    mark_confirmed(_record(players, submitted_by_user=players[0].account))
    with django_capture_on_commit_callbacks() as callbacks:
        held = _direct(app, players, games=OTHER_GAMES)
    disputed = _direct(app, players, played_on=date(2026, 6, 2))
    dispute_match(disputed, actor=players[0].account)
    run_hold_notices(callbacks)
    notices.send_dispute_notices(disputed.pk, "A")
    assert mail.outbox == []

    run_digests()

    (digest,) = [
        message for message in mail.outbox if message.to == [players[1].account.email]
    ]
    body = str(digest.body)
    assert held.public_code in body
    assert disputed.public_code in body
    assert not _names_the_app(_sent())
    assert "report" not in _sent()


def test_the_same_search_finds_the_report_offer_of_an_event_match(
    players: list[Player],
) -> None:
    """The control: a notice with an Organizer behind it does offer it."""
    event = EventFactory.create(organizer=verified_organizer())
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    match = _record(players, submitted_by_user=member, event=event)

    notices.send_recorded_notice(match.pk)

    assert str(match.public_code).lower() in _sent()
    assert "report" in _sent()
