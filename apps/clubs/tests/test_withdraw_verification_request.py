"""Withdrawing an open verification request (#687, ADR 0064 as amended).

``withdraw_verification_request`` closes the Organizer's open request for
any admin member, with one close event naming the rule ``withdrawn``, and
keeps the row. ``NotFound`` for anyone else and when no request is open,
recording nothing. It changes nothing about verification, and a new
request can be sent afterwards.

``withdraw_organizer_verification_request`` (DELETE
``.../{code}/verification-request``) needs MFA, then a recent two-factor
step, before any lookup, and answers 204 or one 404.
``request_organizer_verification`` is limited per Organizer per day,
counted only for an admin whose request could be made. Made-up data
only.
"""

import json
import threading
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import services, tasks, verification_checks, verification_requests
from apps.clubs.models import (
    CheckState,
    EvidenceLevel,
    MemberRole,
    Organizer,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.self_service import (
    WITHDRAWN_REASON,
    NotFound,
    request_verification,
    withdraw_verification_request,
)
from apps.clubs.services import VerificationEvidenceRefused, verify_organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form,
    request_form_body,
    verification_request,
    verify,
)
from apps.clubs.tests.network import FakeNetwork
from apps.clubs.verification_questions import ask_question, close_stale_requests
from apps.clubs.verification_requests import (
    close_verification_request,
    withdrawn_before,
)
from apps.emails.models import QueuedEmail
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.auth import MFA_REQUIRED_MESSAGE, STEP_UP_MESSAGE
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

NOTE = "Made-up note about the weekly ladder."
PLATFORM = "Made-up Bracket App"
WEBSITE = "https://example.com/made-up-ladder"
LINK = "https://example.com/made-up-ladder/events"
QUESTION = "Made-up question: please add the made-up ladder's listing."
BASE = "/api/v1/organizer/organizers"
UNKNOWN = PublicCodePath(CodeType.ORGANIZER).example
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
NO_MFA = {"code": "mfa_required", "message": MFA_REQUIRED_MESSAGE, "errors": []}
STEP_UP = {
    "code": "reauthentication_required",
    "message": STEP_UP_MESSAGE,
    "errors": [],
}
NOW = 1_800_000_000.0
DAY = 24 * 60 * 60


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


def _admin_of(organizer: Organizer, *, mfa: bool = True, **fields: Any) -> User:
    account = _account(mfa=mfa)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=mfa, **fields
    )
    return account


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _open_request(**fields: Any) -> OrganizerVerificationRequest:
    return verification_request(
        website=WEBSITE, event_links=[LINK], note=NOTE, platform_name=PLATFORM, **fields
    )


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


def _delete(client: Client, code: str) -> Any:
    return client.delete(f"{BASE}/{code}/verification-request")


def _post(client: Client, code: str, **changes: Any) -> Any:
    return client.post(
        f"{BASE}/{code}/verification-request",
        data=json.dumps(request_form_body(**changes)),
        content_type="application/json",
    )


def _closes() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE
        ).order_by("pk")
    )


def _organizer_row(organizer: Organizer) -> dict[str, Any]:
    return dict(Organizer.objects.values().get(pk=organizer.pk))


def _request_row(request: OrganizerVerificationRequest) -> dict[str, Any]:
    return dict(OrganizerVerificationRequest.objects.values().get(pk=request.pk))


# The service


@pytest.mark.parametrize("question", [False, True])
def test_any_admin_withdraws_the_open_request_and_the_row_stays(question: bool) -> None:
    organizer = OrganizerFactory.create()
    sender, other_admin = _admin_of(organizer), _admin_of(organizer)
    request = request_verification(
        organizer.pk, actor=sender, form=request_form(note=NOTE, website=WEBSITE)
    )
    if question:
        ask_question(request, actor=_moderator(), note=QUESTION)
    organizer_before = _organizer_row(organizer)
    form_before = _request_row(request)
    events_before = AuditEvent.objects.count()

    withdraw_verification_request(organizer.pk, actor=other_admin)

    after = _request_row(request)
    assert after.pop("closed_at") is not None
    assert form_before.pop("closed_at") is None
    assert after == form_before
    assert _organizer_row(organizer) == organizer_before
    assert AuditEvent.objects.count() == events_before + 1


def test_a_withdrawal_records_one_close_event_without_the_form() -> None:
    request = _open_request(domain_token="made-up-token")
    admin = _admin_of(request.organizer)

    withdraw_verification_request(request.organizer_id, actor=admin)

    request.refresh_from_db()
    [event] = _closes()
    assert event.actor_user_id == admin.pk
    assert event.target_object_id == str(request.pk)
    assert event.before == {"closed_at": None}
    assert event.after is not None
    assert set(event.after) == {"closed_at", "rule"}
    assert event.after["rule"] == "withdrawn"
    assert event.reason == WITHDRAWN_REASON
    text = json.dumps([event.before, event.after, event.reason])
    for value in (NOTE, PLATFORM, "example.com", request.domain_token):
        assert value not in text


def test_a_new_request_after_a_withdrawal_has_a_new_token() -> None:
    request = _open_request(domain_token="made-up-token")
    admin = _admin_of(request.organizer)
    withdraw_verification_request(request.organizer_id, actor=admin)

    again = request_verification(request.organizer_id, actor=admin, form=request_form())

    assert again.pk != request.pk
    assert again.domain_token not in ("", "made-up-token")


def test_the_service_refuses_everyone_but_an_admin_in_force() -> None:
    request = _open_request()
    organizer = request.organizer
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    held = _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=1))
    no_mfa = _admin_of(organizer, mfa=False)
    inactive = _admin_of(organizer)
    User.objects.filter(pk=inactive.pk).update(is_active=False)
    other_admin = _admin_of(OrganizerFactory.create())

    for actor in (_account(), manager, held, no_mfa, inactive, other_admin, User()):
        with pytest.raises(NotFound):
            withdraw_verification_request(organizer.pk, actor=actor)

    request.refresh_from_db()
    assert request.closed_at is None
    assert _closes() == []


def _never_requested(organizer: Organizer, admin: User) -> None:
    OrganizerVerificationRequest.objects.filter(organizer=organizer).delete()


def _withdrawn(organizer: Organizer, admin: User) -> None:
    withdraw_verification_request(organizer.pk, actor=admin)


def _verified(organizer: Organizer, admin: User) -> None:
    verify(organizer)


def _moderator_closed(organizer: Organizer, admin: User) -> None:
    close_verification_request(
        organizer.verification_requests.get(),
        actor=_moderator(),
        reason="Made-up reason.",
    )


@pytest.mark.parametrize(
    "earlier", [_never_requested, _withdrawn, _verified, _moderator_closed]
)
def test_no_open_request_is_not_found_and_records_nothing(
    earlier: Callable[[Organizer, User], None],
) -> None:
    request = _open_request()
    admin = _admin_of(request.organizer)
    earlier(request.organizer, admin)
    events = AuditEvent.objects.count()

    with pytest.raises(NotFound):
        withdraw_verification_request(request.organizer_id, actor=admin)

    assert AuditEvent.objects.count() == events


def test_withdrawn_before_counts_earlier_withdrawals_of_the_same_organizer() -> None:
    first = _open_request()
    organizer = first.organizer
    admin = _admin_of(organizer)
    withdraw_verification_request(organizer.pk, actor=admin)
    second = verification_request(organizer)
    close_verification_request(second, actor=_moderator(), reason="Made-up reason.")
    third = verification_request(organizer)
    withdraw_verification_request(organizer.pk, actor=admin)
    fourth = verification_request(organizer)
    elsewhere = _open_request()
    withdraw_verification_request(
        elsewhere.organizer_id, actor=_admin_of(elsewhere.organizer)
    )

    counts = [withdrawn_before(r) for r in (first, second, third, fourth, elsewhere)]

    assert counts == [0, 1, 1, 2, 0]


# The tasks skip a withdrawn request


def test_the_daily_task_ignores_a_withdrawn_requests_question() -> None:
    request = _open_request()
    admin = _admin_of(request.organizer)
    ask_question(request, actor=_moderator(), note=QUESTION)
    OrganizerVerificationQuestion.objects.update(
        asked_at=timezone.now()
        - timedelta(days=settings.ORGANIZER_VERIFICATION_REQUEST_DAYS + 1)
    )
    withdraw_verification_request(request.organizer_id, actor=admin)
    emails = QueuedEmail.objects.count()

    assert close_stale_requests() == 0

    assert QueuedEmail.objects.count() == emails
    assert len(_closes()) == 1


def test_a_check_in_flight_writes_nothing_to_a_withdrawn_request(
    verification_network: FakeNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _open_request()
    admin = _admin_of(request.organizer)
    fetch = verification_network.fetch
    calls: list[str] = []

    def withdraw_then_fetch(url: str) -> Any:
        if not calls:
            withdraw_verification_request(request.organizer_id, actor=admin)
        calls.append(url)
        return fetch(url)

    monkeypatch.setattr(verification_checks, "_fetch", withdraw_then_fetch)

    assert tasks.run_verification_checks(request.pk) is False

    assert calls
    request.refresh_from_db()
    assert request.closed_at is not None
    assert request.domain_check == CheckState.NOT_RUN
    assert request.listing_check == CheckState.NOT_RUN
    assert request.listing_results == []
    assert not AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHECK
    ).exists()


# The operation


@pytest.mark.parametrize("question", [False, True])
def test_an_admin_withdraws_then_requests_again(question: bool) -> None:
    organizer = OrganizerFactory.create()
    sender, other_admin = _admin_of(organizer), _admin_of(organizer)
    code = organizer.public_code
    assert _post(_client(sender), code).status_code == 201
    request = organizer.verification_requests.get()
    if question:
        ask_question(request, actor=_moderator(), note=QUESTION)
    client = _client(other_admin)

    response = _delete(client, code)

    assert response.status_code == 204
    assert response.content == b""
    request.refresh_from_db()
    assert request.closed_at is not None
    assert client.get(f"{BASE}/{code}/verification-request").status_code == 404
    assert _post(client, code).status_code == 201
    again = organizer.verification_requests.get(closed_at__isnull=True)
    assert again.domain_token != request.domain_token
    assert client.get(f"{BASE}/{code}/verification-request").json()["question"] is None


def test_every_refused_withdrawal_is_one_404() -> None:
    request = _open_request()
    organizer = request.organizer
    code = organizer.public_code
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    held = _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=1))
    nothing_open = OrganizerFactory.create()
    admin_there = _admin_of(nothing_open)

    for actor, target in (
        (_account(), code),
        (manager, code),
        (held, code),
        (admin_there, code),
        (admin_there, nothing_open.public_code),
        (admin_there, UNKNOWN),
    ):
        response = _delete(_client(actor), target)
        assert response.status_code == 404, target
        assert response.json() == NOT_FOUND

    request.refresh_from_db()
    assert request.closed_at is None
    assert _closes() == []


def test_a_second_withdrawal_is_404() -> None:
    request = _open_request()
    client = _client(_admin_of(request.organizer))
    code = request.organizer.public_code

    assert _delete(client, code).status_code == 204
    again = _delete(client, code)

    assert again.status_code == 404
    assert again.json() == NOT_FOUND
    assert len(_closes()) == 1


def test_no_mfa_then_an_old_step_are_refused_before_any_lookup() -> None:
    request = _open_request()
    organizer = request.organizer
    no_mfa = _admin_of(organizer, mfa=False)
    admin = _admin_of(organizer)

    for code in (organizer.public_code, UNKNOWN):
        without = _delete(_client(no_mfa), code)
        assert (without.status_code, without.json()) == (403, NO_MFA)
        old = _delete(_client(admin, old_step=True), code)
        assert (old.status_code, old.json()) == (403, STEP_UP)

    request.refresh_from_db()
    assert request.closed_at is None
    assert _closes() == []


def test_the_operations_are_documented_without_row_ids() -> None:
    from config.api import api

    schema = api.get_openapi_schema()
    path = schema["paths"]["/api/v1/organizer/organizers/{code}/verification-request"]

    assert path["delete"]["operationId"] == "withdraw_organizer_verification_request"
    assert {int(status) for status in path["delete"]["responses"]} >= {
        204,
        401,
        403,
        404,
        429,
    }
    assert [p["name"] for p in path["delete"]["parameters"]] == ["code"]
    assert 429 in {int(status) for status in path["post"]["responses"]}


# The daily limit on new requests


@override_settings(API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY=2)
def test_past_the_daily_limit_a_request_is_429_and_creates_nothing() -> None:
    organizer = OrganizerFactory.create()
    admin, other_admin = _admin_of(organizer), _admin_of(organizer)
    code = organizer.public_code
    # Shared by the Organizer's admins.
    for client in (_client(admin), _client(other_admin)):
        assert _post(client, code).status_code == 201
        assert _delete(client, code).status_code == 204
    events = AuditEvent.objects.count()

    refused = _post(_client(admin), code)

    assert refused.status_code == 429
    assert refused.json() == THROTTLED
    assert refused["Retry-After"] == str(int(DAY - NOW % DAY))
    assert organizer.verification_requests.count() == 2
    assert AuditEvent.objects.count() == events


@override_settings(API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY=1)
def test_the_daily_limit_is_per_organizer() -> None:
    first, second = OrganizerFactory.create(), OrganizerFactory.create()
    account = _admin_of(first)
    OrganizerMemberFactory.create(
        organizer=second, account=account, role=MemberRole.ADMIN
    )
    client = _client(account)

    assert _post(client, first.public_code).status_code == 201
    assert _post(client, second.public_code).status_code == 201
    assert _delete(client, first.public_code).status_code == 204
    assert _post(client, first.public_code).status_code == 429


@override_settings(API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY=1)
def test_refused_requests_never_spend_the_daily_limit() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)
    code = organizer.public_code
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    held = _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=1))
    no_mfa = _admin_of(organizer, mfa=False)
    no_club = {"clubs": [PublicCodePath(CodeType.CLUB).example]}
    open_request = verification_request(organizer)

    for _ in range(2):
        for actor in (_account(), manager, held):
            assert _post(_client(actor), code).status_code == 404
        assert _post(_client(no_mfa), code).status_code == 403
        assert _post(_client(admin, old_step=True), code).status_code == 403
        assert _post(_client(admin), code, **no_club).status_code == 422
        assert _post(_client(admin), code, event_links=[]).status_code == 422
        assert _post(_client(admin), code).json()["code"] == "request_open"
    assert _delete(_client(admin), code).status_code == 204

    assert _post(_client(admin), code).status_code == 201
    assert organizer.verification_requests.exclude(pk=open_request.pk).count() == 1


@override_settings(API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY=1)
def test_past_the_limit_every_other_refusal_stays_the_same() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)
    code = organizer.public_code
    assert _post(_client(admin), code).status_code == 201

    still_open = _post(_client(admin), code)
    assert (still_open.status_code, still_open.json()["code"]) == (409, "request_open")
    assert _post(_client(_account()), code).status_code == 404
    assert _post(_client(admin, old_step=True), code).status_code == 403
    no_club = _post(_client(admin), code, clubs=[PublicCodePath(CodeType.CLUB).example])
    assert no_club.status_code == 422
    assert _delete(_client(admin), code).status_code == 204
    assert _post(_client(admin), code).status_code == 429

    verify(organizer)
    verified = _post(_client(admin), code)
    assert (verified.status_code, verified.json()["code"]) == (409, "already_verified")


# What moderators see


def _checklist_page(request: OrganizerVerificationRequest) -> str:
    response = _client(_moderator()).get(
        reverse("admin:clubs_organizerverificationrequest_change", args=[request.pk])
    )
    assert response.status_code == 200
    return response.content.decode()


def test_the_request_page_counts_the_organizers_earlier_withdrawals() -> None:
    first = _open_request()
    organizer = first.organizer
    admin = _admin_of(organizer)
    line = "Earlier requests this organizer withdrew: {}<"
    assert line.format(0) in _checklist_page(first)

    withdraw_verification_request(organizer.pk, actor=admin)
    second = verification_request(organizer)

    assert line.format(1) in _checklist_page(second)
    assert line.format(0) in _checklist_page(first)


def test_the_request_page_says_when_its_number_is_needed_to_verify() -> None:
    first = _open_request()
    organizer = first.organizer
    needed = "To verify, give this request number with the verify action: {}<"
    before = _checklist_page(first)
    assert "Request number:" in before
    assert needed.format(first.pk) not in before

    withdraw_verification_request(organizer.pk, actor=_admin_of(organizer))
    second = verification_request(organizer)

    assert needed.format(second.pk) in _checklist_page(second)
    # Closed, so nothing to verify, even after an earlier withdrawal.
    withdraw_verification_request(organizer.pk, actor=_admin_of(organizer))
    assert needed.format(second.pk) not in _checklist_page(second)


def test_a_withdrawal_is_not_a_refusal_for_repeat_applicants() -> None:
    request = _open_request()
    withdrawn = verification_request(website="https://example.com/other")
    refused = verification_request(website="https://example.com/refused")
    withdraw_verification_request(
        withdrawn.organizer_id, actor=_admin_of(withdrawn.organizer)
    )
    close_verification_request(refused, actor=_moderator(), reason="Made-up reason.")

    applicants = verification_checks.repeat_applicants(request, viewer=_moderator())

    assert [a.organizer for a in applicants] == [refused.organizer.public_code]


# Two closes at the same moment


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("rival", ["verify", "moderator_close", "withdraw"])
def test_a_withdrawal_racing_another_close_closes_once(
    monkeypatch: pytest.MonkeyPatch, rival: str
) -> None:
    """Real transactions on two connections. The audit table refuses the
    teardown's flush once it has a row, so the events are collected."""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        verification_requests, "record_event", lambda **event: recorded.append(event)
    )
    monkeypatch.setattr(services, "record_event", lambda **event: None)
    # The groups' rows do not survive another transactional test's flush.
    moderator = UserFactory.create(is_staff=True, is_superuser=True)
    request = _open_request()
    organizer = request.organizer
    admin, other_admin = _admin_of(organizer), _admin_of(organizer)

    def withdraw(actor: User) -> str:
        try:
            withdraw_verification_request(organizer.pk, actor=actor)
        except NotFound:
            return "refused"
        return "withdrawn"

    def rival_close() -> str:
        if rival == "withdraw":
            return withdraw(other_admin)
        if rival == "moderator_close":
            closed = close_verification_request(
                request, actor=moderator, reason="Made-up reason."
            )
            return "moderator" if closed else "refused"
        try:
            verify_organizer(
                Organizer.objects.get(pk=organizer.pk),
                actor=moderator,
                evidence_level=EvidenceLevel.BASIC,
            )
        except VerificationEvidenceRefused:
            return "refused"
        return "verified"

    barrier = threading.Barrier(2)
    results: list[str] = []

    def run(call: Callable[[], str]) -> None:
        try:
            barrier.wait(timeout=30)
            results.append(call())
        finally:
            connection.close()

    threads = [
        threading.Thread(target=run, args=(call,))
        for call in (lambda: withdraw(admin), rival_close)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == 2
    assert results.count("refused") == 1
    [winner] = [result for result in results if result != "refused"]
    assert [event["after"]["rule"] for event in recorded] == [winner]
    organizer.refresh_from_db()
    assert organizer.is_verified is (winner == "verified")
