"""OPEN's OAuth server metadata for AI assistants (issue #947, ADR 0190).

The document may only name what OPEN accepts from an assistant, and its
``issuer`` must be the ``iss`` of every sign-in answer, so these tests
read the document and then drive the real endpoints with it. Made-up data
only.
"""

import importlib
from collections.abc import Callable
from typing import Any, NoReturn
from urllib.parse import unquote, urlsplit

import pytest
from django.conf import LazySettings
from django.test import Client, RequestFactory
from django.urls import NoReverseMatch, reverse

from apps.accounts.tests.factories import UserFactory
from apps.outbound_http import client as outbound_client
from apps.partners import client_documents, linking
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope
from apps.partners.tests.assistant_flow import (
    SCOPE,
    AccessToken,
    exchange,
    live_tokens,
    post,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.client_document_host import ADDRESS
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    assistant_application,
)
from apps.partners.tests.linking_flow import (
    ISSUER,
    approve,
    authorize_url,
    base,
    basic_auth,
    consent_handle,
    deny,
    pkce,
    query,
    signed_in,
)
from apps.partners.views import DEVICE_CODE_GRANT
from apps.players.tests.factories import PlayerFactory
from config.tests.test_app_spec import API_HOST, APP_HOST, _envs, _spec

pytestmark = pytest.mark.django_db

PATH = "/.well-known/oauth-authorization-server"
APP_ORIGIN = f"https://{APP_HOST}"
PASSWORD = "made-up-password-for-tests"


@pytest.fixture(autouse=True)
def _own_origin(settings: LazySettings) -> None:
    """The test server is the origin players sign in on."""
    settings.FRONTEND_URL = ISSUER


@pytest.fixture
def production(settings: LazySettings) -> None:
    """The production spec's hosts, over https as the proxy forwards it."""
    envs = _envs(_spec())
    settings.FRONTEND_URL = envs["FRONTEND_URL"]["value"]
    settings.ALLOWED_HOSTS = envs["DJANGO_ALLOWED_HOSTS"]["value"].split(",")
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    settings.SECURE_SSL_REDIRECT = True


def _document() -> dict[str, Any]:
    response = Client().get(PATH)
    assert response.status_code == 200, response.content
    document: dict[str, Any] = response.json()
    return document


def _on(host: str, **headers: str) -> Any:
    """The answer on ``host``, over https as the proxy forwards it."""
    return Client().get(
        PATH, headers={"Host": host, "X-Forwarded-Proto": "https", **headers}
    )


def _browser() -> Client:
    return signed_in(PlayerFactory.create().account)


def _authorize(application: PartnerApplication, **params: Any) -> str:
    """The authorize URL for ``application`` at the document's endpoint."""
    sent = urlsplit(authorize_url(application, **{"scope": SCOPE, **params})).query
    return f"{_document()['authorization_endpoint']}?{sent}"


def _raw_iss(location: str) -> str:
    """The one ``iss`` of ``location``, percent-decoded and nothing else."""
    assert base(location) == LINKING_REDIRECT_URI
    values = [
        pair.removeprefix("iss=")
        for pair in urlsplit(location).query.split("&")
        if pair.startswith("iss=")
    ]
    assert len(values) == 1, location
    return unquote(values[0])


# The document.


def test_the_document_is_exactly_this() -> None:
    response = Client().get(PATH)

    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response["Cache-Control"] == "no-store"
    assert not response.cookies
    assert response.json() == {
        "issuer": "http://testserver",
        "authorization_endpoint": "http://testserver/oauth/authorize/",
        "token_endpoint": "http://testserver/oauth/token/",
        "revocation_endpoint": "http://testserver/oauth/revoke_token/",
        "scopes_supported": ["players:read"],
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


def test_it_answers_get_and_head_only() -> None:
    client = Client()

    head = client.head(PATH)
    assert (head.status_code, head.content) == (200, b"")
    for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        assert client.generic(method, PATH).status_code == 405, method


def test_it_reads_no_database(
    django_assert_num_queries: Callable[[int], Any],
) -> None:
    with django_assert_num_queries(0):
        assert Client().get(PATH).status_code == 200


# The issuer.


def test_the_issuer_is_the_iss_of_an_allowed_sign_in() -> None:
    browser = _browser()
    page = browser.get(_authorize(assistant_application()))

    answer = approve(browser, consent_handle(page)).json()["redirect_to"]

    assert "code" in query(answer)
    assert _raw_iss(answer) == _document()["issuer"] == ISSUER


def test_the_issuer_is_the_iss_of_a_denied_sign_in() -> None:
    browser = _browser()
    page = browser.get(_authorize(assistant_application()))

    answer = deny(browser, consent_handle(page)).json()["redirect_to"]

    assert query(answer)["error"] == ["access_denied"]
    assert _raw_iss(answer) == _document()["issuer"] == ISSUER


@pytest.mark.parametrize(
    ("params", "error"),
    [
        ({"state": None}, "invalid_request"),
        ({"resource": "https://other.example.com/mcp"}, "invalid_target"),
    ],
)
def test_the_issuer_is_the_iss_of_a_failed_sign_in(
    params: dict[str, Any], error: str
) -> None:
    answer = _browser().get(_authorize(assistant_application(), **params))["Location"]

    assert query(answer)["error"] == [error]
    assert _raw_iss(answer) == _document()["issuer"] == ISSUER


def test_the_route_does_not_change_the_issuer() -> None:
    """django-oauth-toolkit takes ``iss`` from its own route for this
    document when there is one: under ``/oauth/`` it would add that path."""
    with pytest.raises(NoReverseMatch):
        reverse("oauth2_provider:oauth-server-metadata")

    assert reverse("oauth_server_metadata") == PATH
    for path in (PATH, "/oauth/authorize/", "/api/v1/me/link-requests/made-up"):
        assert linking.issuer(RequestFactory().get(path)) == ISSUER


@pytest.mark.usefixtures("production")
def test_on_the_players_host_the_issuer_is_the_production_origin() -> None:
    document = _on(APP_HOST).json()
    assert document["issuer"] == "https://app.openpb.org"
    assert document["authorization_endpoint"] == (
        "https://app.openpb.org/oauth/authorize/"
    )
    assert document["token_endpoint"] == "https://app.openpb.org/oauth/token/"
    assert document["revocation_endpoint"] == (
        "https://app.openpb.org/oauth/revoke_token/"
    )

    browser = Client(headers={"Host": APP_HOST, "X-Forwarded-Proto": "https"})
    browser.force_login(PlayerFactory.create().account)
    failed = browser.get(
        authorize_url(assistant_application(), scope=SCOPE, state=None)
    )

    assert query(failed["Location"])["error"] == ["invalid_request"]
    assert _raw_iss(failed["Location"]) == document["issuer"]


@pytest.mark.usefixtures("production")
@pytest.mark.parametrize(
    "host", [API_HOST, f"{APP_HOST}:8443", f"{APP_HOST}:443", "APP.openpb.org"]
)
def test_any_other_address_has_no_document(host: str) -> None:
    assert _on(host).status_code == 404


@pytest.mark.usefixtures("production")
@pytest.mark.parametrize("rest", ["/", "/x", "x"])
def test_no_path_below_it_has_a_document(rest: str) -> None:
    # The production rule is a prefix, so these reach Django too.
    response = Client().get(
        f"{PATH}{rest}", headers={"Host": APP_HOST, "X-Forwarded-Proto": "https"}
    )

    assert response.status_code == 404


@pytest.mark.usefixtures("production")
def test_an_unknown_host_is_refused() -> None:
    assert _on("other.example.com").status_code == 400


@pytest.mark.usefixtures("production")
def test_a_forwarded_host_changes_nothing() -> None:
    forwarded = _on(APP_HOST, **{"X-Forwarded-Host": "other.example.com"})

    assert forwarded.status_code == 200
    assert forwarded.content == _on(APP_HOST).content


# What the endpoints accept, against what the document says.


def _token(response: Any) -> bool:
    """Whether the answer gave a token. Anything else is a refusal."""
    if response.status_code == 200:
        assert response.json()["access_token"]
        return True
    assert response.status_code in (400, 401), response.content
    return False


def _consent_page(response: Any) -> bool:
    """Whether authorize sent the player to the consent page. Anything
    else sends an error back and no code."""
    assert response.status_code == 302, response.content
    location = response["Location"]
    if base(location) != LINKING_REDIRECT_URI:
        assert consent_handle(response)
        return True
    assert "error" in query(location) or "error=" in urlsplit(location).fragment
    assert "code" not in query(location)
    return False


def _try_grant(grant: str) -> bool:
    """Whether an assistant gets a token with ``grant`` and no secret, at
    the document's token endpoint."""
    application = assistant_application()
    account = UserFactory.create(password=PASSWORD)
    code, verifier = stored_code(application, account=account)
    _, raw = stored_tokens(application, account=account)
    return _token(
        post(
            application,
            _document()["token_endpoint"],
            grant_type=grant,
            resource="https://mcp.openpb.org/mcp",
            code=code,
            code_verifier=verifier,
            redirect_uri=LINKING_REDIRECT_URI,
            refresh_token=raw,
            device_code="made-up",
            username=account.email,
            password=PASSWORD,
        )
    )


def test_it_names_exactly_the_grants_an_assistant_can_use() -> None:
    grants = [
        "authorization_code",
        "refresh_token",
        "client_credentials",
        "password",
        "implicit",
        DEVICE_CODE_GRANT,
        "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "urn:ietf:params:oauth:grant-type:token-exchange",
    ]

    accepted = [grant for grant in grants if _try_grant(grant)]

    assert accepted == _document()["grant_types_supported"]


def test_it_names_exactly_the_scopes_an_assistant_can_ask_for() -> None:
    application, browser = assistant_application(), _browser()

    accepted = [
        str(scope)
        for scope in [*Scope, "offline_access", "openid"]
        if _consent_page(browser.get(_authorize(application, scope=str(scope))))
    ]

    assert accepted == _document()["scopes_supported"]


def test_it_names_exactly_the_response_types_that_work() -> None:
    application, browser = assistant_application(), _browser()

    accepted = [
        kind
        for kind in ("code", "token", "id_token", "code token", "none")
        if _consent_page(browser.get(_authorize(application, response_type=kind)))
    ]

    assert accepted == _document()["response_types_supported"]


def test_it_names_exactly_the_pkce_methods_that_work() -> None:
    application, browser = assistant_application(), _browser()

    accepted = [
        method
        for method in ("S256", "plain", None)
        if _consent_page(
            browser.get(_authorize(application, code_challenge_method=method))
        )
    ]

    assert accepted == _document()["code_challenge_methods_supported"]
    without = _authorize(application, code_challenge=None, code_challenge_method=None)
    assert not _consent_page(browser.get(without))


def test_it_names_exactly_the_client_authentication_that_works() -> None:
    def signs_in(method: str) -> bool:
        application = assistant_application()
        code, verifier = stored_code(application)
        extra: dict[str, Any] = {
            "none": {},
            "client_secret_basic": {
                "authorization": basic_auth(application.client_id, LINKING_SECRET)
            },
            "client_secret_post": {"client_secret": LINKING_SECRET},
        }[method]
        return _token(exchange(application, code, verifier, **extra))

    methods = ("none", "client_secret_basic", "client_secret_post")
    accepted = [method for method in methods if signs_in(method)]

    assert accepted == _document()["token_endpoint_auth_methods_supported"]


def test_it_names_exactly_the_client_authentication_that_revokes() -> None:
    def revokes(method: str) -> bool:
        application = assistant_application()
        _, raw = stored_tokens(application)
        extra: dict[str, Any] = {
            "none": {},
            "client_secret_basic": {
                "authorization": basic_auth(application.client_id, LINKING_SECRET)
            },
            "client_secret_post": {"client_secret": LINKING_SECRET},
        }[method]
        response = post(
            application, _document()["revocation_endpoint"], token=raw, **extra
        )
        assert response.status_code in (200, 401), response.content
        # The refresh token ends its access token too, or neither ends.
        left = live_tokens(application)
        assert left in (0, 2)
        return left == 0

    methods = ("none", "client_secret_basic", "client_secret_post")
    accepted = [method for method in methods if revokes(method)]

    assert accepted == _document()["revocation_endpoint_auth_methods_supported"]


def test_the_answer_comes_in_the_query() -> None:
    browser = _browser()
    page = browser.get(_authorize(assistant_application()))
    answer = approve(browser, consent_handle(page)).json()["redirect_to"]

    assert _document()["response_modes_supported"] == ["query"]
    assert query(answer)["code"]
    assert not urlsplit(answer).fragment


# A client id that is the address of a metadata document.


@pytest.fixture
def _no_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    def fetched(*args: Any, **kwargs: Any) -> NoReturn:
        pytest.fail("A sign-in request fetched a metadata document.")

    monkeypatch.setattr(outbound_client, "request", fetched)
    monkeypatch.setattr(client_documents, "request", fetched)
    monkeypatch.setattr(
        importlib.import_module("oauth2_provider.cimd").SafeMetadataFetcher,
        "fetch",
        fetched,
    )


@pytest.mark.usefixtures("_no_fetch")
def test_a_reviewed_address_signs_in() -> None:
    assert _document()["client_id_metadata_document_supported"] is True
    application = assistant_application(client_id=ADDRESS)
    browser = _browser()
    verifier, challenge = pkce()
    page = browser.get(_authorize(application, challenge=challenge))
    answer = approve(browser, consent_handle(page)).json()["redirect_to"]

    issued = exchange(application, query(answer)["code"][0], verifier)

    assert _token(issued)
    assert issued.json()["scope"] == SCOPE
    assert _token(refresh(application, issued.json()["refresh_token"]))


@pytest.mark.usefixtures("_no_fetch")
def test_an_address_nobody_reviewed_is_refused() -> None:
    application = assistant_application()

    response = _browser().get(_authorize(application, client_id=ADDRESS))

    assert response.status_code == 400
    assert "Location" not in response.headers
    assert PartnerApplication.objects.count() == 1
    assert not AccessToken.objects.exists()
