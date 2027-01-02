"""An AI assistant signs in only for OPEN's MCP server (issue #943, ADR
0159).

Every request names exactly one ``resource``, ``ASSISTANT_RESOURCE``, and
the scope ``players:read``; the authorize request also has a ``state``.
Authorize, the player's approval, the exchange, and each refresh check it
alone, so the later steps are given a stored request, code, or token edited
to hold what the step before would have refused. A refused request stores
nothing, uses nothing up, and rotates nothing. A platform signs in as
before. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client
from oauthlib.common import Request  # type: ignore[import-untyped]

from apps.accounts.tests.headless import csrf_header
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.models import LinkConsent, LinkRequest, PartnerApplication
from apps.partners.oauth import (
    ClientNotAuthenticated,
    PartnerOAuth2Validator,
)
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.assistant_flow import (
    SCOPE,
    AccessToken,
    Grant,
    RefreshToken,
    exchange,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    assistant_application,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    ISSUER,
    LINK_REQUESTS,
    STATE,
    TOKEN_URL,
    approve,
    authorize_url,
    base,
    basic_auth,
    consent_handle,
    pkce,
    query,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OTHER = "https://api.example.com/mcp"
# What an assistant may not name. None leaves the parameter out.
WRONG_RESOURCES = [
    pytest.param(None, id="missing"),
    pytest.param("", id="empty"),
    pytest.param(OTHER, id="another"),
    pytest.param(f"{ASSISTANT_RESOURCE}/", id="trailing slash"),
    pytest.param("https://MCP.openpb.org/mcp", id="another case"),
    pytest.param("https://mcp.openpb.org:443/mcp", id="a port"),
    pytest.param(f"{ASSISTANT_RESOURCE}?a=b", id="a query"),
    pytest.param(f" {ASSISTANT_RESOURCE}", id="a space"),
    pytest.param("https://mcp.openpb.org", id="a prefix"),
    pytest.param("not a uri", id="no uri"),
    pytest.param([ASSISTANT_RESOURCE, OTHER], id="a second"),
    pytest.param([OTHER, ASSISTANT_RESOURCE], id="a second, first"),
    pytest.param([ASSISTANT_RESOURCE, ASSISTANT_RESOURCE], id="twice"),
    pytest.param([ASSISTANT_RESOURCE, ""], id="and an empty one"),
]
# What a stored row may not hold.
WRONG_STORED = [
    pytest.param([], id="none"),
    pytest.param([OTHER], id="another"),
    pytest.param([ASSISTANT_RESOURCE, OTHER], id="a second"),
    pytest.param([ASSISTANT_RESOURCE, ASSISTANT_RESOURCE], id="twice"),
]
WRONG_SCOPES = ["ratings:read", f"{SCOPE} ratings:read", f"{SCOPE} {SCOPE}", "unknown"]


def _browser() -> Client:
    return signed_in(PlayerFactory.create().account)


def _rows() -> list[Any]:
    return [
        list(model.objects.order_by("pk").values())
        for model in (Grant, AccessToken, RefreshToken, LinkRequest, LinkConsent)
    ]


def _sent_back(location: str, error: str) -> dict[str, list[str]]:
    assert base(location) == LINKING_REDIRECT_URI
    values = query(location)
    assert values["error"] == [error]
    assert values["iss"] == [ISSUER]
    assert "code" not in values
    return values


def _refused(response: Any, error: str) -> None:
    assert response.status_code == 400, response.content
    assert response.json()["error"] == error
    assert response["Cache-Control"] == "no-store"


# Authorize.


@pytest.mark.parametrize("resource", WRONG_RESOURCES)
def test_authorize_refuses_any_other_resource(resource: Any) -> None:
    url = authorize_url(assistant_application(), scope=SCOPE, resource=resource)

    response = _browser().get(url)

    assert response.status_code == 302, response.content
    values = _sent_back(response["Location"], "invalid_target")
    assert values["state"] == [STATE]
    assert OTHER not in values["error_description"][0]
    assert not LinkRequest.objects.exists()


@pytest.mark.parametrize("state", [None, "", " ", "\u00a0 "])
def test_authorize_refuses_an_assistant_with_no_state(state: str | None) -> None:
    url = authorize_url(assistant_application(), scope=SCOPE, state=state)

    response = _browser().get(url)

    assert response.status_code == 302, response.content
    _sent_back(response["Location"], "invalid_request")
    assert not LinkRequest.objects.exists()


@pytest.mark.parametrize("scope", WRONG_SCOPES)
def test_authorize_refuses_any_other_scope(scope: str) -> None:
    response = _browser().get(authorize_url(assistant_application(), scope=scope))

    _sent_back(response["Location"], "invalid_scope")
    assert not LinkRequest.objects.exists()


@pytest.mark.parametrize(
    "address",
    [
        f"{LINKING_REDIRECT_URI}/",
        f"{LINKING_REDIRECT_URI}?a=b",
        "https://PARTNER.example.com/oauth/callback",
        "https://partner.example.com:443/oauth/callback",
        "http://partner.example.com/oauth/callback",
    ],
)
def test_an_assistants_return_address_must_match_exactly(address: str) -> None:
    """The fixed page, never a redirect; and no exchange with one."""
    application = assistant_application()
    url = authorize_url(application, scope=SCOPE, redirect_uri=address)

    response = _browser().get(url)

    assert response.status_code == 400
    assert "Location" not in response.headers
    code, verifier = stored_code(application)
    before = _rows()
    answer = exchange(application, code, verifier, redirect_uri=address)
    assert answer.status_code == 400, answer.content
    assert _rows() == before


def test_an_http_return_address_is_refused_even_when_registered() -> None:
    address = "http://partner.example.com/oauth/callback"
    application = assistant_application()
    PartnerApplication.objects.filter(pk=application.pk).update(redirect_uris=address)

    response = _browser().get(
        authorize_url(application, scope=SCOPE, redirect_uri=address)
    )

    assert response.status_code == 400
    assert "Location" not in response.headers


# The player's approval of a stored request.


def _pending(application: PartnerApplication, **changes: str) -> tuple[Client, str]:
    browser = _browser()
    handle = consent_handle(browser.get(authorize_url(application, scope=SCOPE)))
    assert LinkRequest.objects.get().resource == ASSISTANT_RESOURCE
    if changes:
        LinkRequest.objects.update(**changes)
    return browser, handle


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        # A request stored before the deploy names none.
        ({"resource": ""}, "invalid_target"),
        ({"resource": OTHER}, "invalid_target"),
        ({"resource": f"{ASSISTANT_RESOURCE}/"}, "invalid_target"),
        ({"resource": f"{ASSISTANT_RESOURCE} {ASSISTANT_RESOURCE}"}, "invalid_target"),
        ({"state": ""}, "invalid_request"),
        ({"state": "  "}, "invalid_request"),
        ({"scope": "ratings:read"}, "invalid_scope"),
        ({"scope": f"{SCOPE} ratings:read"}, "invalid_scope"),
    ],
)
def test_an_approval_of_an_edited_request_gives_no_code(
    changes: dict[str, str], error: str
) -> None:
    browser, handle = _pending(assistant_application(), **changes)

    response = approve(browser, handle)

    assert response.status_code == 200, response.content
    _sent_back(response.json()["redirect_to"], error)
    assert not Grant.objects.exists()
    assert not LinkConsent.objects.exists()
    assert not AuditEvent.objects.filter(
        action=AuditAction.OAUTH_LINK_AUTHORIZE
    ).exists()


def test_the_approval_never_reads_the_resource_of_its_own_request() -> None:
    """Only the stored request counts, whatever the consent page sends."""
    browser, handle = _pending(assistant_application(), resource="")

    response = browser.post(
        f"{LINK_REQUESTS}/{handle}/approve?resource={ASSISTANT_RESOURCE}",
        content_type="application/json",
        headers=csrf_header(browser),
    )

    _sent_back(response.json()["redirect_to"], "invalid_target")


# The exchange.


@pytest.mark.parametrize("resource", WRONG_RESOURCES)
def test_an_exchange_refuses_any_other_resource(resource: Any) -> None:
    application = assistant_application()
    code, verifier = stored_code(application)
    before = _rows()

    response = exchange(application, code, verifier, resource=resource)

    _refused(response, "invalid_target")
    assert OTHER not in response.json()["error_description"]
    assert _rows() == before
    # Nothing was used up.
    assert exchange(application, code, verifier).status_code == 200


@pytest.mark.parametrize("stored", WRONG_STORED)
def test_an_exchange_refuses_a_code_for_anywhere_else(stored: list[str]) -> None:
    application = assistant_application()
    code, verifier = stored_code(application, resource=stored)
    before = _rows()

    _refused(exchange(application, code, verifier), "invalid_grant")

    assert _rows() == before


@pytest.mark.parametrize("scope", WRONG_SCOPES)
def test_an_exchange_refuses_any_other_scope(scope: str) -> None:
    application = assistant_application()
    code, verifier = stored_code(application)
    before = _rows()

    _refused(exchange(application, code, verifier, scope=scope), "invalid_scope")

    assert _rows() == before


@pytest.mark.parametrize("extra", [{}, {"scope": ""}, {"scope": SCOPE}])
def test_an_exchange_may_name_its_scope_or_none(extra: dict[str, str]) -> None:
    application = assistant_application()
    code, verifier = stored_code(application)

    response = exchange(application, code, verifier, **extra)

    assert response.status_code == 200, response.content
    assert AccessToken.objects.get().resource == [ASSISTANT_RESOURCE]
    assert RefreshToken.objects.get().resource == [ASSISTANT_RESOURCE]


def test_a_resource_in_the_query_of_an_exchange_counts() -> None:
    """One in the body and one in the address are two."""
    application = assistant_application()
    code, verifier = stored_code(application)
    before = _rows()

    response = Client().post(
        f"{TOKEN_URL}?resource={OTHER}",
        {
            "grant_type": "authorization_code",
            "client_id": application.client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": LINKING_REDIRECT_URI,
            "resource": ASSISTANT_RESOURCE,
        },
    )

    assert response.status_code == 400, response.content
    assert _rows() == before


# The refresh.


@pytest.mark.parametrize("resource", WRONG_RESOURCES)
def test_a_refresh_refuses_any_other_resource(resource: Any) -> None:
    application = assistant_application()
    _, raw = stored_tokens(application)
    before = _rows()

    response = refresh(application, raw, resource=resource)

    _refused(response, "invalid_target")
    assert _rows() == before
    # Nothing was rotated.
    assert refresh(application, raw).status_code == 200


@pytest.mark.parametrize("stored", WRONG_STORED)
def test_a_refresh_refuses_a_token_for_anywhere_else(stored: list[str]) -> None:
    application = assistant_application()
    _, raw = stored_tokens(application, resource=stored)
    before = _rows()

    _refused(refresh(application, raw), "invalid_grant")

    assert _rows() == before


@pytest.mark.parametrize("scope", WRONG_SCOPES)
def test_a_refresh_refuses_any_other_scope(scope: str) -> None:
    application = assistant_application()
    _, raw = stored_tokens(application)
    before = _rows()

    _refused(refresh(application, raw, scope=scope), "invalid_scope")

    assert _rows() == before


@pytest.mark.parametrize("scope", ["ratings:read", f"{SCOPE} ratings:read"])
def test_a_refresh_refuses_a_token_that_holds_any_other_scope(scope: str) -> None:
    application = assistant_application()
    _, raw = stored_tokens(application, scope)
    before = _rows()

    _refused(refresh(application, raw), "invalid_grant")

    assert _rows() == before


def test_a_replayed_token_ends_its_family_whatever_resource_it_names() -> None:
    application = assistant_application()
    code, verifier = stored_code(application)
    first = exchange(application, code, verifier).json()["refresh_token"]
    second = refresh(application, first).json()["refresh_token"]

    _refused(refresh(application, first, resource=OTHER), "invalid_grant")

    _refused(refresh(application, second), "invalid_grant")


# The save refuses by itself.


@pytest.mark.parametrize(
    ("resource", "scope"),
    [(None, SCOPE), (OTHER, SCOPE), (ASSISTANT_RESOURCE, "ratings:read")],
)
def test_the_save_refuses_a_token_for_anywhere_else(
    resource: str | None, scope: str
) -> None:
    application = assistant_application()
    validator = PartnerOAuth2Validator()
    request = Request(TOKEN_URL, "POST", body="grant_type=refresh_token")
    assert validator.authenticate_client_id(application.client_id, request)
    if resource is not None:
        request.resource = [resource]

    with pytest.raises(ClientNotAuthenticated):
        validator.save_bearer_token(
            {"access_token": "made-up", "scope": scope}, request
        )

    assert not AccessToken.objects.exists()


# The whole way, and a platform's.


def test_the_resource_goes_from_the_request_to_every_token() -> None:
    application = assistant_application()
    browser = _browser()
    verifier, challenge = pkce()
    page = browser.get(authorize_url(application, challenge, scope=SCOPE))
    assert LinkRequest.objects.get().resource == ASSISTANT_RESOURCE

    answer = query(approve(browser, consent_handle(page)).json()["redirect_to"])
    assert answer["state"] == [STATE]
    assert Grant.objects.get().resource == [ASSISTANT_RESOURCE]
    issued = exchange(application, answer["code"][0], verifier)
    renewed = refresh(application, issued.json()["refresh_token"])

    assert renewed.status_code == 200, renewed.content
    assert AccessToken.objects.get().resource == [ASSISTANT_RESOURCE]
    assert all(
        token.resource == [ASSISTANT_RESOURCE] for token in RefreshToken.objects.all()
    )


@pytest.mark.parametrize("resource", [None, ASSISTANT_RESOURCE, OTHER])
@pytest.mark.parametrize("state", [None, STATE])
def test_a_platform_signs_in_as_before(resource: str | None, state: str | None) -> None:
    """With or without a resource and a state, and remembered after."""
    application = linking_application()
    basic = basic_auth(application.client_id)
    browser = _browser()
    for remembered in (False, True):
        verifier, challenge = pkce()
        page = browser.get(
            authorize_url(application, challenge, resource=resource, state=state)
        )
        if remembered:
            location = page["Location"]
        else:
            assert LinkRequest.objects.get().resource == ""
            location = approve(browser, consent_handle(page)).json()["redirect_to"]
        answer = query(location)
        assert answer.get("state") == (None if state is None else [state])
        assert Grant.objects.get().resource == []

        issued = exchange(application, answer["code"][0], verifier, authorization=basic)

        assert issued.status_code == 200, issued.content
        assert AccessToken.objects.latest("pk").resource == []
        again = refresh(
            application, issued.json()["refresh_token"], authorization=basic
        )
        assert again.status_code == 200, again.content
