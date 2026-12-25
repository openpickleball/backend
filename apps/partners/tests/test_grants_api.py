"""The Organizer's Partner Applications and its grants, at
/api/v1/organizer/organizers/{code}/... (#231, ADR 0118).

Requests go through Django's test client and the full middleware. Made-up
data only.
"""

import secrets
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.mfa.models import Authenticator
from django.test import Client, override_settings
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match
from apps.partners.approval import revoke_application
from apps.partners.grants import ALREADY_GRANTED_MESSAGE, UNKNOWN_APPLICATION_MESSAGE
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
    reviewer,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()


def _base(organizer: Organizer | str) -> str:
    code = organizer if isinstance(organizer, str) else organizer.public_code
    return f"/api/v1/organizer/organizers/{code}"


def _member(organizer: Organizer, role: str = MemberRole.ADMIN, **kwargs: Any) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=role, **kwargs
    )
    return account


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _production(**kwargs: Any) -> PartnerApplication:
    application = approved_application(**kwargs)
    application.is_sandbox = False
    application.save(update_fields=["is_sandbox"])
    return application


def _list(client: Client, organizer: Organizer | str) -> "Response":
    return client.get(f"{_base(organizer)}/partner-applications")


def _grant(
    client: Client, organizer: Organizer | str, application: object
) -> "Response":
    return client.post(
        f"{_base(organizer)}/application-grants",
        {"application": application},
        content_type="application/json",
    )


def _remove(client: Client, organizer: Organizer | str, client_id: str) -> "Response":
    return client.delete(f"{_base(organizer)}/application-grants/{client_id}")


def _stale_step_up(client: Client, settings: Any) -> None:
    session = client.session
    records = session[AUTHENTICATION_METHODS_SESSION_KEY]
    for record in records:
        record["at"] -= settings.ORGANIZER_STEP_UP_SECONDS + 5
    session[AUTHENTICATION_METHODS_SESSION_KEY] = records
    session.save()


@pytest.fixture
def organizer() -> Organizer:
    return verified_organizer()


@pytest.fixture
def admin(organizer: Organizer) -> User:
    return _member(organizer)


# A1: the list.


def test_the_list_starts_empty_then_shows_the_grant_with_its_name(
    organizer: Organizer, admin: User
) -> None:
    client = _client(admin)
    application = _production()

    assert _list(client, organizer).json() == []
    created = _grant(client, organizer, application.client_id)
    assert created.status_code == 201
    listed = _list(client, organizer)

    assert listed.status_code == 200
    grant = OrganizerApplicationGrant.objects.get()
    expected = {
        "application": application.client_id,
        "name": application.name,
        "relation": "grant",
        "status": "active",
    }
    assert created.json() == listed.json()[0]
    assert len(listed.json()) == 1
    body = created.json()
    # The API gives milliseconds.
    granted_at = datetime.fromisoformat(body.pop("granted_at"))
    assert abs(granted_at - grant.created_at) < timedelta(milliseconds=1)
    assert body == expected


def test_a_match_manager_lists_owned_and_granted_applications(
    organizer: Organizer,
) -> None:
    owned = PartnerApplicationFactory.create(organizer=organizer)
    OrganizerApplicationGrantFactory.create(organizer=organizer)
    client = _client(_member(organizer, MemberRole.MATCH_MANAGER))

    response = _list(client, organizer)

    assert response.status_code == 200
    body = response.json()
    assert [item["relation"] for item in body] == ["owner", "grant"]
    assert body[0] == {
        "application": owned.client_id,
        "name": owned.name,
        "relation": "owner",
        "status": "pending",
        "granted_at": None,
    }


def test_an_unverified_organizers_member_lists() -> None:
    organizer = OrganizerFactory.create()
    PartnerApplicationFactory.create(organizer=organizer)

    response = _list(_client(_member(organizer)), organizer)

    assert response.status_code == 200
    assert len(response.json()) == 1


def test_a_non_member_and_a_held_member_get_the_unknown_404(
    organizer: Organizer,
) -> None:
    PartnerApplicationFactory.create(organizer=organizer)
    unknown = _list(_client(UserFactory.create(mfa=True)), generate(CodeType.ORGANIZER))
    outsider = _list(_client(UserFactory.create(mfa=True)), organizer)
    held = _list(
        _client(_member(organizer, hold_ends_at=timezone.now() + timedelta(hours=1))),
        organizer,
    )

    assert unknown.status_code == outsider.status_code == held.status_code == 404
    assert unknown.json() == outsider.json() == held.json()


def test_a_member_without_mfa_gets_mfa_required(organizer: Organizer) -> None:
    member = _member(organizer)
    Authenticator.objects.filter(user_id=member.pk).delete()

    response = _list(_client(member), organizer)

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"


# #517: each application's status, and nothing filtered out.


def _status_by_client_id(client: Client, organizer: Organizer) -> dict[str, str]:
    response = _list(client, organizer)
    assert response.status_code == 200
    return {item["application"]: item["status"] for item in response.json()}


@pytest.mark.parametrize(
    ("build", "status"),
    [
        (lambda: PartnerApplicationFactory.create(), "pending"),
        (lambda: _sandbox(), "pending"),
        (lambda: _production(), "active"),
        (lambda: _suspended(), "suspended"),
        (lambda: _revoked(), "revoked"),
    ],
    ids=["unapproved", "sandbox", "active", "suspended", "revoked"],
)
def test_each_owned_and_granted_application_shows_its_status(
    organizer: Organizer, admin: User, build: Any, status: str
) -> None:
    owned = build()
    owned.organizer = organizer
    owned.save(update_fields=["organizer"])
    granted = build()
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=granted)

    listed = _status_by_client_id(_client(admin), organizer)

    assert listed == {owned.client_id: status, granted.client_id: status}


def test_an_approved_sandbox_application_is_active_in_a_sandbox_deployment(
    organizer: Organizer, admin: User
) -> None:
    application = _sandbox()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )

    with override_settings(OPEN_SANDBOX=True):
        listed = _status_by_client_id(_client(admin), organizer)

    assert listed == {application.client_id: "active"}


def test_a_revoked_application_stays_listed_with_its_grant_until_removed(
    organizer: Organizer, admin: User
) -> None:
    application = _production()
    client = _client(admin)
    assert _grant(client, organizer, application.client_id).status_code == 201
    grant = OrganizerApplicationGrant.objects.get()
    revoke_application(application, actor=reviewer(), reason="Made-up reason.")

    body = _list(client, organizer).json()

    assert len(body) == 1
    granted_at = datetime.fromisoformat(body[0].pop("granted_at"))
    assert abs(granted_at - grant.created_at) < timedelta(milliseconds=1)
    assert body[0] == {
        "application": application.client_id,
        "name": application.name,
        "relation": "grant",
        "status": "revoked",
    }
    assert _remove(client, organizer, application.client_id).status_code == 204
    assert _list(client, organizer).json() == []


def test_the_list_holds_no_secret_or_owner_data_and_no_other_organizers_apps(
    organizer: Organizer, admin: User
) -> None:
    other = verified_organizer()
    owner: User = UserFactory.create()
    raw_secret = "made-up-raw-secret-" + secrets.token_hex(8)
    owned = PartnerApplicationFactory.create(
        organizer=organizer,
        user=owner,
        client_secret=raw_secret,
        purpose="Made-up purpose.",
        security_contact_email="contact@example.test",
    )
    granted = _suspended()
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=granted)
    PartnerApplicationFactory.create(organizer=other)
    OrganizerApplicationGrantFactory.create(organizer=other, application=_production())

    response = _list(_client(admin), organizer)

    body = response.json()
    assert {item["application"] for item in body} == {
        owned.client_id,
        granted.client_id,
    }
    for item in body:
        assert set(item) == {"application", "name", "relation", "status", "granted_at"}
    text = response.content.decode()
    assert raw_secret not in text
    for application in (owned, granted):
        assert application.client_secret not in text
    assert owner.email not in text
    assert "Made-up purpose." not in text
    assert "contact@example.test" not in text


# A2: a grant.


def test_an_admin_grants_and_records_the_event(
    organizer: Organizer, admin: User
) -> None:
    application = _production()

    response = _grant(_client(admin), organizer, application.client_id)

    assert response.status_code == 201
    event = AuditEvent.objects.get(action=AuditAction.ORGANIZER_APPLICATION_GRANT_ADD)
    assert event.actor_user == admin


def test_grant_and_remove_events_hold_no_identifying_value(
    organizer: Organizer, admin: User
) -> None:
    application = _production(name="Made-up Platform Name")
    client = _client(admin)

    assert _grant(client, organizer, application.client_id).status_code == 201
    assert _remove(client, organizer, application.client_id).status_code == 204

    events = AuditEvent.objects.filter(
        action__in=[
            AuditAction.ORGANIZER_APPLICATION_GRANT_ADD,
            AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE,
        ]
    ).order_by("id")
    assert [event.actor_user for event in events] == [admin, admin]
    for event in events:
        stored = f"{event.before} {event.after} {event.reason}"
        assert application.name not in stored
        assert organizer.name not in stored
        assert admin.email not in stored


def test_a_match_manager_gets_404_on_grant_and_remove(organizer: Organizer) -> None:
    application = _production()
    grant = OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=_production()
    )
    client = _client(_member(organizer, MemberRole.MATCH_MANAGER))

    assert _grant(client, organizer, application.client_id).status_code == 404
    assert _remove(client, organizer, grant.application.client_id).status_code == 404
    assert OrganizerApplicationGrant.objects.count() == 1


def test_an_unverified_organizers_admin_gets_404_on_grant() -> None:
    organizer = OrganizerFactory.create()

    response = _grant(_client(_member(organizer)), organizer, _production().client_id)

    assert response.status_code == 404
    assert not OrganizerApplicationGrant.objects.exists()


def test_grant_without_mfa_is_mfa_required_before_any_lookup(
    organizer: Organizer,
) -> None:
    member = _member(organizer)
    Authenticator.objects.filter(user_id=member.pk).delete()

    response = _grant(_client(member), generate(CodeType.ORGANIZER), "anything")

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"


def test_grant_and_remove_need_a_recent_step_up(
    organizer: Organizer, admin: User, settings: Any
) -> None:
    client = _client(admin)
    grant = OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=_production()
    )
    _stale_step_up(client, settings)

    granted = _grant(client, generate(CodeType.ORGANIZER), _production().client_id)
    removed = _remove(client, generate(CodeType.ORGANIZER), grant.application.client_id)

    for response in (granted, removed):
        assert response.status_code == 403
        assert response.json()["code"] == "reauthentication_required"
    assert OrganizerApplicationGrant.objects.count() == 1


def _suspended() -> PartnerApplication:
    application = _production()
    application.suspended_at = timezone.now()
    application.save(update_fields=["suspended_at"])
    return application


def _revoked() -> PartnerApplication:
    application = _production()
    revoke_application(application, actor=reviewer(), reason="Made-up reason.")
    return application


def _sandbox() -> PartnerApplication:
    """Approved, but still marked ``is_sandbox``, as ``sandbox_setup``
    leaves its application (or a row approved before #29)."""
    application = approved_application()
    application.is_sandbox = True
    application.save(update_fields=["is_sandbox"])
    return application


@pytest.mark.parametrize(
    "build",
    [
        lambda organizer: "made-up-unknown-client-id",
        lambda organizer: PartnerApplicationFactory.create().client_id,
        lambda organizer: _sandbox().client_id,
        lambda organizer: _suspended().client_id,
        lambda organizer: _revoked().client_id,
        lambda organizer: _production(user=organizer.verified_by).client_id,
        lambda organizer: "",
        lambda organizer: "x" * 256,
        lambda organizer: "bad\u0000id",
        lambda organizer: "bad​id",
        lambda organizer: 12,
        lambda organizer: None,
    ],
    ids=[
        "unknown",
        "unapproved",
        "sandbox",
        "suspended",
        "revoked",
        "verifier_owned",
        "empty",
        "too_long",
        "nul",
        "zero_width",
        "number",
        "null",
    ],
)
def test_every_refused_client_id_gets_the_same_422(
    organizer: Organizer, admin: User, build: Any
) -> None:
    value = build(organizer)

    response = _grant(_client(admin), organizer, value)

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": response.json()["message"],
        "errors": [
            {
                "field": "body.application",
                "code": "invalid",
                "message": UNKNOWN_APPLICATION_MESSAGE,
            }
        ],
    }
    if isinstance(value, str) and value:
        assert value not in response.content.decode()
    assert not OrganizerApplicationGrant.objects.exists()


@pytest.mark.parametrize("sandbox", [False, True])
def test_a_sandbox_application_gets_the_same_422_in_every_deployment(
    organizer: Organizer, admin: User, sandbox: bool
) -> None:
    application = _sandbox()

    with override_settings(OPEN_SANDBOX=sandbox):
        # In a sandbox deployment the row counts as approved (ADR 0114),
        # and the grant still refuses it.
        assert application.is_approved is sandbox
        response = _grant(_client(admin), organizer, application.client_id)

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {
            "field": "body.application",
            "code": "invalid",
            "message": UNKNOWN_APPLICATION_MESSAGE,
        }
    ]
    assert not OrganizerApplicationGrant.objects.exists()


def test_an_extra_key_is_refused(organizer: Organizer, admin: User) -> None:
    response = _client(admin).post(
        f"{_base(organizer)}/application-grants",
        {"application": _production().client_id, "organizer": "x"},
        content_type="application/json",
    )

    assert response.status_code == 422


@pytest.mark.parametrize("owned", [True, False])
def test_an_owned_or_granted_application_is_409(
    organizer: Organizer, admin: User, owned: bool
) -> None:
    if owned:
        application = _production(organizer=organizer)
    else:
        application = _production()
        OrganizerApplicationGrantFactory.create(
            organizer=organizer, application=application
        )

    response = _grant(_client(admin), organizer, application.client_id)

    assert response.status_code == 409
    assert response.json()["code"] == "already_granted"
    assert response.json()["message"] == ALREADY_GRANTED_MESSAGE


# A3: a removal.


def test_an_admin_removes_a_grant(organizer: Organizer, admin: User) -> None:
    grant = OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=_production()
    )

    response = _remove(_client(admin), organizer, grant.application.client_id)

    assert response.status_code == 204
    assert not OrganizerApplicationGrant.objects.exists()
    event = AuditEvent.objects.get(
        action=AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE
    )
    assert event.actor_user == admin


def test_an_unverified_organizers_admin_removes_a_grant() -> None:
    organizer = OrganizerFactory.create()
    grant = OrganizerApplicationGrantFactory.create(organizer=organizer)

    response = _remove(
        _client(_member(organizer)), organizer, grant.application.client_id
    )

    assert response.status_code == 204


def test_removing_an_owned_or_unknown_grant_is_404(
    organizer: Organizer, admin: User
) -> None:
    owned = PartnerApplicationFactory.create(organizer=organizer)
    client = _client(admin)

    assert _remove(client, organizer, owned.client_id).status_code == 404
    assert _remove(client, organizer, "made-up-unknown").status_code == 404


# A7: end to end through the partner API.


def _token(application: PartnerApplication) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope="matches:read matches:write",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def test_a_granted_application_submits_until_the_grant_is_removed(
    organizer: Organizer, admin: User
) -> None:
    event = EventFactory.create(organizer=organizer)
    players = [PlayerFactory.create(), PlayerFactory.create()]
    application = _production()
    headers = {"Authorization": f"Bearer {_token(application)}"}
    client = _client(admin)

    def submit(external_id: str) -> "Response":
        return Client().post(
            "/api/v1/partner/matches",
            {
                "external_id": external_id,
                "event": event.public_code,
                "played_on": date(2026, 6, 1).isoformat(),
                "format": "singles",
                "team_a": [{"code": players[0].public_code}],
                "team_b": [{"code": players[1].public_code}],
                "games": [{"team_a": 11, "team_b": 7 + int(external_id[-1])}],
            },
            content_type="application/json",
            headers=headers,
        )

    assert submit("made-up-0").status_code == 403
    assert _grant(client, organizer, application.client_id).status_code == 201
    submitted = submit("made-up-1")
    assert submitted.status_code == 201
    listed = Client().get("/api/v1/partner/organizers", headers=headers).json()
    assert [item["organizer"] for item in listed] == [organizer.public_code]

    assert _remove(client, organizer, application.client_id).status_code == 204

    refused = submit("made-up-2")
    assert refused.status_code == 403
    assert Client().get("/api/v1/partner/organizers", headers=headers).json() == []
    # The recorded match stays.
    assert Match.objects.filter(submitted_by_application=application).count() == 1
