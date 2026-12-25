"""Sign in with Facebook (#178, ADR 0151), through allauth's own OAuth 2
views, with a stand-in for the Graph API. The rules every provider shares
are tested with the dummy provider (``test_social_*``); these show that
they hold for Facebook, which never says that an address is verified.
Made-up data only.
"""

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.conf import settings as django_settings
from django.core import mail
from django.test import Client

from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.facebook import (
    ACCESS_TOKEN,
    APP_ID,
    APP_SECRET,
    AUTHORIZE_URL,
    CALLBACK_PATH,
    FACEBOOK_ID,
    PROFILE,
    TOKEN,
    FakeFacebook,
    come_back,
    facebook_login,
    start,
    turn_facebook_on,
)
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import CODE, query_of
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
from config.tests.test_settings import LOCAL_DEBUG, _run

pytestmark = pytest.mark.django_db

EMAIL = "facebook.player@example.org"
REDIRECT_URI = f"{django_settings.FRONTEND_URL}{CALLBACK_PATH}"


@pytest.fixture
def fake_facebook(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeFacebook:
    return turn_facebook_on(settings, monkeypatch)


def _account(email: str = EMAIL) -> Any:
    account = UserFactory.create(email=email, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    return account


def _connected(email: str = EMAIL) -> Any:
    account = _account(email)
    SocialAccount.objects.create(user=account, provider="facebook", uid=FACEBOOK_ID)
    return account


def _signed_in_as(session: HeadlessSession) -> Any:
    response = session.get("auth/session")
    if response.status_code != 200:
        return None
    return response.json()["data"]["user"]["email"]


def _signup(session: HeadlessSession, **email: str) -> Any:
    return session.post("auth/provider/signup", {**email, **SIGNUP_DETAILS})


def _pending(facebook: FakeFacebook, **profile: Any) -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    response = facebook_login(session, facebook, **profile)
    assert response["Location"] == CALLBACK_URL
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    assert flow["provider"]["id"] == "facebook"
    return session


def _assert_waits_for_the_emailed_link(response: Any) -> None:
    assert response.status_code == 401, response.json()
    flows = {flow["id"]: flow for flow in response.json()["data"]["flows"]}
    assert flows["verify_email"]["is_pending"] is True


# The configuration and the redirect.


def _listed_providers() -> list[str]:
    data = Client().get(f"{BROWSER}/config").json()["data"]
    return [provider["id"] for provider in data["socialaccount"]["providers"]]


def test_the_production_spec_does_not_turn_facebook_on() -> None:
    spec = Path(django_settings.BASE_DIR, ".do", "production.yaml").read_text()

    assert "FACEBOOK_" not in spec


def test_facebook_is_not_listed_and_starts_no_login_when_off() -> None:
    session = HeadlessSession(BROWSER)

    response = session.client.post(
        f"{BROWSER}/auth/provider/redirect",
        {"provider": "facebook", "callback_url": CALLBACK_URL, "process": "login"},
        headers=session._headers(),
    )

    assert "facebook" not in _listed_providers()
    assert response.status_code == 302
    assert "facebook.com" not in response["Location"]
    assert query_of(response["Location"])["error"] == "unknown"


@pytest.mark.usefixtures("fake_facebook")
def test_facebook_is_listed_when_on() -> None:
    assert "facebook" in _listed_providers()


@pytest.mark.usefixtures("fake_facebook")
@pytest.mark.parametrize(
    "query",
    ["", "?scope=user_friends&auth_params=display%3Dpopup&action=rerequest"],
    ids=["plain", "with-parameters"],
)
@pytest.mark.parametrize("host", ["testserver", "localhost"])
def test_the_redirect_asks_facebook_for_no_more_than_open_uses(
    host: str, query: str
) -> None:
    session = HeadlessSession(BROWSER)

    response = session.client.post(
        f"{BROWSER}/auth/provider/redirect{query}",
        {"provider": "facebook", "callback_url": CALLBACK_URL, "process": "login"},
        headers={**session._headers(), "host": host},
    )

    assert response.status_code == 302
    location = response["Location"]
    assert AUTHORIZE_URL.fullmatch(location.partition("?")[0]), location
    sent = query_of(location)
    assert sent.pop("state")
    assert sorted(sent.pop("scope").split(",")) == ["email", "public_profile"]
    assert sent == {
        "client_id": APP_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
    }


ASK_FACEBOOK = """
import json
import django
import requests
django.setup()
from django.test import RequestFactory
from allauth.socialaccount.models import SocialApp, SocialToken
from allauth.socialaccount.providers.facebook import flows
from allauth.socialaccount.providers.facebook.provider import FacebookProvider
from allauth.socialaccount.providers.facebook.views import FacebookOAuth2Adapter

urls = [FacebookOAuth2Adapter.authorize_url]


def request(self, method, url, **kwargs):
    urls.append(url)
    raise requests.ConnectionError


requests.Session.request = request
app = SocialApp(provider="facebook", client_id="made-up", secret="made-up")
asked = RequestFactory().get("/", headers={"host": "localhost"})
provider = FacebookProvider(asked, app=app)
client = FacebookOAuth2Adapter(asked).get_client(asked, app)
for call in (
    lambda: client.get_access_token("made-up"),
    lambda: flows.complete_login(asked, provider, SocialToken(token="made-up")),
):
    try:
        call()
    except requests.ConnectionError:
        pass
print(json.dumps(urls))
"""


def test_every_facebook_url_has_the_graph_version_open_set() -> None:
    result = _run(
        ["-c", ASK_FACEBOOK],
        {
            **LOCAL_DEBUG,
            "FACEBOOK_LOGIN_ENABLED": "true",
            "FACEBOOK_CLIENT_ID": "made-up-app-id",
            "FACEBOOK_SECRET": "made-up-app-secret",
        },
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        "https://www.facebook.com/v26.0/dialog/oauth",
        "https://graph.facebook.com/v26.0/oauth/access_token",
        "https://graph.facebook.com/v26.0/me",
    ]


@pytest.mark.usefixtures("fake_facebook")
@pytest.mark.parametrize("path", ["facebook/login/", "facebook/login/token/"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_allauths_other_facebook_pages_are_not_served(method: str, path: str) -> None:
    response = getattr(Client(), method)(f"/_allauth/accounts/{path}")

    assert response.status_code == 404


# What OPEN asks the Graph API.


def test_the_token_request_names_the_code_and_the_redirect(
    fake_facebook: FakeFacebook,
) -> None:
    _pending(fake_facebook, email=EMAIL)

    assert fake_facebook.params_of(TOKEN) == {
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
        "code": CODE,
        "client_id": APP_ID,
        "client_secret": APP_SECRET,
    }


def test_the_profile_request_asks_for_the_id_and_the_address_with_a_proof(
    fake_facebook: FakeFacebook,
) -> None:
    _pending(fake_facebook, email=EMAIL)

    assert fake_facebook.params_of(PROFILE) == {
        "fields": "id,email",
        "access_token": ACCESS_TOKEN,
        "appsecret_proof": hmac.new(
            APP_SECRET.encode(), ACCESS_TOKEN.encode(), hashlib.sha256
        ).hexdigest(),
    }


@pytest.mark.django_db(transaction=True)
def test_no_transaction_is_open_while_facebook_is_asked(
    fake_facebook: FakeFacebook,
) -> None:
    _pending(fake_facebook, email=EMAIL)

    assert [(asked.call, asked.in_transaction) for asked in fake_facebook.asked] == [
        (TOKEN, False),
        (PROFILE, False),
    ]


# Signup.


@pytest.mark.parametrize(
    "claims",
    [{}, {"verified": True, "email_verified": True}],
    ids=["plain", "says-verified"],
)
def test_a_new_players_address_is_always_verified_by_email_first(
    fake_facebook: FakeFacebook, claims: dict[str, Any]
) -> None:
    session = _pending(fake_facebook, email=EMAIL, **claims)
    mail.outbox.clear()

    _assert_waits_for_the_emailed_link(_signup(session, email=EMAIL))

    assert _signed_in_as(session) is None
    assert not Player.objects.exists()
    assert EmailAddress.objects.get().verified is False
    assert [message.to for message in mail.outbox] == [[EMAIL]]

    verify_from_last_mail(session.client, BROWSER, **session._headers())

    assert EmailAddress.objects.get().verified is True
    assert Player.objects.get().display_name == SIGNUP_FULL_NAME
    social = SocialAccount.objects.get()
    assert (social.provider, social.uid) == ("facebook", FACEBOOK_ID)
    event = AuditEvent.objects.get(action=AuditAction.SOCIAL_SIGNUP)
    assert event.after == {"provider": "facebook"}
    later = HeadlessSession(BROWSER)
    facebook_login(later, fake_facebook, email=EMAIL)
    assert _signed_in_as(later) == EMAIL


def test_a_facebook_login_before_the_emailed_link_signs_nobody_in(
    fake_facebook: FakeFacebook,
) -> None:
    _signup(_pending(fake_facebook, email=EMAIL), email=EMAIL)
    later = HeadlessSession(BROWSER)

    facebook_login(later, fake_facebook, email=EMAIL)

    assert _signed_in_as(later) is None
    assert not Player.objects.exists()


def test_nothing_else_facebook_sends_is_kept(fake_facebook: FakeFacebook) -> None:
    extra = {
        "name": "Provideria Profilename",
        "first_name": "Provideria",
        "last_name": "Profilename",
        "link": "https://profiles.example.org/made-up-person",
        "gender": "made-up-gender",
    }
    secrets = [*extra.values(), ACCESS_TOKEN]
    session = _pending(fake_facebook, email=EMAIL, **extra)

    pending = json.dumps(dict(session.client.session.items()), default=str)
    assert _signup(session, email=EMAIL).status_code == 401
    waiting = json.dumps(dict(session.client.session.items()), default=str)
    verify_from_last_mail(session.client, BROWSER, **session._headers())

    rows = [
        *UserFactory._meta.model.objects.values(),
        *SocialAccount.objects.values(),
        *EmailAddress.objects.values(),
        *Player.objects.values(),
        *AuditEvent.objects.values("before", "after", "reason"),
    ]
    stored = json.dumps(rows, default=str)
    assert FACEBOOK_ID in stored
    for text in (pending, waiting, stored):
        assert not [value for value in secrets if value in text]
    assert SocialAccount.objects.get().extra_data == {}
    assert not SocialToken.objects.exists()


def test_a_player_whose_facebook_has_no_address_types_one(
    fake_facebook: FakeFacebook,
) -> None:
    session = _pending(fake_facebook)
    shown = session.get("auth/provider/signup")
    assert shown.status_code == 200, shown.json()
    assert shown.json()["data"]["email"] == []

    _assert_waits_for_the_emailed_link(_signup(session, email=EMAIL))
    assert not Player.objects.exists()

    verify_from_last_mail(session.client, BROWSER, **session._headers())

    assert EmailAddress.objects.get().email == EMAIL
    assert EmailAddress.objects.get().verified is True
    assert Player.objects.get().display_name == SIGNUP_FULL_NAME


def test_a_signup_without_an_address_is_refused(fake_facebook: FakeFacebook) -> None:
    session = _pending(fake_facebook)

    response = _signup(session)

    assert response.status_code == 400
    assert [error["param"] for error in response.json()["errors"]] == ["email"]
    assert not UserFactory._meta.model.objects.exists()


# Login and connect.


def test_a_connected_facebook_account_signs_in(fake_facebook: FakeFacebook) -> None:
    _connected()
    session = HeadlessSession(BROWSER)

    response = facebook_login(
        session, fake_facebook, email="changed.at.facebook@example.org"
    )

    assert response["Location"] == CALLBACK_URL
    assert _signed_in_as(session) == EMAIL
    assert EmailAddress.objects.get().email == EMAIL


def test_a_reauthenticated_player_connects_facebook(
    fake_facebook: FakeFacebook,
) -> None:
    account = _account()
    session = HeadlessSession(BROWSER)
    session.login(EMAIL)
    assert session.reauthenticate().status_code == 200

    response = facebook_login(session, fake_facebook, process="connect")

    assert response["Location"] == CALLBACK_URL
    social = SocialAccount.objects.get(user=account)
    assert (social.provider, social.uid) == ("facebook", FACEBOOK_ID)
    [listed] = session.get("account/providers").json()["data"]
    assert (listed["uid"], listed["display"]) == (FACEBOOK_ID, "Facebook")
    event = AuditEvent.objects.get(action=AuditAction.SOCIAL_CONNECT)
    assert event.after == {"provider": "facebook"}


def test_a_matching_address_never_signs_in_or_connects(
    fake_facebook: FakeFacebook,
) -> None:
    account = _account()
    session = _pending(fake_facebook, email=EMAIL, verified=True)
    assert _signed_in_as(session) is None
    mail.outbox.clear()

    response = _signup(session, email=EMAIL)

    # Email signup's answer to a taken address: the owner is mailed, and
    # nothing is written.
    _assert_waits_for_the_emailed_link(response)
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


def test_a_cancelled_sign_in_goes_back_to_the_web_app(
    fake_facebook: FakeFacebook,
) -> None:
    _connected()
    session = HeadlessSession(BROWSER)

    response = come_back(
        session,
        start(session)["state"],
        error="access_denied",
        error_code="200",
        error_description="Permissions error",
        error_reason="user_denied",
    )

    _assert_refused(session, response, "cancelled")
    assert fake_facebook.asked == []


@pytest.mark.parametrize("call", [TOKEN, PROFILE], ids=["token", "profile"])
def test_a_call_facebook_refuses_signs_nobody_in(
    fake_facebook: FakeFacebook, call: str
) -> None:
    _connected()
    session = HeadlessSession(BROWSER)
    fake_facebook.refuses = call

    response = facebook_login(session, fake_facebook, email=EMAIL)

    assert fake_facebook.asked[-1].call == call
    _assert_refused(session, response, "unknown")
