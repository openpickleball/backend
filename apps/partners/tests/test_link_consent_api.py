"""The Log in with OPEN consent API (issue #75).

``GET /api/v1/me/link-requests/{handle}`` shows the pending request to the
Account that started it; ``.../approve`` issues the authorization code and
``.../deny`` sends ``access_denied`` back, each once, through the browser
session with CSRF only. A player aged 13 to 17 approves like an adult
(ADR 0123). A player whose birth year and month were removed, one whose
Account is inactive, and an Account with no Player cannot approve.
Made-up data only.
"""

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_grant_model

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import APP, HeadlessSession
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerFactory
from apps.partners.linking import (
    LINK_NOT_ALLOWED_NO_PLAYER,
    LINK_NOT_ALLOWED_NOT_SHARED,
)
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.scopes import CONSENT_DESCRIPTIONS, Scope
from apps.partners.tests.factories import LINKING_REDIRECT_URI, linking_application
from apps.partners.tests.linking_flow import (
    ISSUER,
    STATE,
    approve,
    authorize_url,
    base,
    consent_handle,
    deny,
    link_request,
    query,
    signed_in,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

Grant = get_grant_model()


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


@pytest.fixture
def player() -> Player:
    player: Player = PlayerFactory.create()
    return player


@pytest.fixture
def account(player: Player) -> "_User":
    return player.account


@pytest.fixture
def client(account: "_User") -> Client:
    return signed_in(account)


def _start(client: Client, application: PartnerApplication, **params: str) -> str:
    return consent_handle(client.get(authorize_url(application, **params)))


# Reading the request


def test_the_request_shows_the_platform_and_the_scopes(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)

    response = link_request(client, handle)

    assert response.status_code == 200
    body = response.json()
    assert body["application"] == application.name
    assert body["owner"] == {"kind": "platform", "organizer": None, "name": None}
    assert body["scopes"] == [
        {
            "scope": "profile:read",
            "description": CONSENT_DESCRIPTIONS[Scope.PROFILE_READ],
        },
        {
            "scope": "ratings:read",
            "description": CONSENT_DESCRIPTIONS[Scope.RATINGS_READ],
        },
    ]
    assert body["expires_at"]
    assert "no-store" in response["Cache-Control"]


def test_the_request_names_an_owning_organizer(client: Client) -> None:
    organizer = OrganizerFactory.create()
    application = linking_application(organizer=organizer)
    handle = _start(client, application, scope="profile:read")

    body = link_request(client, handle).json()

    assert body["owner"] == {
        "kind": "organizer",
        "organizer": organizer.public_code,
        "name": organizer.name,
    }
    assert [item["scope"] for item in body["scopes"]] == ["profile:read"]


def test_another_accounts_request_is_not_found(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)
    other = signed_in(PlayerFactory.create().account)

    assert link_request(other, handle).status_code == 404
    assert approve(other, handle).status_code == 404
    assert deny(other, handle).status_code == 404
    assert LinkRequest.objects.count() == 1


@pytest.mark.parametrize("handle", ["a" * 43, "short", "a" * 42 + "!", "a" * 80])
def test_an_unknown_or_malformed_handle_is_not_found(
    client: Client, handle: str
) -> None:
    for response in (
        link_request(client, handle),
        approve(client, handle),
        deny(client, handle),
    ):
        assert response.status_code == 404
        assert response.json() == {
            "code": "not_found",
            "message": "Not found.",
            "errors": [],
        }


def test_an_expired_request_is_not_found(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)
    LinkRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    assert link_request(client, handle).status_code == 404
    assert approve(client, handle).status_code == 404
    assert deny(client, handle).status_code == 404
    assert not Grant.objects.exists()


# Approving


def test_approve_issues_one_code_and_returns_the_redirect(
    application: PartnerApplication, client: Client, account: "_User", player: Player
) -> None:
    handle = _start(client, application)

    response = approve(client, handle)

    assert response.status_code == 200, response.content
    redirect_to = response.json()["redirect_to"]
    assert base(redirect_to) == LINKING_REDIRECT_URI
    values = query(redirect_to)
    assert set(values) == {"code", "state", "iss"}
    assert values["state"] == [STATE]
    assert values["iss"] == [ISSUER]
    grant = Grant.objects.get()
    assert grant.code == values["code"][0]
    assert grant.user == account
    assert grant.application == application
    assert grant.scope == "profile:read ratings:read"
    assert grant.code_challenge_method == "S256"
    assert grant.redirect_uri == LINKING_REDIRECT_URI
    lifetime = (grant.expires - timezone.now()).total_seconds()
    assert 50 < lifetime <= 60
    assert not LinkRequest.objects.exists()
    event = AuditEvent.objects.get(action=AuditAction.OAUTH_LINK_AUTHORIZE)
    assert event.actor_user_id == account.pk
    assert event.target == player
    assert event.after == {
        "client_id": application.client_id,
        "scopes": ["profile:read", "ratings:read"],
        "consent": "given",
    }


def test_the_state_may_be_left_out(
    application: PartnerApplication, client: Client
) -> None:
    handle = consent_handle(client.get(authorize_url(application, state=None)))

    values = query(approve(client, handle).json()["redirect_to"])

    assert set(values) == {"code", "iss"}


def test_approve_works_once(application: PartnerApplication, client: Client) -> None:
    handle = _start(client, application)

    assert approve(client, handle).status_code == 200
    assert approve(client, handle).status_code == 404
    assert deny(client, handle).status_code == 404
    assert Grant.objects.count() == 1


def test_approve_needs_csrf(application: PartnerApplication, client: Client) -> None:
    handle = _start(client, application)

    response = client.post(
        f"/api/v1/me/link-requests/{handle}/approve",
        content_type="application/json",
    )

    assert response.status_code == 403
    assert LinkRequest.objects.count() == 1
    assert not Grant.objects.exists()


def test_deny_needs_csrf(application: PartnerApplication, client: Client) -> None:
    handle = _start(client, application)

    response = client.post(
        f"/api/v1/me/link-requests/{handle}/deny", content_type="application/json"
    )

    assert response.status_code == 403
    assert LinkRequest.objects.count() == 1


def test_a_signed_out_browser_gets_401(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)
    anonymous = Client()

    assert link_request(anonymous, handle).status_code == 401
    assert (
        anonymous.post(f"/api/v1/me/link-requests/{handle}/approve").status_code == 401
    )


def test_an_app_session_token_is_refused(
    application: PartnerApplication, client: Client, account: "_User"
) -> None:
    handle = _start(client, application)
    account.set_password("made-up-Passw0rd-for-tests")
    account.save()
    from allauth.account.models import EmailAddress

    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    session = HeadlessSession(APP)
    assert session.login(account.email).status_code == 200
    headers = {"X-Session-Token": session.token or ""}

    assert (
        Client().get(f"/api/v1/me/link-requests/{handle}", headers=headers).status_code
        == 401
    )
    assert (
        Client()
        .post(f"/api/v1/me/link-requests/{handle}/approve", headers=headers)
        .status_code
        == 401
    )
    assert LinkRequest.objects.count() == 1


def test_a_session_that_has_not_passed_two_factor_gets_mfa_required(
    application: PartnerApplication,
) -> None:
    account = PlayerFactory.create(account=UserFactory.create(mfa=True)).account
    handle = _start(signed_in(account), application)
    password_only = signed_in(account, mfa_passed=False)

    response = approve(password_only, handle)

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"
    assert not Grant.objects.exists()


# Criterion 8: who may link


def _refused(response: object, message: str) -> None:
    assert response.status_code == 403  # type: ignore[attr-defined]
    assert response.json() == {  # type: ignore[attr-defined]
        "code": "link_not_allowed",
        "message": message,
        "errors": [],
    }
    assert not Grant.objects.exists()
    assert not AuditEvent.objects.filter(
        action=AuditAction.OAUTH_LINK_AUTHORIZE
    ).exists()


def test_a_player_aged_13_to_17_approves_like_an_adult(
    application: PartnerApplication,
) -> None:
    minor = PlayerFactory.create(minor=True)
    client = signed_in(minor.account)
    handle = _start(client, application)

    response = approve(client, handle)

    assert response.status_code == 200, response.content
    assert set(query(response.json()["redirect_to"])) == {"code", "state", "iss"}
    assert Grant.objects.get().user == minor.account
    assert not LinkRequest.objects.exists()
    event = AuditEvent.objects.get(action=AuditAction.OAUTH_LINK_AUTHORIZE)
    assert event.target == minor


def test_a_player_whose_birth_data_was_removed_cannot_approve(
    application: PartnerApplication, client: Client, player: Player
) -> None:
    handle = _start(client, application)
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)

    _refused(approve(client, handle), LINK_NOT_ALLOWED_NOT_SHARED)
    assert LinkRequest.objects.count() == 1


def test_the_refusal_names_no_age() -> None:
    assert "18" not in LINK_NOT_ALLOWED_NOT_SHARED
    assert "age" not in LINK_NOT_ALLOWED_NOT_SHARED.lower().split()


def test_an_account_with_no_player_cannot_approve(
    application: PartnerApplication,
) -> None:
    client = signed_in(UserFactory.create())
    handle = _start(client, application)

    _refused(approve(client, handle), LINK_NOT_ALLOWED_NO_PLAYER)


def test_a_refused_player_can_still_deny_and_the_platform_sees_no_reason(
    application: PartnerApplication,
) -> None:
    removed = PlayerFactory.create()
    Player.objects.filter(pk=removed.pk).update(birth_year=None, birth_month=None)
    client = signed_in(removed.account)
    handle = _start(client, application)
    assert approve(client, handle).status_code == 403

    response = deny(client, handle)

    assert response.status_code == 200
    redirect_to = response.json()["redirect_to"]
    assert base(redirect_to) == LINKING_REDIRECT_URI
    assert query(redirect_to) == {
        "error": ["access_denied"],
        "state": [STATE],
        "iss": [ISSUER],
    }
    assert not LinkRequest.objects.exists()


# Denying


def test_deny_sends_access_denied_once(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)

    response = deny(client, handle)

    assert response.status_code == 200
    assert query(response.json()["redirect_to"]) == {
        "error": ["access_denied"],
        "state": [STATE],
        "iss": [ISSUER],
    }
    assert not LinkRequest.objects.exists()
    assert not Grant.objects.exists()
    assert not AuditEvent.objects.filter(
        action=AuditAction.OAUTH_LINK_AUTHORIZE
    ).exists()
    assert deny(client, handle).status_code == 404
    assert approve(client, handle).status_code == 404


# The application changed after authorize


def test_a_withdrawn_linking_approval_issues_no_code(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)
    application.linking_approved_at = None
    application.linking_approved_by = None
    application.save(update_fields=["linking_approved_at", "linking_approved_by"])

    response = approve(client, handle)

    assert response.status_code == 200
    values = query(response.json()["redirect_to"])
    assert "code" not in values
    assert values["error"] == ["unauthorized_client"]
    assert not Grant.objects.exists()
    assert not LinkRequest.objects.exists()


def test_a_removed_redirect_uri_is_never_redirected_to(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)
    application.redirect_uris = "https://partner.example.com/other"
    application.save()

    assert approve(client, handle).status_code == 404
    assert not Grant.objects.exists()
    assert not LinkRequest.objects.exists()


def test_a_removed_redirect_uri_is_not_denied_to_either(
    application: PartnerApplication, client: Client
) -> None:
    handle = _start(client, application)
    application.redirect_uris = "https://partner.example.com/other"
    application.save()

    assert deny(client, handle).status_code == 404
    assert not LinkRequest.objects.exists()
