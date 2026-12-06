"""Answering a Moderator Question by updating the request (#394, ADR 0064
as amended).

``update_organizer_verification_request`` (PATCH
``.../{code}/verification-request``) takes the full structured form. It
acts for an admin member with MFA and a recent two-factor step (403
``mfa_required``, then 403 ``reauthentication_required``, before any
lookup), and only while the open request has an open question (409
otherwise). A non-member, a match manager, an unknown code, and an
Organizer with no open request get one 404. It counts the per Organizer
check limit after the admin check (429 past it, nothing written), answers
the question, records the changed field names only, resets the check
states when the website or the event links change, and queues the checks
after commit. ``get_organizer_verification_request`` shows the open
question's note to the admins. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import Client, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import tasks
from apps.clubs.models import (
    CheckState,
    ClubOrganizerGrant,
    MemberRole,
    Organizer,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.self_service import (
    Conflict,
    NotFound,
    update_verification_request,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form,
    request_form_body,
    verification_request,
)
from apps.clubs.verification_questions import ask_question
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.auth import MFA_REQUIRED_MESSAGE, STEP_UP_MESSAGE
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

BASE = "/api/v1/organizer/organizers"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
STEP_UP = {
    "code": "reauthentication_required",
    "message": STEP_UP_MESSAGE,
    "errors": [],
}
NOTE = "Made-up question: please add the made-up ladder's listing."
WEBSITE = "https://example.com/made-up-ladder"
LINK = "https://example.com/made-up-ladder/events"
NEW_LINK = "https://example.org/made-up-ladder/events"
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _pinned_throttles(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    cache.clear()
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))
    yield
    cache.clear()


def _account(*, mfa: bool = True) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _admin_of(organizer: Organizer, *, mfa: bool = True) -> User:
    account = _account(mfa=mfa)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=mfa
    )
    return account


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: User, *, old_step: bool = False) -> Client:
    client = Client()
    client.force_login(account)
    if old_step:
        session = client.session
        records = session[AUTHENTICATION_METHODS_SESSION_KEY]
        for record in records:
            record["at"] = record["at"] - 3600
        session[AUTHENTICATION_METHODS_SESSION_KEY] = records
        session.save()
    return client


def _passed(request: OrganizerVerificationRequest) -> None:
    OrganizerVerificationRequest.objects.filter(pk=request.pk).update(
        domain_check=CheckState.PASSED,
        domain_checked_at=timezone.now(),
        listing_check=CheckState.PASSED,
        listings_checked_at=timezone.now(),
        listing_results=[{"position": 1, "result": "passed"}],
    )


def _setup(
    *, question: bool = True
) -> tuple[OrganizerVerificationRequest, User, dict[str, Any]]:
    club = ClubFactory.create()
    request = verification_request(
        website=WEBSITE, event_links=[LINK], clubs=[club], note="Made-up note."
    )
    _passed(request)
    admin = _admin_of(request.organizer)
    if question:
        ask_question(request, actor=_moderator(), note=NOTE)
    body = request_form_body(
        website=WEBSITE,
        event_links=[LINK],
        clubs=[club.public_code],
        note="Made-up note.",
    )
    request.refresh_from_db()
    return request, admin, body


def _patch(client: Client, code: str, body: Any) -> Any:
    return client.patch(
        f"{BASE}/{code}/verification-request",
        data=json.dumps(body),
        content_type="application/json",
    )


def _events(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


# Reading the question


def test_the_admins_read_the_open_question() -> None:
    request, admin, _ = _setup()
    question = request.questions.get()

    body = (
        _client(admin)
        .get(f"{BASE}/{request.organizer.public_code}/verification-request")
        .json()
    )

    assert body["question"]["note"] == NOTE
    assert body["question"]["asked_at"] is not None
    answer_by = question.asked_at + timedelta(
        days=settings.ORGANIZER_VERIFICATION_REQUEST_DAYS
    )
    assert body["question"]["answer_by"].startswith(answer_by.date().isoformat())
    assert set(body["question"]) == {"note", "asked_at", "answer_by"}


def test_no_open_question_reads_as_null() -> None:
    request, admin, _ = _setup(question=False)

    body = (
        _client(admin)
        .get(f"{BASE}/{request.organizer.public_code}/verification-request")
        .json()
    )

    assert body["question"] is None


# Updating


def test_an_update_answers_the_question_and_records_field_names_only(
    django_capture_on_commit_callbacks: Any,
) -> None:
    request, admin, body = _setup()
    body["note"] = "Made-up changed note."
    body["matches_per_month"] = 61

    with mock.patch.object(tasks.run_verification_checks, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            response = _patch(_client(admin), request.organizer.public_code, body)
        delay.assert_not_called()
        for callback in callbacks:
            callback()

    assert response.status_code == 200, response.content
    assert response.json()["question"] is None
    delay.assert_called_once_with(request.pk)
    request.refresh_from_db()
    assert request.note == "Made-up changed note."
    assert request.matches_per_month == 61
    assert request.questions.get().answered_at is not None
    [event] = _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE)
    assert event.actor_user_id == admin.pk
    assert event.after == {
        "fields": ["matches_per_month", "note"],
        "question": "answered",
    }
    assert "Made-up changed note." not in json.dumps(event.after)
    # Neither changed: the check states stay.
    assert request.domain_check == CheckState.PASSED
    assert request.listing_check == CheckState.PASSED


def test_an_update_with_nothing_changed_still_answers() -> None:
    request, admin, body = _setup()

    with mock.patch.object(tasks.run_verification_checks, "delay"):
        response = _patch(_client(admin), request.organizer.public_code, body)

    assert response.status_code == 200, response.content
    assert request.questions.get().answered_at is not None
    [event] = _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE)
    assert event.after == {"fields": [], "question": "answered"}


@pytest.mark.parametrize(
    "change",
    [
        {"website": "https://example.net/made-up"},
        {"website": None},
        {"event_links": [NEW_LINK]},
    ],
)
def test_a_new_website_or_event_links_resets_the_check_states(
    change: dict[str, Any],
) -> None:
    request, admin, body = _setup()
    token = request.domain_token
    body.update(change)

    with mock.patch.object(tasks.run_verification_checks, "delay"):
        response = _patch(_client(admin), request.organizer.public_code, body)

    assert response.status_code == 200, response.content
    request.refresh_from_db()
    assert request.domain_check == CheckState.NOT_RUN
    assert request.listing_check == CheckState.NOT_RUN
    assert request.domain_checked_at is None
    assert request.listings_checked_at is None
    assert request.listing_results == []
    assert request.domain_token == token


def test_no_open_question_is_409_and_writes_nothing() -> None:
    request, admin, body = _setup(question=False)
    body["note"] = "Made-up changed note."

    response = _patch(_client(admin), request.organizer.public_code, body)

    assert response.status_code == 409
    assert response.json()["code"] == "no_open_question"
    request.refresh_from_db()
    assert request.note == "Made-up note."
    assert not _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE)


def test_an_answered_question_cannot_be_answered_twice() -> None:
    request, admin, body = _setup()
    client = _client(admin)
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        assert _patch(client, request.organizer.public_code, body).status_code == 200
        assert _patch(client, request.organizer.public_code, body).status_code == 409


def test_every_refusal_is_one_404_and_writes_nothing() -> None:
    request, _, body = _setup()
    manager = _account()
    OrganizerMemberFactory.create(organizer=request.organizer, account=manager)
    no_request = OrganizerFactory.create()
    no_request_admin = _admin_of(no_request)
    closed = verification_request(closed_at=timezone.now())
    closed_admin = _admin_of(closed.organizer)
    code = request.organizer.public_code

    with mock.patch.object(tasks.run_verification_checks, "delay") as delay:
        for actor, target in (
            (_account(), code),
            (manager, code),
            (no_request_admin, no_request.public_code),
            (closed_admin, closed.organizer.public_code),
            (no_request_admin, PublicCodePath(CodeType.ORGANIZER).example),
        ):
            response = _patch(_client(actor), target, body)
            assert response.status_code == 404, target
            assert response.json() == NOT_FOUND
    delay.assert_not_called()
    assert request.questions.get().is_open
    assert not _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE)


def test_no_mfa_then_an_old_step_are_refused_before_any_lookup() -> None:
    request, admin, body = _setup()
    no_mfa = _admin_of(request.organizer, mfa=False)
    unknown = PublicCodePath(CodeType.ORGANIZER).example

    for code in (request.organizer.public_code, unknown):
        refused = _patch(_client(no_mfa), code, body)
        assert refused.status_code == 403
        assert refused.json() == {
            "code": "mfa_required",
            "message": MFA_REQUIRED_MESSAGE,
            "errors": [],
        }
        old = _patch(_client(admin, old_step=True), code, body)
        assert old.status_code == 403
        assert old.json() == STEP_UP
    assert request.questions.get().is_open


def test_an_unknown_club_is_422_on_clubs() -> None:
    request, admin, body = _setup()
    body["clubs"] = [PublicCodePath(CodeType.CLUB).example]

    response = _patch(_client(admin), request.organizer.public_code, body)

    assert response.status_code == 422
    assert [(item["field"], item["message"]) for item in response.json()["errors"]] == [
        ("body.clubs", "Choose an existing club.")
    ]
    assert request.questions.get().is_open


def test_a_bad_form_is_422() -> None:
    request, admin, body = _setup()
    body["attests_honest_results"] = False

    response = _patch(_client(admin), request.organizer.public_code, body)

    assert response.status_code == 422
    assert request.questions.get().is_open


@override_settings(API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR=1)
def test_past_the_hourly_limit_it_is_429_and_nothing_changes() -> None:
    request, admin, body = _setup()
    client = _client(admin)
    code = request.organizer.public_code
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        assert (
            client.post(f"{BASE}/{code}/verification-request/checks").status_code == 202
        )
        body["note"] = "Made-up changed note."
        refused = _patch(client, code, body)

    assert refused.status_code == 429
    assert refused.json() == THROTTLED
    request.refresh_from_db()
    assert request.note == "Made-up note."
    assert request.questions.get().is_open


@override_settings(API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR=1)
def test_refused_callers_never_spend_the_limit() -> None:
    request, admin, body = _setup()
    code = request.organizer.public_code
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        for _ in range(3):
            assert _patch(_client(_account()), code, body).status_code == 404
        assert _patch(_client(admin), code, body).status_code == 200


def test_the_operation_is_documented_without_row_ids() -> None:
    from config.api import api

    schema = api.get_openapi_schema()
    path = schema["paths"]["/api/v1/organizer/organizers/{code}/verification-request"]

    assert path["patch"]["operationId"] == "update_organizer_verification_request"
    assert {200, 403, 404, 409, 422, 429} <= {
        int(s) for s in path["patch"]["responses"]
    }


# The service


def test_the_service_refuses_a_verified_organizer() -> None:
    request, admin, _ = _setup()
    Organizer.objects.filter(pk=request.organizer_id).update(
        verified_at=timezone.now(), verified_by=_moderator()
    )

    with pytest.raises(Conflict):
        update_verification_request(
            request.organizer_id,
            actor=admin,
            form=request_form(club_codes=tuple(request.club_codes)),
        )


def test_the_service_refuses_a_non_admin_before_locking_clubs() -> None:
    request, _, _ = _setup()

    with pytest.raises(NotFound):
        update_verification_request(
            request.organizer_id,
            actor=_account(),
            form=request_form(club_codes=tuple(request.club_codes)),
        )


def test_the_service_records_changed_club_codes() -> None:
    request, admin, _ = _setup()
    other = ClubFactory.create()
    ClubOrganizerGrant.objects.create(club=other, organizer=request.organizer)

    with mock.patch.object(tasks.run_verification_checks, "delay"):
        update_verification_request(
            request.organizer_id,
            actor=admin,
            form=request_form(
                website=WEBSITE,
                event_links=(LINK,),
                club_codes=(other.public_code,),
            ),
        )

    request.refresh_from_db()
    assert request.club_codes == [other.public_code]
    [event] = _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE)
    assert event.after == {"fields": ["club_codes", "note"], "question": "answered"}
    assert OrganizerVerificationQuestion.objects.get().answered_at is not None
