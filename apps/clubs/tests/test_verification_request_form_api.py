"""The open verification request's form, for its admins (#470).

``get_organizer_verification_request``,
``check_organizer_verification_request``, and
``update_organizer_verification_request`` answer the Organizer's admin
members with MFA with the open request's submitted form (``form``),
whether it names a website (``has_website``), and the host the domain
check uses (``website_host``). Field names match the request body, so the
app can send the form back unchanged. Never ``statement``,
``listing_results``, ``accepted_evidence_level``, the requesting Account,
or a row id. Every refused actor gets the same 403 or 404 as before, with
no form. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import tasks
from apps.clubs.models import MemberRole, Organizer, OrganizerVerificationRequest
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    verification_request,
)
from apps.clubs.verification_questions import ask_question
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.auth import MFA_REQUIRED_MESSAGE
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

BASE = "/api/v1/organizer/organizers"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
MFA_REQUIRED = {"code": "mfa_required", "message": MFA_REQUIRED_MESSAGE, "errors": []}
WEBSITE = "https://Example.com./made-up-ladder?page=1"
LINK = "https://example.com/made-up-ladder/events"
NOW = 1_800_000_000.0
FORM_KEYS = {
    "website",
    "event_links",
    "events_per_month",
    "matches_per_month",
    "submission_method",
    "platform_name",
    "clubs",
    "note",
    "attests_honest_results",
    "attests_no_players_under_13",
    "attests_void_and_unverify",
}
NEVER = ("statement", "listing_results", "accepted_evidence_level")


@pytest.fixture(autouse=True)
def _pinned_throttles(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    cache.clear()
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _no_checks() -> Iterator[None]:
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        yield


def _account(*, mfa: bool = True) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _admin_of(organizer: Organizer, *, mfa: bool = True, **fields: Any) -> User:
    account = _account(mfa=mfa)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=mfa, **fields
    )
    return account


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _get(client: Client, code: str) -> Any:
    return client.get(f"{BASE}/{code}/verification-request")


def _check(client: Client, code: str) -> Any:
    return client.post(f"{BASE}/{code}/verification-request/checks")


def _send(client: Client, method: str, code: str, body: dict[str, Any]) -> Any:
    return getattr(client, method)(
        f"{BASE}/{code}/verification-request",
        data=json.dumps(body),
        content_type="application/json",
    )


def _full_body(club_code: str) -> dict[str, Any]:
    return {
        "website": "https://example.com/made-up-ladder",
        "event_links": [LINK, "https://example.org/made-up-ladder/fall"],
        "events_per_month": 3,
        "matches_per_month": 45,
        "submission_method": "platform",
        "platform_name": "Made-up Bracket App",
        "clubs": [club_code],
        "note": "Made-up note.\nSecond line.",
        "attests_honest_results": True,
        "attests_no_players_under_13": True,
        "attests_void_and_unverify": True,
    }


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def test_the_form_round_trips_and_answers_the_question() -> None:
    organizer = OrganizerFactory.create()
    club = ClubFactory.create()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    admin = _admin_of(organizer)
    client = _client(admin)
    sent = _full_body(club.public_code)

    made = _send(client, "post", organizer.public_code, sent)
    assert made.status_code == 201, made.content
    assert set(made.json()) == {"organizer", "created_at"}

    body = _get(client, organizer.public_code).json()
    assert body["form"] == sent
    assert body["has_website"] is True
    assert body["website_host"] == "example.com"

    request = OrganizerVerificationRequest.objects.get(organizer=organizer)
    ask_question(request, actor=_moderator(), note="Made-up question.")
    answered = _send(client, "patch", organizer.public_code, body["form"])

    assert answered.status_code == 200, answered.content
    assert answered.json()["question"] is None
    assert answered.json()["form"] == sent
    request.refresh_from_db()
    assert request.questions.get().answered_at is not None


def test_the_check_operation_carries_the_form_too() -> None:
    request = verification_request(website=WEBSITE, event_links=[LINK])
    admin = _admin_of(request.organizer)

    response = _check(_client(admin), request.organizer.public_code)

    assert response.status_code == 202
    body = response.json()
    assert set(body["form"]) == FORM_KEYS
    assert body["form"]["clubs"] == request.club_codes


def test_the_website_host_is_the_domain_the_check_uses() -> None:
    request = verification_request(website=WEBSITE, event_links=[LINK])
    admin = _admin_of(request.organizer)

    body = _get(_client(admin), request.organizer.public_code).json()

    assert body["form"]["website"] == WEBSITE
    assert body["has_website"] is True
    assert body["website_host"] == "example.com"


def test_no_website_has_no_host() -> None:
    request = verification_request(website="", event_links=[LINK])
    admin = _admin_of(request.organizer)

    body = _get(_client(admin), request.organizer.public_code).json()

    assert body["form"]["website"] == ""
    assert body["has_website"] is False
    assert body["website_host"] is None


def test_an_ip_website_has_a_website_but_no_host() -> None:
    request = verification_request(website="https://192.0.2.10/", event_links=[LINK])
    admin = _admin_of(request.organizer)

    body = _get(_client(admin), request.organizer.public_code).json()

    assert body["has_website"] is True
    assert body["website_host"] is None


def test_the_answer_never_holds_moderator_or_check_detail() -> None:
    request = verification_request(
        website=WEBSITE,
        event_links=[LINK],
        statement="Made-up old statement text.",
        listing_results=[
            {"position": 1, "result": "failed", "redirect_host": "hidden.example"}
        ],
    )
    admin = _admin_of(request.organizer)

    body = _get(_client(admin), request.organizer.public_code).json()

    text = json.dumps(body)
    for key in NEVER:
        assert key not in text
    assert "Made-up old statement text." not in text
    assert "hidden.example" not in text
    assert admin.email not in text
    assert "id" not in body
    assert "id" not in body["form"]


def test_every_refused_actor_gets_the_same_answer_with_no_form() -> None:
    request = verification_request(website=WEBSITE, event_links=[LINK])
    organizer = request.organizer
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    held = _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=20))
    no_mfa = _admin_of(organizer, mfa=False)
    other = verification_request(website=WEBSITE, event_links=[LINK])
    other_admin = _admin_of(other.organizer)
    unknown = PublicCodePath(CodeType.ORGANIZER).example

    for actor, code, expected in (
        (_account(), organizer.public_code, (404, NOT_FOUND)),
        (manager, organizer.public_code, (404, NOT_FOUND)),
        (held, organizer.public_code, (404, NOT_FOUND)),
        (other_admin, organizer.public_code, (404, NOT_FOUND)),
        (other_admin, unknown, (404, NOT_FOUND)),
        (no_mfa, organizer.public_code, (403, MFA_REQUIRED)),
    ):
        client = _client(actor)
        for response in (_get(client, code), _check(client, code)):
            assert (response.status_code, response.json()) == expected
            assert WEBSITE not in response.content.decode()


def test_a_stored_method_outside_the_choices_reads_as_null() -> None:
    request = verification_request(website=WEBSITE, event_links=[LINK])
    # A raw write, as only a fixture or SQL could make.
    OrganizerVerificationRequest.objects.filter(pk=request.pk).update(
        submission_method="made_up_method"
    )
    admin = _admin_of(request.organizer)

    response = _get(_client(admin), request.organizer.public_code)

    assert response.status_code == 200
    assert response.json()["form"]["submission_method"] is None


def test_every_refused_actor_gets_the_same_update_answer_and_nothing_written() -> None:
    request = verification_request(website=WEBSITE, event_links=[LINK])
    organizer = request.organizer
    ask_question(request, actor=_moderator(), note="Made-up question.")
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    held = _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=20))
    no_mfa = _admin_of(organizer, mfa=False)
    other = verification_request(website=WEBSITE, event_links=[LINK])
    other_admin = _admin_of(other.organizer)
    unknown = PublicCodePath(CodeType.ORGANIZER).example
    body = {
        "website": "https://example.net/made-up-changed",
        "event_links": [LINK],
        "events_per_month": 9,
        "matches_per_month": 90,
        "submission_method": "csv",
        "clubs": request.club_codes,
        "note": "Made-up changed note.",
        "attests_honest_results": True,
        "attests_no_players_under_13": True,
        "attests_void_and_unverify": True,
    }

    for actor, code, expected in (
        (_account(), organizer.public_code, (404, NOT_FOUND)),
        (manager, organizer.public_code, (404, NOT_FOUND)),
        (held, organizer.public_code, (404, NOT_FOUND)),
        (other_admin, organizer.public_code, (404, NOT_FOUND)),
        (other_admin, unknown, (404, NOT_FOUND)),
        (no_mfa, organizer.public_code, (403, MFA_REQUIRED)),
    ):
        response = _send(_client(actor), "patch", code, body)
        assert (response.status_code, response.json()) == expected
        assert WEBSITE not in response.content.decode()

    request.refresh_from_db()
    assert request.website == WEBSITE
    assert request.events_per_month != 9
    assert request.questions.get().answered_at is None
    assert not AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE
    ).exists()
