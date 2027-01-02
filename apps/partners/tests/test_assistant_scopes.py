"""Which scope each kind of application gets, at every step that grants
one (issue #942, ADR 0159).

An AI assistant gets ``players:read`` and nothing else. A platform never
gets ``players:read``. Each step decides it alone, so the steps after
authorize are given a stored request, code, or token edited to hold what
the step before would have refused. The whole flow, from the mark to the
revoked token, runs through the real services and endpoints. Made-up data
only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.http import HttpRequest
from django.test import Client, RequestFactory
from oauth2_provider.models import get_access_token_model

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import csrf_header
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.approval import (
    ApprovalOutcome,
    approve_application,
    approve_linking,
    revoke_application,
    set_assistant,
    suspend_application,
    withdraw_linking,
)
from apps.partners.auth import InsufficientScope, PartnerAuth, challenge_for
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.registration import request_production_access
from apps.partners.scopes import SCOPE_SETS, Scope, ScopeSet, scopes_for
from apps.partners.tests import assistant_flow
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    exchange,
    live_tokens,
    post,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    approved_application,
    assistant_application,
    linking_application,
    reviewable_application,
    reviewer,
)
from apps.partners.tests.linking_flow import (
    approve,
    authorize_url,
    base,
    basic_auth,
    consent_handle,
    link_request,
    pkce,
    query,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
REASON = "Made-up review reason."
PLAYERS = "players:read"
PLATFORM_SCOPES = [str(scope) for scope in Scope if scope != Scope.PLAYERS_READ]
# What each kind asks for and must not get, alone and beside its own.
WRONG = [
    *[("assistant", scope) for scope in PLATFORM_SCOPES],
    *[("assistant", f"{PLAYERS} {scope}") for scope in PLATFORM_SCOPES],
    ("platform", PLAYERS),
    ("platform", f"profile:read {PLAYERS}"),
    ("platform", f"{PLAYERS} ratings:read"),
]
HELD = {"assistant": PLAYERS, "platform": "ratings:read"}


def _application(kind: str) -> PartnerApplication:
    return assistant_application() if kind == "assistant" else linking_application()


def _basic(application: PartnerApplication) -> str | None:
    """The header a platform sends; an assistant sends none."""
    return None if application.is_assistant else basic_auth(application.client_id)


def _browser() -> Client:
    return signed_in(PlayerFactory.create().account)


def _error(response: Any) -> str:
    assert response.status_code == 302, response.content
    assert base(response["Location"]) == LINKING_REDIRECT_URI
    values = query(response["Location"])
    assert "code" not in values
    return values["error"][0]


def _ended(review: Callable[..., object]) -> PartnerApplication:
    """An approved assistant that a moderator then suspended, revoked, or
    withdrew from Log in with OPEN."""
    application = assistant_application()
    review(application, actor=reviewer(), reason="Made-up review reason.")
    return application


# Authorize.


@pytest.mark.parametrize(("kind", "scope"), WRONG)
def test_authorize_refuses_the_other_kinds_scope(kind: str, scope: str) -> None:
    response = _browser().get(authorize_url(_application(kind), scope=scope))

    assert _error(response) == "invalid_scope"
    assert not LinkRequest.objects.exists()


@pytest.mark.parametrize("scope", [None, "", f"{PLAYERS} {PLAYERS}", "unknown"])
def test_authorize_refuses_an_assistant_no_repeated_or_unknown_scope(
    scope: str | None,
) -> None:
    response = _browser().get(authorize_url(assistant_application(), scope=scope))

    assert _error(response) == "invalid_scope"


def test_authorize_takes_an_assistant_to_the_consent_page() -> None:
    application = assistant_application()
    browser = _browser()

    handle = consent_handle(browser.get(authorize_url(application, scope=PLAYERS)))

    page = link_request(browser, handle)
    assert page.status_code == 200
    assert "Read OPEN as you see it when you are signed in" in page.content.decode()


def test_authorize_needs_s256_from_an_assistant() -> None:
    application = assistant_application()

    for values in (
        {"code_challenge_method": "plain"},
        {"code_challenge_method": None},
        {"code_challenge": None},
    ):
        url = authorize_url(application, scope=PLAYERS, **values)
        assert _error(_browser().get(url)) == "invalid_request"


@pytest.mark.parametrize(
    "application",
    [
        lambda: linking_application(client_type="public"),
        lambda: approved_application(
            client_type="public", redirect_uris=LINKING_REDIRECT_URI
        ),
        lambda: assistant_application(approved=False),
        lambda: assistant_application(linking=False),
        lambda: _ended(suspend_application),
        lambda: _ended(revoke_application),
        lambda: _ended(withdraw_linking),
    ],
)
@pytest.mark.parametrize("scope", [PLAYERS, "ratings:read"])
def test_authorize_does_not_know_a_public_client_that_is_no_approved_assistant(
    application: Any, scope: str
) -> None:
    """The fixed page, never a redirect to an address nobody vetted."""
    response = _browser().get(authorize_url(application(), scope=scope))

    assert response.status_code == 400
    assert "Location" not in response.headers


# The player's approval of a stored request.


@pytest.mark.parametrize(("kind", "scope"), WRONG)
def test_a_stored_request_edited_to_the_other_kinds_scope_gives_no_code(
    kind: str, scope: str
) -> None:
    application = _application(kind)
    browser = _browser()
    url = authorize_url(application, scope=HELD[kind])
    handle = consent_handle(browser.get(url))
    LinkRequest.objects.update(scope=scope)

    response = approve(browser, handle)

    assert response.status_code == 200, response.content
    values = query(response.json()["redirect_to"])
    assert values["error"] == ["invalid_scope"]
    assert "code" not in values
    assert not assistant_flow.Grant.objects.exists()


# The code exchange.


@pytest.mark.parametrize(("kind", "scope"), WRONG)
def test_a_stored_code_edited_to_the_other_kinds_scope_gives_no_token(
    kind: str, scope: str
) -> None:
    application = _application(kind)
    code, verifier = stored_code(application, scope)

    response = exchange(application, code, verifier, authorization=_basic(application))

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


# The refresh.


@pytest.mark.parametrize(("kind", "scope"), WRONG)
def test_a_refresh_never_keeps_the_other_kinds_scope(kind: str, scope: str) -> None:
    """A platform's refresh keeps its own scopes. An assistant's token holds
    one scope, so one with any other is refused whole (#943)."""
    application = _application(kind)
    _, raw = stored_tokens(application, scope)
    own = [name for name in scope.split() if name != PLAYERS]

    response = refresh(application, raw, authorization=_basic(application))

    if kind == "assistant":
        assert response.status_code == 400, response.content
        assert response.json()["error"] == "invalid_grant"
    elif own:
        assert response.status_code == 200, response.content
        assert response.json()["scope"].split() == own
    else:
        assert response.status_code == 400, response.content
        assert response.json()["error"] == "invalid_scope"


@pytest.mark.parametrize("kind", ["assistant", "platform"])
def test_a_refresh_cannot_ask_for_the_other_kinds_scope(kind: str) -> None:
    application = _application(kind)
    _, raw = stored_tokens(application, HELD[kind])
    other = "ratings:read" if kind == "assistant" else PLAYERS

    response = refresh(
        application,
        raw,
        scope=f"{HELD[kind]} {other}",
        authorization=_basic(application),
    )

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_scope"


# Client credentials.


@pytest.mark.parametrize("scope_set", SCOPE_SETS)
def test_no_scope_set_gives_a_platform_players_read(scope_set: ScopeSet) -> None:
    application = linking_application(scope_set)
    assert Scope.PLAYERS_READ not in scopes_for(application)
    held = sorted(SCOPE_SETS[scope_set])[0]

    for scope in (PLAYERS, f"{held} {PLAYERS}"):
        response = post(
            application,
            grant_type="client_credentials",
            scope=scope,
            client_secret=LINKING_SECRET,
        )
        assert response.status_code == 400, response.content
        assert response.json()["error"] == "invalid_scope"
    assert not AccessToken.objects.exists()


# A token at a partner operation.


def _row(application: PartnerApplication, scope: str, *, player: bool = True) -> Any:
    stored_tokens(application, scope)
    if not player:
        AccessToken.objects.update(user=None)
    return AccessToken.objects.select_related("application", "user").get()


def _http() -> HttpRequest:
    return RequestFactory().get("/made-up")


@pytest.mark.parametrize("scope", list(Scope))
def test_a_partner_operation_refuses_an_assistants_token(scope: Scope) -> None:
    """Whatever scope it declares, ``players:read`` included: the token is
    for the assistant's own server only (ADR 0159)."""
    token = _row(assistant_application(), f"{PLAYERS} {scope}")
    request = _http()

    assert PartnerAuth(scopes=[scope]).authenticate(request, token) is None
    assert 'error="invalid_token"' in (challenge_for(request) or "")


def test_that_refusal_does_not_rest_on_the_client_type() -> None:
    token = _row(assistant_application(), PLAYERS)
    token.application.client_type = PartnerApplication.CLIENT_CONFIDENTIAL

    assert PartnerAuth(scopes=[Scope.PLAYERS_READ]).authenticate(_http(), token) is None


@pytest.mark.parametrize("scope", list(Scope))
def test_an_assistants_token_with_no_player_reaches_nothing(scope: Scope) -> None:
    token = _row(assistant_application(), f"{PLAYERS} {scope}", player=False)

    with pytest.raises(InsufficientScope):
        PartnerAuth(scopes=[scope]).authenticate(_http(), token)


@pytest.mark.parametrize("player", [True, False])
def test_a_platforms_token_never_reaches_players_read(player: bool) -> None:
    token = _row(linking_application(), f"ratings:read {PLAYERS}", player=player)

    with pytest.raises(InsufficientScope):
        PartnerAuth(scopes=[Scope.PLAYERS_READ]).authenticate(_http(), token)
    assert PartnerAuth(scopes=[Scope.RATINGS_READ]).authenticate(_http(), token)


# The whole flow.


def test_an_assistant_from_the_mark_to_a_revoked_token() -> None:
    owner = UserFactory.create(mfa=True)
    application = reviewable_application(
        user=owner, redirect_uris=LINKING_REDIRECT_URI, client_secret=LINKING_SECRET
    )
    application = PartnerApplication.objects.get(pk=application.pk)
    first, second = reviewer(), reviewer()
    PartnerApplication.objects.filter(pk=application.pk).update(
        production_requested_at=None
    )

    assert set_assistant(application, actor=first, assistant=True, reason=REASON)
    assert request_production_access(
        actor=owner, client_id=application.client_id, requested_scope_set=None
    )
    outcomes = [
        approve_application(application, actor=actor, scope_set="", reason=REASON)
        for actor in (first, second)
    ] + [
        approve_linking(application, actor=actor, reason=REASON)
        for actor in (first, second)
    ]
    assert (
        outcomes
        == [
            ApprovalOutcome.FIRST_RECORDED,
            ApprovalOutcome.APPROVED,
        ]
        * 2
    )

    player = PlayerFactory.create()
    browser = signed_in(player.account)
    verifier, challenge = pkce()
    page = browser.get(authorize_url(application, challenge, scope=PLAYERS))
    approved = approve(browser, consent_handle(page))
    answer = query(approved.json()["redirect_to"])
    event = AuditEvent.objects.get(action=AuditAction.OAUTH_LINK_AUTHORIZE)
    assert event.after is not None
    assert event.after["scopes"] == [PLAYERS]

    issued = exchange(application, answer["code"][0], verifier)
    assert issued.status_code == 200, issued.content
    assert issued.json()["scope"] == PLAYERS
    renewed = refresh(application, issued.json()["refresh_token"])
    assert renewed.status_code == 200, renewed.content
    replay = refresh(application, issued.json()["refresh_token"])
    assert replay.json()["error"] == "invalid_grant"
    ended = refresh(application, renewed.json()["refresh_token"])
    assert ended.json()["error"] == "invalid_grant"

    # Connected again, then the assistant ends its own access.
    code, verifier = stored_code(application, account=player.account)
    again = exchange(application, code, verifier).json()
    revoked = post(application, REVOKE_URL, token=again["refresh_token"])
    assert revoked.status_code == 200
    assert refresh(application, again["refresh_token"]).status_code == 400
    assert not AccessToken.objects.filter(token=again["access_token"]).exists()


def test_a_player_sees_a_connected_assistant_and_removes_it() -> None:
    application = assistant_application(name="Made-up Assistant")
    player = PlayerFactory.create()
    browser = signed_in(player.account)
    page = browser.get(authorize_url(application, scope=PLAYERS))
    assert approve(browser, consent_handle(page)).status_code == 200
    stored_tokens(application, account=player.account)

    listed = browser.get("/api/v1/me/linked-apps")

    assert listed.status_code == 200, listed.content
    assert "Made-up Assistant" in listed.content.decode()
    assert live_tokens(application) == 2
    removed = browser.delete(
        f"/api/v1/me/linked-apps/{application.client_id}", headers=csrf_header(browser)
    )
    assert removed.status_code == 204, removed.content
    assert live_tokens(application) == 0
