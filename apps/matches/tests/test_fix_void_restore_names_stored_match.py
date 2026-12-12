"""A restore the rules refuse says the recorded match is at fault (#586).

``restored`` copies the voided match through today's validation. When that
refuses the copy (here the Event's dates moved since), the request body is
not wrong, so the issues are placed under ``match``, not under a body field
the request never had. Nothing is written, and the description gives the
two ways out. Made-up data only.
"""

from datetime import date

import pytest

from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.events.models import Event
from apps.matches.models import Match, MatchStatus, VoidDispute
from apps.matches.tests.test_organizer_event_matches import signed_in
from apps.matches.tests.void_dispute_builders import (
    REASON,
    event_match,
    member_of,
    organizer_void,
)
from apps.matches.workflow import dispute_void
from apps.players.models import Player
from config.api import api

pytestmark = pytest.mark.django_db


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def disputed(event: Event, players: list[Player], member: User) -> Match:
    """A disputed void whose Event's dates no longer hold the match's."""
    voided = organizer_void(event_match(event, players, member), member)
    dispute_void(voided, actor=players[0].account)
    Event.objects.filter(pk=event.pk).update(
        start_date=date(2026, 7, 1), end_date=date(2026, 7, 2)
    )
    return voided


def test_a_refused_restore_places_the_issue_on_the_recorded_match(
    disputed: Match, member: User
) -> None:
    matches, events = Match.objects.count(), AuditEvent.objects.count()

    response = signed_in(member).post(
        f"/api/v1/matches/{disputed.public_code}/void-dispute/resolve",
        {"outcome": "restored", "reason": REASON},
        content_type="application/json",
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert [(item["field"], item["code"]) for item in body["errors"]] == [
        ("match.played_on", "outside_event_dates")
    ]
    assert (Match.objects.count(), AuditEvent.objects.count()) == (matches, events)
    disputed.refresh_from_db()
    assert disputed.status == MatchStatus.VOIDED
    assert VoidDispute.objects.get(match=disputed).outcome == ""


def test_the_document_says_what_to_do_about_a_refused_restore() -> None:
    operation = api.get_openapi_schema()["paths"][
        "/api/v1/matches/{code}/void-dispute/resolve"
    ]["post"]

    text = " ".join(operation["description"].split())
    assert "422" in text
    assert "correct_disputed_void" in text
    refused = operation["responses"][422]
    assert "match" in refused["description"]
    schema = refused["content"]["application/json"]["schema"]
    assert schema["$ref"].endswith("/ErrorResponse")
