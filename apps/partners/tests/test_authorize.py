"""The Log in with OPEN authorize step, ``/oauth/authorize/`` (issue #75).

Django checks the client, the exact redirect URI, PKCE (S256 only), and
the linking scopes, then, for a signed-in browser session that passed
two-factor, stores a pending request and sends the player to the PWA's
consent route. A redirect URI that is not exactly registered, or a
client that is unknown or public, gets a 400 page and is never
redirected to. Made-up data only.
"""

from urllib.parse import urlencode

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_grant_model

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    PartnerApplicationFactory,
    approved_application,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    AUTHORIZE_URL,
    ISSUER,
    STATE,
    authorize_url,
    base,
    consent_handle,
    query,
    signed_in,
)

pytestmark = pytest.mark.django_db

Grant = get_grant_model()


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


@pytest.fixture
def player_client() -> Client:
    return signed_in(UserFactory.create())


def _nothing_stored() -> None:
    assert not LinkRequest.objects.exists()
    assert not Grant.objects.exists()


def _error_redirect(response: object, error: str) -> None:
    assert response.status_code == 302, response.content  # type: ignore[attr-defined]
    location = response["Location"]  # type: ignore[index]
    assert base(location) == LINKING_REDIRECT_URI
    values = query(location)
    assert set(values) <= {"error", "error_description", "state", "iss"}
    assert values["error"] == [error]
    assert values["state"] == [STATE]
    assert values["iss"] == [ISSUER]
    _nothing_stored()


def _refused_page(response: object) -> None:
    assert response.status_code == 400  # type: ignore[attr-defined]
    assert "Location" not in response  # type: ignore[operator]
    assert response["Content-Type"].startswith("text/html")  # type: ignore[index]
    assert response["Cache-Control"] == "no-store"  # type: ignore[index]
    _nothing_stored()


# The pending request


def test_a_signed_in_player_goes_to_consent(
    application: PartnerApplication, player_client: Client
) -> None:
    response = player_client.get(authorize_url(application))

    handle = consent_handle(response)
    assert len(handle) == 43
    row = LinkRequest.objects.get()
    assert row.application == application
    assert row.scope == "profile:read ratings:read"
    assert row.state == STATE
    assert row.redirect_uri == LINKING_REDIRECT_URI
    assert handle not in row.handle_hash
    assert not Grant.objects.exists()


def test_every_answer_is_not_stored_and_sends_no_referrer(
    application: PartnerApplication, player_client: Client
) -> None:
    for response in (
        player_client.get(authorize_url(application)),
        Client().get(authorize_url(application)),
        player_client.get(authorize_url(application, code_challenge="")),
        player_client.get(authorize_url(application, redirect_uri="https://x.test/")),
    ):
        assert response["Cache-Control"] == "no-store"
        assert response["Referrer-Policy"] == "no-referrer"


def test_a_post_is_not_allowed(
    application: PartnerApplication, player_client: Client
) -> None:
    response = player_client.post(authorize_url(application))

    assert response.status_code == 405
    _nothing_stored()


# Criterion 1: PKCE S256 only


def test_no_code_challenge_is_refused(
    application: PartnerApplication, player_client: Client
) -> None:
    response = player_client.get(
        authorize_url(application, code_challenge=None, code_challenge_method=None)
    )

    _error_redirect(response, "invalid_request")


def test_an_empty_code_challenge_is_refused(
    application: PartnerApplication, player_client: Client
) -> None:
    response = player_client.get(authorize_url(application, code_challenge=""))

    _error_redirect(response, "invalid_request")


@pytest.mark.parametrize("method", ["plain", "S512", "s256", None])
def test_any_method_but_s256_is_refused(
    application: PartnerApplication, player_client: Client, method: str | None
) -> None:
    response = player_client.get(
        authorize_url(application, code_challenge_method=method)
    )

    _error_redirect(response, "invalid_request")


@pytest.mark.parametrize(
    "challenge", ["short", "a" * 42 + "=", "a" * 44, "a" * 42 + "+"]
)
def test_a_malformed_challenge_is_refused(
    application: PartnerApplication, player_client: Client, challenge: str
) -> None:
    response = player_client.get(authorize_url(application, challenge))

    _error_redirect(response, "invalid_request")


def test_a_state_over_500_characters_is_refused(
    application: PartnerApplication, player_client: Client
) -> None:
    response = player_client.get(authorize_url(application, state="s" * 501))

    assert response.status_code == 302
    assert query(response["Location"])["error"] == ["invalid_request"]
    _nothing_stored()


# Criterion 2: the exact redirect URI


@pytest.mark.parametrize(
    "redirect_uri",
    [
        f"{LINKING_REDIRECT_URI}/extra",
        f"{LINKING_REDIRECT_URI}?next=1",
        f"{LINKING_REDIRECT_URI}/",
        LINKING_REDIRECT_URI.replace("https://", "http://"),
        LINKING_REDIRECT_URI.replace("partner.example.com", "evil.example.com"),
        LINKING_REDIRECT_URI.replace("partner.example.com", "partner.example.com:8443"),
        LINKING_REDIRECT_URI.upper(),
        "not a uri",
    ],
)
def test_a_redirect_uri_that_is_not_registered_gets_a_400_page(
    application: PartnerApplication, player_client: Client, redirect_uri: str
) -> None:
    _refused_page(
        player_client.get(authorize_url(application, redirect_uri=redirect_uri))
    )


def test_a_missing_redirect_uri_gets_a_400_page(
    application: PartnerApplication, player_client: Client
) -> None:
    _refused_page(player_client.get(authorize_url(application, redirect_uri=None)))


def test_a_repeated_redirect_uri_gets_a_400_page(
    application: PartnerApplication, player_client: Client
) -> None:
    url = (
        authorize_url(application)
        + "&"
        + urlencode({"redirect_uri": LINKING_REDIRECT_URI})
    )

    _refused_page(player_client.get(url))


def test_an_unknown_client_gets_a_400_page(
    application: PartnerApplication, player_client: Client
) -> None:
    _refused_page(
        player_client.get(authorize_url(application, client_id="made-up-unknown"))
    )


def test_a_missing_client_gets_a_400_page(
    application: PartnerApplication, player_client: Client
) -> None:
    _refused_page(player_client.get(authorize_url(application, client_id=None)))


def test_the_refusal_page_repeats_nothing_from_the_request(
    application: PartnerApplication, player_client: Client
) -> None:
    redirect_uri = "https://evil.example.com/<script>"

    response = player_client.get(authorize_url(application, redirect_uri=redirect_uri))

    assert response.status_code == 400
    assert b"evil" not in response.content
    assert application.client_id.encode() not in response.content


# Criterion 6 at authorize: only a confidential, approved, linking client


def test_a_public_client_gets_a_400_page(player_client: Client) -> None:
    application = linking_application()
    PartnerApplication.objects.filter(pk=application.pk).update(
        client_type=PartnerApplication.CLIENT_PUBLIC
    )

    _refused_page(player_client.get(authorize_url(application)))


# An application that may not link has redirect URIs nobody vetted (any
# Account registers one), so its errors are never redirected (review
# finding 1).


def test_an_application_without_linking_approval_gets_a_400_page(
    player_client: Client,
) -> None:
    application = approved_application(redirect_uris=LINKING_REDIRECT_URI)

    _refused_page(player_client.get(authorize_url(application)))


def test_an_unapproved_application_gets_a_400_page(player_client: Client) -> None:
    application = PartnerApplicationFactory.create(redirect_uris=LINKING_REDIRECT_URI)

    _refused_page(player_client.get(authorize_url(application)))


def test_a_suspended_application_gets_a_400_page(
    application: PartnerApplication, player_client: Client
) -> None:
    application.suspended_at = timezone.now()
    application.save(update_fields=["suspended_at"])

    _refused_page(player_client.get(authorize_url(application)))


@pytest.mark.parametrize("response_type", ["token", "code token", "id_token"])
def test_only_the_code_response_type_is_served(
    application: PartnerApplication, player_client: Client, response_type: str
) -> None:
    response = player_client.get(
        authorize_url(application, response_type=response_type)
    )

    assert response.status_code == 302
    assert base(response["Location"]) == LINKING_REDIRECT_URI
    assert "code" not in query(response["Location"])
    assert query(response["Location"])["error"][0] in {
        "unsupported_response_type",
        "unauthorized_client",
    }
    _nothing_stored()


# Criterion 7 at authorize: linking scopes only


@pytest.mark.parametrize(
    "scope",
    [
        "matches:write",
        "profile:read matches:write",
        "webhooks:manage",
        "profile:read profile:read",
        "",
    ],
)
def test_only_linking_scopes_may_be_asked_for(
    application: PartnerApplication, player_client: Client, scope: str
) -> None:
    _error_redirect(
        player_client.get(authorize_url(application, scope=scope)), "invalid_scope"
    )


def test_a_read_only_platform_with_linking_approval_may_ask_for_its_profile(
    player_client: Client,
) -> None:
    application = linking_application(ScopeSet.READ_ONLY)

    consent_handle(player_client.get(authorize_url(application, scope="profile:read")))

    assert LinkRequest.objects.get().scope == "profile:read"


# Criterion 5: sign-in first


def _sign_in_redirect(response: object, url: str) -> None:
    assert response.status_code == 302  # type: ignore[attr-defined]
    location = response["Location"]  # type: ignore[index]
    assert base(location) == settings.OAUTH_SIGN_IN_URL
    assert query(location) == {"next": [url]}
    _nothing_stored()


def test_a_signed_out_browser_goes_to_sign_in(
    application: PartnerApplication,
) -> None:
    url = authorize_url(application)

    _sign_in_redirect(Client().get(url), url)


def test_a_session_that_has_not_passed_two_factor_goes_to_sign_in(
    application: PartnerApplication,
) -> None:
    url = authorize_url(application)
    client = signed_in(UserFactory.create(mfa=True), mfa_passed=False)

    _sign_in_redirect(client.get(url), url)


def test_a_session_that_passed_two_factor_goes_to_consent(
    application: PartnerApplication,
) -> None:
    client = signed_in(UserFactory.create(mfa=True))

    consent_handle(client.get(authorize_url(application)))


def test_an_account_that_must_set_up_two_factor_goes_to_sign_in(
    application: PartnerApplication,
) -> None:
    url = authorize_url(application)
    client = signed_in(UserFactory.create(is_staff=True, mfa=False))

    _sign_in_redirect(client.get(url), url)


def test_an_account_with_agreements_to_accept_goes_to_sign_in(
    application: PartnerApplication,
) -> None:
    url = authorize_url(application)
    client = signed_in(UserFactory.create(agreements=False))

    _sign_in_redirect(client.get(url), url)


def test_an_app_session_token_is_not_a_sign_in(
    application: PartnerApplication,
) -> None:
    url = authorize_url(application)

    _sign_in_redirect(
        Client().get(url, headers={"X-Session-Token": "made-up-session-token"}), url
    )


def test_a_bad_request_is_answered_before_sign_in(
    application: PartnerApplication,
) -> None:
    response = Client().get(authorize_url(application, scope="matches:write"))

    _error_redirect(response, "invalid_scope")


# The throttle


def test_authorize_shares_the_oauth_endpoint_throttle(
    application: PartnerApplication, player_client: Client, settings: object
) -> None:
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 1  # type: ignore[attr-defined]

    first = player_client.get(authorize_url(application))
    second = player_client.get(authorize_url(application))
    token = Client().post("/oauth/token/", {"grant_type": "client_credentials"})

    assert first.status_code == 302
    assert second.status_code == 429
    assert second.json()["code"] == "throttled"
    assert token.status_code == 429
    assert LinkRequest.objects.count() == 1


def test_the_authorize_path_is_routed() -> None:
    from django.urls import reverse

    assert reverse("oauth2_provider:authorize") == AUTHORIZE_URL
