"""Sign in with Google (#177, ADR 0151), through allauth's own OAuth 2
views, with a stand-in for Google's token endpoint. The rules every
provider shares are tested with the dummy provider (``test_social_*``);
these show that they hold for Google. Made-up data only.
"""

import base64
import hashlib
import json
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from allauth.socialaccount.providers.google.provider import GoogleProvider
from django.conf import settings as django_settings
from django.core import mail
from django.test import Client

from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import (
    ACCESS_TOKEN,
    CALLBACK_PATH,
    CLIENT_ID,
    CLIENT_SECRET,
    CODE,
    GOOGLE_SUB,
    FakeGoogle,
    come_back,
    google_login,
    google_settings,
    query_of,
    start,
    turn_google_on,
)
from apps.accounts.tests.headless import (
    BROWSER,
    PASSWORD,
    SIGNUP_DETAILS,
    SIGNUP_FULL_NAME,
    HeadlessSession,
    verify_from_last_mail,
)
from apps.accounts.tests.social import CALLBACK_URL, pending_flow
from apps.audit.models import AuditAction, AuditEvent
from apps.players.models import Player, SignupHold

pytestmark = pytest.mark.django_db

EMAIL = "google.player@example.org"
REDIRECT_URI = f"{django_settings.FRONTEND_URL}{CALLBACK_PATH}"


@pytest.fixture
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    return turn_google_on(settings, monkeypatch)


def _account(email: str = EMAIL) -> Any:
    account = UserFactory.create(email=email, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    return account


def _connected(email: str = EMAIL) -> Any:
    account = _account(email)
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    return account


def _signed_in_as(session: HeadlessSession) -> Any:
    response = session.get("auth/session")
    if response.status_code != 200:
        return None
    return response.json()["data"]["user"]["email"]


def _signup(session: HeadlessSession, email: str = EMAIL) -> Any:
    return session.post("auth/provider/signup", {"email": email, **SIGNUP_DETAILS})


def _pending(google: FakeGoogle, *, verified: bool = True) -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    response = google_login(session, google, email=EMAIL, email_verified=verified)
    assert response["Location"] == CALLBACK_URL
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    assert flow["provider"]["id"] == "google"
    return session


# The configuration and the redirect.


def _listed_providers() -> list[str]:
    data = Client().get(f"{BROWSER}/config").json()["data"]
    return [provider["id"] for provider in data["socialaccount"]["providers"]]


def test_google_is_not_listed_and_starts_no_login_when_off() -> None:
    session = HeadlessSession(BROWSER)

    response = session.client.post(
        f"{BROWSER}/auth/provider/redirect",
        {"provider": "google", "callback_url": CALLBACK_URL, "process": "login"},
        headers=session._headers(),
    )

    assert "google" not in _listed_providers()
    assert response.status_code == 302
    assert "accounts.google.com" not in response["Location"]
    assert query_of(response["Location"])["error"] == "unknown"


@pytest.mark.usefixtures("fake_google")
def test_google_is_listed_when_on() -> None:
    assert "google" in _listed_providers()


def _assert_only_open_parameters(location: str) -> None:
    query = query_of(location)
    assert location.partition("?")[0] == "https://accounts.google.com/o/oauth2/v2/auth"
    assert query.pop("state")
    assert len(query.pop("code_challenge")) == 43
    assert set(query.pop("scope").split(" ")) == {"openid", "email"}
    assert query == {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "access_type": "online",
        "code_challenge_method": "S256",
    }


@pytest.mark.usefixtures("fake_google")
@pytest.mark.parametrize(
    "query",
    ["", "?scope=profile&auth_params=access_type%3Doffline&action=reauthenticate"],
    ids=["plain", "with-parameters"],
)
@pytest.mark.parametrize("host", ["testserver", "localhost"])
def test_the_redirect_asks_google_for_the_address_only(host: str, query: str) -> None:
    session = HeadlessSession(BROWSER)

    response = session.client.post(
        f"{BROWSER}/auth/provider/redirect{query}",
        {"provider": "google", "callback_url": CALLBACK_URL, "process": "login"},
        headers={**session._headers(), "host": host},
    )

    assert response.status_code == 302
    _assert_only_open_parameters(response["Location"])


def test_the_token_request_proves_the_redirect(fake_google: FakeGoogle) -> None:
    session = HeadlessSession(BROWSER)
    sent = start(session)

    come_back(session, sent["state"])

    [request] = fake_google.received
    verifier = request.pop("code_verifier")
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    assert challenge == sent["code_challenge"]
    assert request == {
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
        "code": CODE,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    }


# Signup.


def test_a_new_player_signs_up_with_a_verified_address(
    fake_google: FakeGoogle,
) -> None:
    session = _pending(fake_google)
    mail.outbox.clear()

    response = _signup(session)

    assert response.status_code == 200, response.json()
    assert _signed_in_as(session) == EMAIL
    social = SocialAccount.objects.get()
    assert (social.provider, social.uid) == ("google", GOOGLE_SUB)
    account = social.user
    assert EmailAddress.objects.get(user=account).verified is True
    assert Player.objects.get(account=account).display_name == SIGNUP_FULL_NAME
    assert mail.outbox == []
    event = AuditEvent.objects.get(action=AuditAction.SOCIAL_SIGNUP)
    assert event.after == {"provider": "google"}


def test_an_unverified_address_is_verified_by_email_first(
    fake_google: FakeGoogle,
) -> None:
    session = _pending(fake_google, verified=False)

    response = _signup(session)

    assert response.status_code == 401
    assert not Player.objects.exists()
    assert EmailAddress.objects.get(email=EMAIL).verified is False

    verify_from_last_mail(session.client, BROWSER, **session._headers())

    assert EmailAddress.objects.get(email=EMAIL).verified is True
    assert Player.objects.get().display_name == SIGNUP_FULL_NAME


def test_nothing_else_google_sends_is_kept(fake_google: FakeGoogle) -> None:
    extra = {
        "name": "Provideria Profilename",
        "given_name": "Provideria",
        "family_name": "Profilename",
        "picture": "https://pictures.example.org/made-up-face",
        "phone_number": "+15555550123",
    }
    refresh_token = "made-up-refresh-token-6h1p"
    fake_google.answer = {"refresh_token": refresh_token}
    session = HeadlessSession(BROWSER)
    google_login(session, fake_google, email=EMAIL, email_verified=True, **extra)
    secrets = [*extra.values(), refresh_token, ACCESS_TOKEN]

    pending = json.dumps(dict(session.client.session.items()), default=str)
    assert _signup(session).status_code == 200
    signed_in = json.dumps(dict(session.client.session.items()), default=str)

    account = UserFactory._meta.model.objects.get(email=EMAIL)
    rows = [
        *UserFactory._meta.model.objects.filter(pk=account.pk).values(),
        *SocialAccount.objects.values(),
        *EmailAddress.objects.values(),
        *Player.objects.values(),
        *AuditEvent.objects.values("before", "after", "reason"),
    ]
    stored = json.dumps(rows, default=str)
    for text in (pending, signed_in, stored):
        assert not [value for value in secrets if value in text]
    assert SocialAccount.objects.get().extra_data == {}
    assert not SocialToken.objects.exists()


# Login and connect.


def test_a_connected_google_account_signs_in(fake_google: FakeGoogle) -> None:
    _connected()
    session = HeadlessSession(BROWSER)

    response = google_login(
        session, fake_google, email="changed.at.google@example.org", name="Provideria"
    )

    assert response["Location"] == CALLBACK_URL
    assert _signed_in_as(session) == EMAIL
    assert SocialAccount.objects.get().extra_data == {}
    assert EmailAddress.objects.get().email == EMAIL


def test_a_reauthenticated_player_connects_google(fake_google: FakeGoogle) -> None:
    account = _account()
    session = HeadlessSession(BROWSER)
    session.login(EMAIL)
    assert session.reauthenticate().status_code == 200

    response = google_login(session, fake_google, process="connect")

    assert response["Location"] == CALLBACK_URL
    social = SocialAccount.objects.get(user=account)
    assert (social.provider, social.uid) == ("google", GOOGLE_SUB)
    [listed] = session.get("account/providers").json()["data"]
    assert listed["uid"] == GOOGLE_SUB
    assert listed["display"] == "Google"
    event = AuditEvent.objects.get(action=AuditAction.SOCIAL_CONNECT)
    assert event.after == {"provider": "google"}


@pytest.mark.parametrize("verified", [True, False], ids=["verified", "unverified"])
def test_a_matching_address_never_signs_in_or_connects(
    fake_google: FakeGoogle, verified: bool
) -> None:
    account = _account()
    session = _pending(fake_google, verified=verified)
    assert _signed_in_as(session) is None
    mail.outbox.clear()

    response = _signup(session)

    # Email signup's answer to a taken address: the owner is mailed, and
    # nothing is written.
    assert response.status_code == 401
    flows = {flow["id"]: flow for flow in response.json()["data"]["flows"]}
    assert flows["verify_email"]["is_pending"] is True
    assert "email_taken" not in json.dumps(response.json())
    assert [message.to for message in mail.outbox] == [[EMAIL]]
    assert _signed_in_as(session) is None
    assert UserFactory._meta.model.objects.get() == account
    assert not SocialAccount.objects.exists()
    assert not SignupHold.objects.exists()
    assert not AgreementAcceptance.objects.exclude(account=account).exists()
    account.refresh_from_db()
    assert account.check_password(PASSWORD)


# Logins that fail.


def _assert_refused(session: HeadlessSession, response: Any, error: str) -> None:
    assert response.status_code == 302
    location = response["Location"]
    assert location.partition("?")[0] == CALLBACK_URL
    assert query_of(location) == {"error": error, "error_process": "login"}
    assert _signed_in_as(session) is None
    assert pending_flow(session) is None


def test_a_cancelled_sign_in_goes_back_to_the_web_app(fake_google: FakeGoogle) -> None:
    _connected()
    session = HeadlessSession(BROWSER)

    response = come_back(session, start(session)["state"], error="access_denied")

    _assert_refused(session, response, "cancelled")
    assert fake_google.received == []


def test_a_failed_token_exchange_signs_nobody_in(fake_google: FakeGoogle) -> None:
    _connected()
    session = HeadlessSession(BROWSER)
    fake_google.status = 400

    response = google_login(session, fake_google, email=EMAIL)

    _assert_refused(session, response, "unknown")


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-client.apps.example.org"},
        {"iss": "https://accounts.example.org"},
        {"exp": 1_700_000_000},
    ],
    ids=["audience", "issuer", "expired"],
)
def test_a_token_not_meant_for_open_signs_nobody_in(
    fake_google: FakeGoogle, claims: dict[str, Any]
) -> None:
    _connected()
    session = HeadlessSession(BROWSER)

    response = google_login(session, fake_google, email=EMAIL, **claims)

    _assert_refused(session, response, "unknown")


def test_another_sessions_state_signs_nobody_in(fake_google: FakeGoogle) -> None:
    _connected()
    state = start(HeadlessSession(BROWSER))["state"]
    other = HeadlessSession(BROWSER)

    response = come_back(other, state)

    page = f"{django_settings.FRONTEND_URL}/account/provider/callback"
    assert response["Location"].partition("?")[0] == page
    assert query_of(response["Location"])["error"] == "unknown"
    assert _signed_in_as(other) is None
    assert fake_google.received == []


@pytest.mark.usefixtures("fake_google")
@pytest.mark.parametrize("path", ["google/login/", "google/login/token/"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_allauths_other_google_pages_are_not_served(method: str, path: str) -> None:
    response = getattr(Client(), method)(f"/_allauth/accounts/{path}")

    assert response.status_code == 404


# Turned off, or moved to another client, while players use it
# (test_fix_provider_turned_off.py has the rest).


@pytest.mark.parametrize("change", ["off", "client-id"])
def test_a_pending_google_signup_ends_quietly(
    fake_google: FakeGoogle, settings: Any, change: str
) -> None:
    session = _pending(fake_google)
    settings.SOCIALACCOUNT_PROVIDERS = (
        {"dummy": {}} if change == "off" else google_settings("made-up-new-client")
    )

    status = session.get("auth/session")

    assert status.status_code == 401
    assert pending_flow(session) is None
    assert _signup(session).status_code == 409
    assert not UserFactory._meta.model.objects.exists()


def test_an_unlisted_providers_name_is_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(GoogleProvider, "name", "Made-up Name")
    _connected()
    session = HeadlessSession(BROWSER)
    session.login(EMAIL)

    [listed] = session.get("account/providers").json()["data"]

    assert listed["provider"] == {"id": "google", "name": "Made-up Name", "flows": []}
    assert listed["display"] == "Made-up Name"
