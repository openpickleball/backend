"""``attests_no_players_under_13`` is accepted and ignored (#674, ADR 0064
as amended).

The verification request no longer asks an Organizer to attest that it
submits no results for players under 13. An app that still sends the key
keeps working: ``request_organizer_verification`` and
``update_organizer_verification_request`` take it with any value, or
without it, and it changes nothing, is stored nowhere, and is never
returned. The two other attestations must still be ``true``, and any other
unknown key is still refused. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import tasks
from apps.clubs.models import MemberRole, Organizer, OrganizerVerificationRequest
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verification_request,
)
from apps.clubs.verification_questions import ask_question
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

KEY = "attests_no_players_under_13"
OTHERS = ("attests_honest_results", "attests_void_and_unverify")
NOTE = "Made-up new note."
# ``...`` leaves the key out.
IGNORED = [
    pytest.param(..., id="absent"),
    pytest.param(True, id="true"),
    pytest.param(False, id="false"),
    pytest.param(None, id="null"),
    pytest.param("MARKER", id="text"),
    pytest.param(["MARKER", {"MARKER": 1}], id="list"),
]


@pytest.fixture(autouse=True)
def _no_checks() -> Iterator[None]:
    cache.clear()
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        yield
    cache.clear()


def _admin_client(organizer: Organizer) -> Client:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    client = Client()
    client.force_login(account)
    return client


def _asked() -> OrganizerVerificationRequest:
    """An open request with a moderator's open question."""
    request = verification_request(note="Made-up old note.")
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    ask_question(request, actor=moderator, note="Made-up question.")
    return request


def _body(**changes: Any) -> dict[str, Any]:
    """A valid form without the ignored key; a ``...`` value drops a key."""
    body: dict[str, Any] = {
        "website": "https://example.com/made-up-ladder",
        "event_links": ["https://example.com/made-up-ladder/events"],
        "events_per_month": 4,
        "matches_per_month": 60,
        "submission_method": "csv",
        "clubs": [],
        "note": NOTE,
        "attests_honest_results": True,
        "attests_void_and_unverify": True,
    }
    body.update(changes)
    return {name: value for name, value in body.items() if value is not ...}


def _send(client: Client, method: str, organizer: Organizer, body: object) -> Any:
    return getattr(client, method)(
        f"/api/v1/organizer/organizers/{organizer.public_code}/verification-request",
        data=json.dumps(body),
        content_type="application/json",
    )


def _error_fields(response: Any) -> list[str]:
    assert response.status_code == 422, response.content
    return [item["field"] for item in response.json()["errors"]]


@pytest.mark.parametrize("value", IGNORED)
def test_a_request_ignores_the_key(value: object) -> None:
    organizer = OrganizerFactory.create()
    client = _admin_client(organizer)

    response = _send(client, "post", organizer, _body(**{KEY: value}))

    assert response.status_code == 201, response.content
    assert set(response.json()) == {"organizer", "created_at"}
    request = OrganizerVerificationRequest.objects.get(organizer=organizer)
    assert request.attests_honest_results is True
    assert request.attests_void_and_unverify is True
    [event] = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE
    )
    assert event.after == {"organizer": organizer.public_code}


@pytest.mark.parametrize("value", IGNORED)
def test_an_update_ignores_the_key(value: object) -> None:
    request = _asked()
    client = _admin_client(request.organizer)
    body = _body(clubs=request.club_codes, **{KEY: value})

    response = _send(client, "patch", request.organizer, body)

    assert response.status_code == 200, response.content
    assert KEY not in response.json()["form"]
    assert "MARKER" not in response.content.decode()
    request.refresh_from_db()
    assert request.note == NOTE
    assert request.questions.get().answered_at is not None
    [event] = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE
    )
    assert event.after == {"fields": ["note"], "question": "answered"}


@pytest.mark.parametrize("name", OTHERS)
@pytest.mark.parametrize("value", [False, "true", 1, None, ...])
@pytest.mark.parametrize("method", ["post", "patch"])
def test_the_other_attestations_must_still_be_true(
    method: str, value: object, name: str
) -> None:
    organizer = OrganizerFactory.create() if method == "post" else _asked().organizer
    client = _admin_client(organizer)

    response = _send(client, method, organizer, _body(**{name: value, KEY: True}))

    assert _error_fields(response) == [f"body.{name}"]
    assert not OrganizerVerificationRequest.objects.filter(note=NOTE).exists()


@pytest.mark.parametrize("method", ["post", "patch"])
def test_another_unknown_key_is_still_refused(method: str) -> None:
    organizer = OrganizerFactory.create() if method == "post" else _asked().organizer
    client = _admin_client(organizer)

    response = _send(client, method, organizer, _body(attests_made_up=True))

    assert _error_fields(response) == ["body.attests_made_up"]
    assert not OrganizerVerificationRequest.objects.filter(note=NOTE).exists()


def test_the_document_marks_the_key_deprecated_and_optional() -> None:
    schemas = api.get_openapi_schema()["components"]["schemas"]

    sent = schemas["OrganizerVerificationRequestIn"]
    assert KEY not in sent["required"]
    assert set(OTHERS) <= set(sent["required"])
    assert sent["properties"][KEY]["deprecated"] is True
    assert "ignored" in sent["properties"][KEY]["description"].lower()
    # Any JSON value is accepted, so the document names no type.
    assert not {"type", "anyOf", "$ref"} & set(sent["properties"][KEY])
    assert KEY not in schemas["OrganizerVerificationFormOut"]["properties"]
