"""The signed-in Account's own Partner Applications at
/api/v1/me/partner-applications (#430).

Registration returns the client secret once, with no-store; the reads
never show it. The production access request needs MFA before any
lookup, and answers another Account's or an unknown ``client_id`` with
one 404. Made-up data only.
"""

import json
import logging
from typing import Any
from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.hashers import check_password
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, OrganizerMember
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.partners import registration
from apps.partners.approval import approve_application, suspend_application
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    ADDRESS_NOT_VERIFIED,
    ALREADY_HELD,
    LIMIT_MESSAGE,
    NARROWER_REQUEST,
    NO_SCOPE_SET,
    NOT_ORGANIZER_ADMIN,
    ORGANIZER_NOT_VERIFIED,
    ORGANIZER_UNKNOWN,
    SUSPENDED_MESSAGE,
)
from apps.partners.schemas import PartnerApplicationRegisterIn
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import PartnerApplicationFactory, reviewer
from apps.public_ids.codes import CodeType, generate
from config.auth import MFA_REQUIRED_MESSAGE
from config.conflicts import ConflictCode

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
SECRET_FIELDS = {"client_secret"}
HIDDEN_FIELDS = {
    "client_secret",
    "approved_by",
    "first_approved_at",
    "first_approved_by",
    "first_approved_scope_set",
}


def _account(*, mfa: bool = False, verified: bool = True) -> User:
    account: User = UserFactory.create(mfa=mfa)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=verified, primary=True
    )
    return account


def _send(account: User | None, method: str, path: str, body: object = None) -> Any:
    client = Client()
    if account is not None:
        client.force_login(account)
    kwargs: dict[str, Any] = {}
    if body is not None:
        kwargs = {"data": json.dumps(body), "content_type": "application/json"}
    return getattr(client, method)(f"{BASE}{path}", **kwargs)


def _body(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "name": "Made-up Partner App",
        "purpose": "Made-up purpose.",
        "requested_scope_set": "read_only",
        "security_contact_email": "security@example.org",
        "redirect_uris": ["https://partner.example.org/callback"],
        "sharing_rules_accepted": True,
    }
    body.update(changes)
    return body


def _register(account: User, **changes: object) -> Any:
    return _send(account, "post", "", _body(**changes))


def _errors(response: Any) -> list[tuple[str, str]]:
    return [(item["field"], item["message"]) for item in response.json()["errors"]]


# Registration.


def test_registration_returns_the_secret_once_with_no_store(
    caplog: pytest.LogCaptureFixture,
) -> None:
    account = _account()
    with caplog.at_level(logging.DEBUG):
        response = _register(account)

    assert response.status_code == 201
    assert "no-store" in response["Cache-Control"]
    data = response.json()
    secret = data["client_secret"]
    stored = PartnerApplication.objects.get(client_id=data["client_id"])
    assert stored.user_id == account.pk
    assert stored.client_secret != secret
    assert check_password(secret, stored.client_secret)
    assert data["approved"] is False
    assert data["is_sandbox"] is True
    assert data["organizer"] is None
    assert data["requested_scope_set"] == "read_only"
    assert data["scope_set"] == ""
    assert data["production_requested_at"] is None
    assert data["sharing_rules_accepted_at"] is not None
    assert data["redirect_uris"] == ["https://partner.example.org/callback"]
    assert not set(data) & (HIDDEN_FIELDS - SECRET_FIELDS)
    assert secret not in caplog.text


def test_the_reads_never_show_the_secret() -> None:
    account = _account()
    secret = _register(account).json()["client_secret"]
    client_id = PartnerApplication.objects.get(user=account).client_id

    listed = _send(account, "get", "")
    one = _send(account, "get", f"/{client_id}")

    assert listed.status_code == 200
    assert one.status_code == 200
    for text in (listed.content.decode(), one.content.decode()):
        assert secret not in text
    for item in [*listed.json()["items"], one.json()]:
        assert not set(item) & HIDDEN_FIELDS


def test_no_token_is_issued_to_a_new_application() -> None:
    account = _account()
    data = _register(account).json()

    response = Client().post(
        "/oauth/token/",
        {
            "grant_type": "client_credentials",
            "client_id": data["client_id"],
            "client_secret": data["client_secret"],
            "scope": "ratings:read",
        },
    )

    assert response.status_code == 400
    assert response.json()["error"] == "unauthorized_client"


def test_an_unverified_address_gets_403_and_nothing_is_written() -> None:
    response = _register(_account(verified=False))

    assert response.status_code == 403
    assert response.json()["message"] == ADDRESS_NOT_VERIFIED
    assert not PartnerApplication.objects.exists()


def test_a_held_account_gets_agreements_required() -> None:
    account: User = UserFactory.create(agreements=False)
    EmailAddress.objects.create(user=account, email=account.email, verified=True)

    response = _register(account)

    assert response.status_code == 403
    assert response.json()["code"] == "agreements_required"
    assert not PartnerApplication.objects.exists()


def test_signed_out_gets_401() -> None:
    assert _send(None, "post", "", _body()).status_code == 401
    assert _send(None, "get", "").status_code == 401


def test_a_sixth_application_gets_409() -> None:
    account = _account()
    for _ in range(5):
        assert _register(account).status_code == 201

    response = _register(account)

    assert response.status_code == 409
    assert response.json()["code"] == "create_limit"
    assert response.json()["message"] == LIMIT_MESSAGE
    assert PartnerApplication.objects.filter(user=account).count() == 5


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"name": "  "}, "name"),
        ({"name": "x" * 256}, "name"),
        ({"name": "bad\x07name"}, "name"),
        ({"purpose": ""}, "purpose"),
        ({"purpose": "x" * 1001}, "purpose"),
        ({"requested_scope_set": ""}, "requested_scope_set"),
        ({"requested_scope_set": "everything"}, "requested_scope_set"),
        ({"security_contact_email": "not-an-address"}, "security_contact_email"),
        ({"redirect_uris": ["http://partner.example.org/cb"]}, "redirect_uris"),
        ({"redirect_uris": ["https://partner.example.org/cb#x"]}, "redirect_uris"),
        ({"redirect_uris": "https://partner.example.org/cb"}, "redirect_uris"),
        (
            {"redirect_uris": [f"https://p.example.org/{n}" for n in range(11)]},
            "redirect_uris",
        ),
        ({"sharing_rules_accepted": False}, "sharing_rules_accepted"),
        ({"sharing_rules_accepted": "true"}, "sharing_rules_accepted"),
        ({"client_secret": "made-up"}, "client_secret"),
    ],
)
def test_a_bad_field_gets_422_without_its_value(
    changes: dict[str, object], field: str
) -> None:
    response = _register(_account(), **changes)

    assert response.status_code == 422
    fields = [item["field"] for item in response.json()["errors"]]
    assert any(field in path for path in fields)
    for value in changes.values():
        if isinstance(value, str) and len(value) > 3:
            assert value not in response.content.decode()
    assert not PartnerApplication.objects.exists()


@pytest.mark.parametrize("value", ["everything", "", 70707])
def test_a_bad_scope_set_is_invalid_choice_on_both_operations(value: object) -> None:
    account = _account(mfa=True)
    client_id = _register(account).json()["client_id"]

    registered = _register(account, requested_scope_set=value)
    requested = _requested(account, client_id, {"requested_scope_set": value})

    for response in (registered, requested):
        assert response.status_code == 422
        (item,) = response.json()["errors"]
        assert item["field"] == "body.requested_scope_set"
        assert item["code"] == "invalid_choice"
        assert item["message"] == NO_SCOPE_SET
        if value:
            assert str(value) not in response.content.decode()


def test_the_sharing_rules_say_when_age_and_division_are_shared() -> None:
    text = " ".join((PartnerApplicationRegisterIn.__doc__ or "").split())

    never, allowed = text.split("partner sharing rules", 1)[1].split("It shares", 1)
    assert "gender division" not in never
    assert "birth year and month" in never
    assert "age and gender division only" in allowed
    assert "Log in with OPEN" in allowed


def test_the_sharing_rules_must_be_given() -> None:
    body = _body()
    del body["sharing_rules_accepted"]

    response = _send(_account(), "post", "", body)

    assert response.status_code == 422


def test_a_verified_organizer_the_account_administers_owns_it() -> None:
    account = _account(mfa=True)
    organizer = verified_organizer()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )

    response = _register(account, organizer=organizer.public_code.lower())

    assert response.status_code == 201
    assert response.json()["organizer"] == organizer.public_code


@pytest.mark.parametrize("kind", ["malformed", "unknown", "not_member"])
def test_an_organizer_the_account_may_not_manage_gets_one_422(kind: str) -> None:
    account = _account(mfa=True)
    match kind:
        case "malformed":
            code = "not-a-code"
        case "unknown":
            code = generate(CodeType.ORGANIZER)
        case _:
            code = str(verified_organizer().public_code)

    response = _register(account, organizer=code)

    assert response.status_code == 422
    assert _errors(response) == [("body.organizer", ORGANIZER_UNKNOWN)]
    assert not PartnerApplication.objects.exists()


def test_an_unverified_organizer_gets_its_own_422() -> None:
    account = _account(mfa=True)
    organizer = OrganizerFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )

    response = _register(account, organizer=organizer.public_code)

    assert response.status_code == 422
    assert _errors(response) == [("body.organizer", ORGANIZER_NOT_VERIFIED)]


# Reads.


def test_the_list_is_newest_first_and_only_the_accounts_own() -> None:
    account = _account()
    first = _register(account).json()["client_id"]
    second = _register(account).json()["client_id"]
    PartnerApplicationFactory.create(user=UserFactory.create())

    data = _send(account, "get", "").json()

    assert data["count"] == 2
    assert [item["client_id"] for item in data["items"]] == [second, first]


def test_the_list_has_a_fixed_query_count() -> None:
    account = _account(mfa=True)
    organizer = verified_organizer()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    _register(account, organizer=organizer.public_code)
    client = Client()
    client.force_login(account)

    with CaptureQueriesContext(connection) as one:
        client.get(BASE)
    _register(account)
    _register(account, organizer=organizer.public_code)
    with CaptureQueriesContext(connection) as three:
        client.get(BASE)

    assert len(three) == len(one)


def test_another_accounts_application_is_404() -> None:
    other = PartnerApplicationFactory.create(user=UserFactory.create())

    response = _send(_account(), "get", f"/{other.client_id}")

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert _send(_account(), "get", "/made-up-unknown").json() == NOT_FOUND
    assert _send(_account(), "get", f"/{'x' * 200}").json() == NOT_FOUND


# The production access request.


def _requested(account: User, client_id: str, body: object | None = None) -> Any:
    return _send(
        account, "post", f"/{client_id}/production-request", body if body else {}
    )


def _request_events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_REQUEST))


def test_without_mfa_the_request_gets_403_before_any_lookup() -> None:
    account = _account()
    client_id = _register(account).json()["client_id"]
    other = PartnerApplicationFactory.create(user=UserFactory.create())

    answers = [
        _requested(account, client_id),
        _requested(account, other.client_id),
        _requested(account, "made-up-unknown"),
    ]

    for response in answers:
        assert response.status_code == 403
        assert response.json()["code"] == "mfa_required"
        assert response.json()["message"] == MFA_REQUIRED_MESSAGE
    assert (
        PartnerApplication.objects.get(client_id=client_id).production_requested_at
        is None
    )
    assert _request_events() == []


def test_with_mfa_the_request_opens_and_records_an_event() -> None:
    account = _account(mfa=True)
    client_id = _register(account).json()["client_id"]

    response = _requested(account, client_id)

    assert response.status_code == 200
    assert response.json()["production_requested_at"] is not None
    assert "client_secret" not in response.json()
    (event,) = _request_events()
    assert event.actor_user_id == account.pk
    assert _requested(account, client_id).status_code == 200
    assert len(_request_events()) == 1


def test_the_request_may_raise_the_scope_set() -> None:
    account = _account(mfa=True)
    client_id = _register(account).json()["client_id"]

    response = _requested(account, client_id, {"requested_scope_set": "submitter"})

    assert response.status_code == 200
    assert response.json()["requested_scope_set"] == ScopeSet.SUBMITTER


def test_results_only_may_be_registered_and_requested() -> None:
    account = _account(mfa=True)

    registered = _register(account, requested_scope_set="results_only")

    assert registered.status_code == 201
    assert registered.json()["requested_scope_set"] == "results_only"
    client_id = registered.json()["client_id"]
    requested = _requested(account, client_id, {"requested_scope_set": "results_only"})
    assert requested.status_code == 200
    assert requested.json()["requested_scope_set"] == "results_only"
    assert requested.json()["production_requested_at"] is not None


@pytest.mark.parametrize(
    ("stored", "asked"),
    [("read_only", "results_only"), ("results_only", "read_only")],
)
def test_a_sideways_request_gets_422(stored: str, asked: str) -> None:
    account = _account(mfa=True)
    client_id = _register(account, requested_scope_set=stored).json()["client_id"]

    response = _requested(account, client_id, {"requested_scope_set": asked})

    assert response.status_code == 422
    assert _errors(response) == [("body.requested_scope_set", NARROWER_REQUEST)]
    application = PartnerApplication.objects.get(client_id=client_id)
    assert application.requested_scope_set == stored
    assert application.production_requested_at is None
    assert _request_events() == []


def test_a_narrower_request_gets_422() -> None:
    account = _account(mfa=True)
    client_id = _register(account, requested_scope_set="submitter").json()["client_id"]

    response = _requested(account, client_id, {"requested_scope_set": "read_only"})

    assert response.status_code == 422
    assert _errors(response) == [("body.requested_scope_set", NARROWER_REQUEST)]


def test_an_unknown_or_other_client_id_gets_404() -> None:
    account = _account(mfa=True)
    other = PartnerApplicationFactory.create(user=UserFactory.create())

    for client_id in (other.client_id, "made-up-unknown", "x" * 200):
        response = _requested(account, client_id)
        assert response.status_code == 404
        assert response.json() == NOT_FOUND
    assert PartnerApplication.objects.get(pk=other.pk).production_requested_at is None


def test_a_revoked_application_gets_409() -> None:
    account = _account(mfa=True)
    client_id = _register(account).json()["client_id"]
    PartnerApplication.objects.filter(client_id=client_id).update(
        revoked_at="2026-12-01T00:00:00Z"
    )

    response = _requested(account, client_id)

    assert response.status_code == 409
    assert response.json()["code"] == "application_revoked"


def test_an_unknown_body_key_gets_422() -> None:
    account = _account(mfa=True)
    client_id = _register(account).json()["client_id"]

    response = _requested(account, client_id, {"purpose": "changed"})

    assert response.status_code == 422
    assert PartnerApplication.objects.get(client_id=client_id).purpose == (
        "Made-up purpose."
    )


def _approved_read_only(account: User) -> str:
    client_id = str(_register(account).json()["client_id"])
    assert _requested(account, client_id).status_code == 200
    application = PartnerApplication.objects.get(client_id=client_id)
    application.organizer = verified_organizer()
    application.save(update_fields=["organizer"])
    OrganizerMemberFactory.create(
        organizer=application.organizer, account=account, role=MemberRole.ADMIN
    )
    approve_application(
        application,
        actor=reviewer(),
        scope_set=ScopeSet.READ_ONLY,
        reason="Made-up review reason.",
    )
    return client_id


def test_an_application_already_holding_the_set_gets_409() -> None:
    account = _account(mfa=True)
    client_id = _approved_read_only(account)

    response = _requested(account, client_id)

    assert response.status_code == 409
    assert response.json()["code"] == "scope_set_held"
    assert response.json()["message"] == ALREADY_HELD


def test_a_suspended_application_gets_409() -> None:
    account = _account(mfa=True)
    client_id = _approved_read_only(account)
    suspend_application(
        PartnerApplication.objects.get(client_id=client_id),
        actor=reviewer(),
        reason="Made-up review reason.",
    )

    response = _requested(account, client_id, {"requested_scope_set": "submitter"})

    assert response.status_code == 409
    assert response.json()["code"] == "application_suspended"
    assert response.json()["message"] == SUSPENDED_MESSAGE


def test_an_owner_no_longer_admin_of_its_organizer_gets_409() -> None:
    account = _account(mfa=True)
    organizer = verified_organizer()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    client_id = _register(account, organizer=organizer.public_code).json()["client_id"]
    OrganizerMember.objects.filter(organizer=organizer, account=account).delete()

    response = _requested(account, client_id)

    assert response.status_code == 409
    assert response.json()["code"] == "not_organizer_admin"
    assert response.json()["message"] == NOT_ORGANIZER_ADMIN


def test_an_organizer_changed_mid_request_is_organizer_changed() -> None:
    """The service refuses when the owning Organizer changed between its
    two reads (a race one request cannot cause), so the service is made
    to refuse here; the answer keeps its fixed text and gains the code."""
    account = _account(mfa=True)
    client_id = _register(account).json()["client_id"]
    refusal = registration.Conflict(
        ConflictCode.ORGANIZER_CHANGED, registration.ORGANIZER_CHANGED
    )

    with mock.patch.object(
        registration, "request_production_access", side_effect=refusal
    ):
        response = _requested(account, client_id)

    assert response.status_code == 409
    assert response.json() == {
        "code": "organizer_changed",
        "message": registration.ORGANIZER_CHANGED,
        "errors": [],
    }
