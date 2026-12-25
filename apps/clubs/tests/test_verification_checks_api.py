"""Reading a request's domain token and asking for the checks again (#373).

``get_organizer_verification_request`` and
``check_organizer_verification_request`` act for an admin member with
MFA, like the other Organizer self-service operations: no MFA is 403
``mfa_required`` before any lookup, and a non-member, a match manager,
an unknown or malformed code, and an Organizer with no open request all
get one identical 404. Neither needs a recent step. The answer holds the
fixed publishing instructions, the check states, and the open request's
form (#470), never the listing results. A run is limited per Organizer, counted only
after the admin check. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.test import Client, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs import tasks
from apps.clubs.models import CheckState, MemberRole, Organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verification_request,
)
from apps.clubs.tests.network import FakeNetwork, page
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.auth import MFA_REQUIRED_MESSAGE
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

BASE = "/api/v1/organizer/organizers"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
TOKEN = "made-up-token-0123456789abcdefghijklmnopqrstu"
WEBSITE = "https://example.com/made-up-ladder"
LINK = "https://example.com/made-up-ladder/events"
NOW = 1_800_000_000.0
KEYS = {
    "organizer",
    "created_at",
    "domain_token",
    "dns_record_name",
    "well_known_path",
    "expected_value",
    "domain_check",
    "domain_checked_at",
    "listing_check",
    "listings_checked_at",
    # A moderator's open question (#394), null here.
    "question",
    # The open request's form and its website host (#470).
    "form",
    "has_website",
    "website_host",
}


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


def _get(client: Client, code: str) -> Any:
    return client.get(f"{BASE}/{code}/verification-request")


def _check(client: Client, code: str) -> Any:
    return client.post(f"{BASE}/{code}/verification-request/checks")


def _setup() -> tuple[Organizer, User]:
    request = verification_request(
        website=WEBSITE, event_links=[LINK], domain_token=TOKEN
    )
    return request.organizer, _admin_of(request.organizer)


def test_an_admin_reads_the_token_and_the_states() -> None:
    organizer, admin = _setup()

    response = _get(_client(admin), organizer.public_code)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == KEYS
    assert body["organizer"] == organizer.public_code
    assert body["domain_token"] == TOKEN
    assert body["dns_record_name"] == "_open-verification"
    assert body["well_known_path"] == "/.well-known/open-verification.txt"
    assert body["expected_value"] == f"open-verification={TOKEN}"
    assert body["domain_check"] == "not_run"
    assert body["listing_check"] == "not_run"
    assert body["domain_checked_at"] is None
    assert body["listings_checked_at"] is None
    assert body["form"]["website"] == WEBSITE
    assert body["form"]["event_links"] == [LINK]
    assert body["website_host"] == "example.com"
    assert "listing_results" not in json.dumps(body)


def test_the_answer_shows_stored_states_never_listing_results() -> None:
    organizer, admin = _setup()
    request = organizer.verification_requests.get()
    request.domain_check = CheckState.PASSED
    request.domain_checked_at = timezone.now()
    request.listing_check = CheckState.FAILED
    request.listings_checked_at = timezone.now()
    request.listing_results = [
        {
            "position": 1,
            "result": "failed",
            "reason": "redirect",
            "status": 301,
            "on_domain": True,
            "redirect_host": "listings.example.com",
        }
    ]
    request.save()

    body = _get(_client(admin), organizer.public_code).json()

    assert body["domain_check"] == "passed"
    assert body["listing_check"] == "failed"
    assert body["domain_checked_at"] is not None
    assert "listings.example.com" not in json.dumps(body)


def _refusals(actor: User, code: str) -> list[tuple[int, Any]]:
    client = _client(actor)
    return [
        (response.status_code, response.json())
        for response in (_get(client, code), _check(client, code))
    ]


def test_every_refusal_is_one_404_and_queues_nothing() -> None:
    organizer, _ = _setup()
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    no_request = OrganizerFactory.create()
    no_request_admin = _admin_of(no_request)
    closed = verification_request(closed_at=timezone.now())
    closed_admin = _admin_of(closed.organizer)
    expected = [(404, NOT_FOUND)] * 2

    with mock.patch.object(tasks.run_verification_checks, "delay") as delay:
        assert _refusals(_account(), organizer.public_code) == expected
        assert _refusals(manager, organizer.public_code) == expected
        assert _refusals(no_request_admin, no_request.public_code) == expected
        assert _refusals(closed_admin, closed.organizer.public_code) == expected
        assert (
            _refusals(no_request_admin, PublicCodePath(CodeType.ORGANIZER).example)
            == expected
        )
        assert _refusals(no_request_admin, "not-a-code") == expected
    delay.assert_not_called()


def test_an_admin_without_mfa_gets_mfa_required_first() -> None:
    organizer = verification_request().organizer
    admin = _admin_of(organizer, mfa=False)
    client = _client(admin)

    for response in (
        _get(client, organizer.public_code),
        _check(client, organizer.public_code),
        _get(client, PublicCodePath(CodeType.ORGANIZER).example),
    ):
        assert response.status_code == 403
        assert response.json() == {
            "code": "mfa_required",
            "message": MFA_REQUIRED_MESSAGE,
            "errors": [],
        }


def test_neither_needs_a_recent_step() -> None:
    organizer, admin = _setup()
    client = _client(admin, old_step=True)

    assert _get(client, organizer.public_code).status_code == 200
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        assert _check(client, organizer.public_code).status_code == 202


def test_asking_again_queues_the_checks_after_commit_and_answers_202(
    django_capture_on_commit_callbacks: Any,
) -> None:
    organizer, admin = _setup()
    request = organizer.verification_requests.get()

    with mock.patch.object(tasks.run_verification_checks, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            response = _check(_client(admin), organizer.public_code)
        delay.assert_not_called()
        for callback in callbacks:
            callback()

    assert response.status_code == 202
    assert set(response.json()) == KEYS
    delay.assert_called_once_with(request.pk)


def test_the_queued_run_stores_the_checks(
    verification_network: FakeNetwork, django_capture_on_commit_callbacks: Any
) -> None:
    organizer, admin = _setup()
    verification_network.records["_open-verification.example.com"] = [
        f"open-verification={TOKEN}"
    ]
    verification_network.pages[LINK] = page()

    with django_capture_on_commit_callbacks(execute=True):
        _check(_client(admin), organizer.public_code)

    body = _get(_client(admin), organizer.public_code).json()
    assert body["domain_check"] == "passed"
    assert body["listing_check"] == "passed"


@override_settings(API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR=5)
def test_past_the_hourly_limit_per_organizer_it_is_429(
    django_capture_on_commit_callbacks: Any,
) -> None:
    organizer, admin = _setup()
    other_admin = _admin_of(organizer)
    client = _client(admin)

    with (
        mock.patch.object(tasks.run_verification_checks, "delay") as delay,
        django_capture_on_commit_callbacks(execute=True),
    ):
        answers = [_check(client, organizer.public_code).status_code for _ in range(5)]
        refused = _check(_client(other_admin), organizer.public_code)

    assert answers == [202] * 5
    assert refused.status_code == 429
    assert refused.json() == THROTTLED
    assert refused["Retry-After"] == str(int(3600 - NOW % 3600))
    assert delay.call_count == 5
    # Reading is not limited by it.
    assert _get(client, organizer.public_code).status_code == 200


@override_settings(API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR=1)
def test_refused_callers_never_spend_the_limit() -> None:
    organizer, admin = _setup()
    outsider = _account()
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    no_mfa = _admin_of(organizer, mfa=False)

    with mock.patch.object(tasks.run_verification_checks, "delay"):
        for actor in (outsider, manager, no_mfa):
            for _ in range(3):
                assert _check(_client(actor), organizer.public_code).status_code in {
                    403,
                    404,
                }
        assert _check(_client(admin), organizer.public_code).status_code == 202
        assert _check(_client(admin), organizer.public_code).status_code == 429


@override_settings(API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR=1)
def test_the_limit_is_per_organizer() -> None:
    first, first_admin = _setup()
    second, second_admin = _setup()

    with mock.patch.object(tasks.run_verification_checks, "delay"):
        assert _check(_client(first_admin), first.public_code).status_code == 202
        assert _check(_client(second_admin), second.public_code).status_code == 202
        assert _check(_client(first_admin), first.public_code).status_code == 429


def test_the_operations_are_documented_without_row_ids() -> None:
    from config.api import api

    schema = api.get_openapi_schema()
    path = schema["paths"]["/api/v1/organizer/organizers/{code}/verification-request"]
    checks = schema["paths"][
        "/api/v1/organizer/organizers/{code}/verification-request/checks"
    ]

    assert path["get"]["operationId"] == "get_organizer_verification_request"
    assert checks["post"]["operationId"] == "check_organizer_verification_request"
    assert {200, 403, 404, 429} <= set(path["get"]["responses"])
    assert {202, 403, 404, 429} <= set(checks["post"]["responses"])
    assert "requestBody" not in checks["post"]
