"""An AI assistant at the token and revoke endpoints (issue #942, ADR 0159).

An approved assistant is OPEN's only client with no secret. It exchanges
a code (PKCE S256), refreshes, and revokes its own tokens with its client
id alone, and nothing else: any secret, any other grant, and any client
that is not an approved assistant is refused, as every public client was
before. The save reads the application again under its lock, so an
approval that ended meanwhile leaves no token. Codes, secrets, and tokens
are made up.
"""

import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import pytest
from django.db import connection
from django.test import Client
from oauthlib.common import Request  # type: ignore[import-untyped]

from apps.accounts.tests.factories import UserFactory
from apps.partners import approval
from apps.partners.approval import (
    revoke_application,
    suspend_application,
    withdraw_linking,
)
from apps.partners.models import PartnerApplication
from apps.partners.oauth import (
    _ASSISTANT_CLIENT,
    _MATCHED_HASH,
    ClientNotAuthenticated,
    PartnerOAuth2Validator,
)
from apps.partners.scopes import ScopeSet
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    SCOPE,
    AccessToken,
    Grant,
    RefreshToken,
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
    approve,
    approve_linking,
    approved_application,
    assistant_application,
    linking_application,
    mark_assistant,
    reviewable_application,
    reviewer,
)
from apps.partners.tests.linking_flow import TOKEN_URL, basic_auth
from apps.partners.views import DEVICE_CODE_GRANT

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."
PUBLIC = PartnerApplication.CLIENT_PUBLIC


def _refused(response: Any, status: int = 401, error: str = "invalid_client") -> None:
    assert response.status_code == status, response.content
    assert response.json()["error"] == error
    assert "access_token" not in response.json()


# What an approved assistant can do.


def test_an_assistant_exchanges_a_code_with_no_secret() -> None:
    application = assistant_application()
    account = UserFactory.create()
    code, verifier = stored_code(application, account=account)

    response = exchange(application, code, verifier)

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["scope"] == SCOPE
    assert body["refresh_token"]
    token = AccessToken.objects.get(application=application)
    assert token.user_id == account.pk
    assert token.scope == SCOPE
    # Once only.
    _refused(exchange(application, code, verifier), 400, "invalid_grant")


def test_an_assistant_refreshes_with_no_secret_and_a_replay_ends_it() -> None:
    application = assistant_application()
    code, verifier = stored_code(application)
    first = exchange(application, code, verifier).json()["refresh_token"]

    response = refresh(application, first)

    assert response.status_code == 200, response.content
    assert response.json()["scope"] == SCOPE
    second = response.json()["refresh_token"]
    assert second != first
    _refused(refresh(application, first), 400, "invalid_grant")
    _refused(refresh(application, second), 400, "invalid_grant")


@pytest.mark.parametrize("hint", ["access_token", "refresh_token", None])
def test_an_assistant_revokes_its_own_token_with_no_secret(hint: str | None) -> None:
    application = assistant_application()
    access, raw = stored_tokens(application)
    token = access if hint == "access_token" else raw
    data = {"token": token} | ({"token_type_hint": hint} if hint else {})

    response = post(application, REVOKE_URL, **data)

    assert response.status_code == 200, response.content
    assert live_tokens(application) == 0


# PKCE.


@pytest.mark.parametrize("method", ["plain", ""])
def test_a_code_without_an_s256_challenge_is_refused(method: str) -> None:
    application = assistant_application()
    code, verifier = stored_code(application, method=method)

    _refused(exchange(application, code, verifier), 400, "invalid_grant")


def test_a_wrong_verifier_is_refused() -> None:
    application = assistant_application()
    code, _ = stored_code(application)
    _, other = stored_code(application)

    _refused(exchange(application, code, other), 400, "invalid_grant")


def test_a_missing_verifier_is_refused() -> None:
    application = assistant_application()
    code, _ = stored_code(application)

    _refused(exchange(application, code, None), 400, "invalid_request")
    assert live_tokens(application) == 0


def test_another_redirect_uri_is_refused() -> None:
    application = assistant_application()
    code, verifier = stored_code(application)

    response = exchange(
        application, code, verifier, redirect_uri=f"{LINKING_REDIRECT_URI}/other"
    )

    assert response.status_code == 400
    assert live_tokens(application) == 0


# Any secret at all, and any grant but the two.


@pytest.mark.parametrize("secret", [LINKING_SECRET, "made-up-wrong-secret", ""])
def test_an_assistant_that_sends_a_secret_is_refused(secret: str) -> None:
    """Its own stored one included: it has none that works."""
    application = assistant_application()
    basic = basic_auth(application.client_id, secret)
    code, verifier = stored_code(application)
    _, raw = stored_tokens(application)
    before = live_tokens(application)

    _refused(exchange(application, code, verifier, client_secret=secret))
    _refused(exchange(application, code, verifier, authorization=basic))
    _refused(refresh(application, raw, client_secret=secret))
    _refused(refresh(application, raw, authorization=basic))
    _refused(post(application, REVOKE_URL, token=raw, client_secret=secret))
    _refused(post(application, REVOKE_URL, token=raw, authorization=basic))

    assert live_tokens(application) == before
    assert Grant.objects.filter(code=code).exists()


@pytest.mark.parametrize("authorization", ["Basic", "basic Og==", "Basic %%%"])
def test_a_broken_or_differently_written_basic_header_is_a_secret(
    authorization: str,
) -> None:
    application = assistant_application()
    code, verifier = stored_code(application)

    _refused(exchange(application, code, verifier, authorization=authorization))


def test_a_repeated_secret_whose_last_value_is_blank_is_a_secret() -> None:
    application = assistant_application()
    code, verifier = stored_code(application)

    response = Client().post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "client_id": application.client_id,
            "client_secret": [LINKING_SECRET, ""],
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": LINKING_REDIRECT_URI,
        },
    )

    _refused(response)


@pytest.mark.parametrize("with_secret", [True, False])
@pytest.mark.parametrize(
    "grant",
    [
        {"grant_type": "client_credentials", "scope": SCOPE},
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        {"grant_type": DEVICE_CODE_GRANT, "device_code": "made-up"},
        {"grant_type": "client_credentials", "scope": SCOPE, "code": "made-up"},
    ],
)
def test_no_other_grant_is_open_to_an_assistant(
    grant: dict[str, str], with_secret: bool
) -> None:
    application = assistant_application()
    secret = {"client_secret": LINKING_SECRET} if with_secret else {}

    response = post(application, **grant, **secret)

    assert response.status_code in (400, 401), response.content
    assert "access_token" not in response.json()
    assert not AccessToken.objects.exists()


@pytest.mark.parametrize("grant_type", ["password", "implicit", "", "openid"])
def test_no_unknown_grant_is_open_to_an_assistant(grant_type: str) -> None:
    account = UserFactory.create(password="made-up-password-for-tests")
    application = assistant_application()

    response = post(
        application,
        grant_type=grant_type,
        username=account.email,
        password="made-up-password-for-tests",
        scope=SCOPE,
    )

    assert response.status_code in (400, 401), response.content
    assert not AccessToken.objects.exists()


# A client with no secret that is not an approved assistant.


def _public_unapproved() -> PartnerApplication:
    return reviewable_application(client_type=PUBLIC)


def _public_approved() -> PartnerApplication:
    return approved_application(client_type=PUBLIC)


def _public_linking() -> PartnerApplication:
    return linking_application(client_type=PUBLIC)


def _assistant_unapproved() -> PartnerApplication:
    return assistant_application(approved=False)


def _assistant_without_linking() -> PartnerApplication:
    return assistant_application(linking=False)


def _suspend(application: PartnerApplication) -> None:
    suspend_application(application, actor=reviewer(), reason=REASON)


def _revoke(application: PartnerApplication) -> None:
    revoke_application(application, actor=reviewer(), reason=REASON)


def _withdraw(application: PartnerApplication) -> None:
    withdraw_linking(application, actor=reviewer(), reason=REASON)


def _ended(
    review: Callable[[PartnerApplication], None],
) -> Callable[[], PartnerApplication]:
    def make() -> PartnerApplication:
        application = assistant_application()
        review(application)
        return application

    return make


def _assistant_in_the_sandbox() -> PartnerApplication:
    application = assistant_application()
    application.is_sandbox = True
    application.save(update_fields=["is_sandbox"])
    return application


NOT_ALLOWED = [
    pytest.param(_public_unapproved, id="public, unapproved"),
    pytest.param(_public_approved, id="public, approved"),
    pytest.param(_public_linking, id="public, approved for Log in with OPEN"),
    pytest.param(linking_application, id="platform without its secret"),
    pytest.param(_assistant_unapproved, id="assistant, unapproved"),
    pytest.param(_assistant_without_linking, id="assistant, production only"),
    pytest.param(_assistant_in_the_sandbox, id="assistant, sandbox"),
    pytest.param(_ended(_suspend), id="assistant, suspended"),
    pytest.param(_ended(_revoke), id="assistant, revoked"),
    pytest.param(_ended(_withdraw), id="assistant, withdrawn"),
]


@pytest.mark.parametrize("make", NOT_ALLOWED)
@pytest.mark.parametrize("scope", [SCOPE, "ratings:read"])
def test_any_other_client_with_no_secret_is_refused(
    make: Callable[[], PartnerApplication], scope: str
) -> None:
    """A code and tokens are stored for it, as if it had once been let in."""
    application = make()
    code, verifier = stored_code(application, scope)
    access, raw = stored_tokens(application, scope)
    before = live_tokens(application)

    _refused(exchange(application, code, verifier))
    _refused(refresh(application, raw))
    _refused(post(application, grant_type="client_credentials", scope=scope))
    _refused(post(application, REVOKE_URL, token=access))
    _refused(post(application, REVOKE_URL, token=raw))
    for grant_type in ("password", DEVICE_CODE_GRANT):
        refused = post(application, grant_type=grant_type, device_code="made-up")
        assert refused.status_code in (400, 401)

    assert live_tokens(application) == before


def test_an_unknown_or_missing_client_id_is_refused() -> None:
    code, verifier = stored_code(assistant_application())
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": LINKING_REDIRECT_URI,
    }

    for client in ({}, {"client_id": ""}, {"client_id": "made-up"}):
        _refused(Client().post(TOKEN_URL, {**data, **client}))


def test_an_assistants_id_in_the_query_is_refused() -> None:
    application = assistant_application()
    code, verifier = stored_code(application)

    response = Client().post(
        f"{TOKEN_URL}?client_id={application.client_id}",
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": LINKING_REDIRECT_URI,
        },
    )

    _refused(response, 400, "invalid_request")


# One client using another's code or token.


@pytest.mark.parametrize("other", [assistant_application, linking_application])
def test_an_assistant_cannot_use_another_clients_code_or_token(
    other: Callable[[], PartnerApplication],
) -> None:
    owner, thief = other(), assistant_application()
    scope = SCOPE if owner.is_assistant else "ratings:read"
    code, verifier = stored_code(owner, scope)
    access, raw = stored_tokens(owner, scope)

    _refused(exchange(thief, code, verifier), 400, "invalid_grant")
    _refused(refresh(thief, raw), 400, "invalid_grant")
    # RFC 7009: the answer never says whether the token exists.
    assert post(thief, REVOKE_URL, token=access).status_code == 200
    assert post(thief, REVOKE_URL, token=raw).status_code == 200

    assert live_tokens(owner) == 2
    assert live_tokens(thief) == 0
    assert Grant.objects.filter(code=code).exists()


def test_a_platform_cannot_use_an_assistants_code_or_token() -> None:
    owner, thief = assistant_application(), linking_application()
    basic = basic_auth(thief.client_id)
    code, verifier = stored_code(owner)
    _, raw = stored_tokens(owner)

    _refused(exchange(thief, code, verifier, authorization=basic), 400, "invalid_grant")
    _refused(refresh(thief, raw, authorization=basic), 400, "invalid_grant")
    # Its own secret with the assistant's id in the body: oauthlib finds two
    # clients named.
    _refused(exchange(owner, code, verifier, authorization=basic), 400, "server_error")
    assert live_tokens(owner) == 2


# The save's own checks.


def test_a_save_without_a_checked_client_is_refused() -> None:
    """Every path to a token must have passed a secret or the check of an
    assistant's id; a parameter that names the mark is not the mark."""
    application = assistant_application()
    body = {
        "grant_type": "refresh_token",
        _MATCHED_HASH: application.client_secret,
        _ASSISTANT_CLIENT: str(application.pk),
    }
    request = Request(TOKEN_URL, "POST", body=urlencode(body))
    request.client = application

    with pytest.raises(ClientNotAuthenticated):
        PartnerOAuth2Validator().save_bearer_token(
            {"access_token": "made-up", "scope": SCOPE}, request
        )

    assert not AccessToken.objects.exists()


def test_a_checked_id_never_saves_another_grants_token() -> None:
    application = assistant_application()
    validator = PartnerOAuth2Validator()
    request = Request(TOKEN_URL, "POST", body="grant_type=refresh_token")
    assert validator.authenticate_client_id(application.client_id, request)
    request.grant_type = "client_credentials"

    with pytest.raises(ClientNotAuthenticated):
        validator.save_bearer_token(
            {"access_token": "made-up", "scope": SCOPE}, request
        )


def test_the_check_of_the_id_does_not_rest_on_the_caller() -> None:
    """``authenticate_client_id`` refuses by itself what
    ``client_authentication_required`` would have sent elsewhere."""
    validator = PartnerOAuth2Validator()
    assistant = assistant_application()
    body = "grant_type=refresh_token"

    def allowed(application: PartnerApplication, **request: Any) -> bool:
        values = {"uri": TOKEN_URL, "http_method": "POST", "body": body, **request}
        return validator.authenticate_client_id(
            application.client_id, Request(**values)
        )

    assert allowed(assistant)
    assert allowed(assistant, uri=REVOKE_URL, body="token=made-up")
    assert not allowed(assistant, uri="/oauth/authorize/")
    assert not allowed(assistant, body="grant_type=client_credentials")
    assert not allowed(assistant, body=f"{body}&client_secret={LINKING_SECRET}")
    assert not allowed(
        assistant, headers={"HTTP_AUTHORIZATION": basic_auth(assistant.client_id)}
    )
    assert not allowed(linking_application())
    assert not allowed(linking_application(client_type=PUBLIC))
    assert not allowed(_assistant_without_linking())


# A review that commits while a request runs.

REVIEWS = [_withdraw, _suspend, _revoke]


def _after(
    monkeypatch: pytest.MonkeyPatch, method: str, act: Callable[[], object]
) -> None:
    """Run ``act`` once, after the validator's ``method`` has passed."""
    original = getattr(PartnerOAuth2Validator, method)
    done: list[bool] = []

    def racing(self: PartnerOAuth2Validator, *args: Any, **kwargs: Any) -> Any:
        passed = original(self, *args, **kwargs)
        if passed and not done:
            done.append(True)
            act()
        return passed

    monkeypatch.setattr(PartnerOAuth2Validator, method, racing)


@pytest.mark.parametrize("review", REVIEWS)
def test_an_exchange_racing_a_review_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, review: Callable[[PartnerApplication], None]
) -> None:
    application = assistant_application()
    code, verifier = stored_code(application)
    _after(
        monkeypatch,
        "confirm_redirect_uri",
        lambda: review(PartnerApplication.objects.get(pk=application.pk)),
    )

    _refused(exchange(application, code, verifier))

    assert live_tokens(application) == 0


@pytest.mark.parametrize("review", REVIEWS)
def test_a_refresh_racing_a_review_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, review: Callable[[PartnerApplication], None]
) -> None:
    application = assistant_application()
    _, raw = stored_tokens(application)
    _after(
        monkeypatch,
        "validate_refresh_token",
        lambda: review(PartnerApplication.objects.get(pk=application.pk)),
    )

    _refused(refresh(application, raw))

    assert live_tokens(application) == 0


def test_a_row_that_stopped_being_an_assistant_meanwhile_stores_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No service does this to an approved one (a raw write here): the
    save reads the kind again, so a platform never gets a token with no
    secret."""
    application = assistant_application()
    _, raw = stored_tokens(application)
    _after(
        monkeypatch,
        "validate_refresh_token",
        lambda: PartnerApplication.objects.filter(pk=application.pk).update(
            is_assistant=False, client_type=PartnerApplication.CLIENT_CONFIDENTIAL
        ),
    )

    _refused(refresh(application, raw))

    assert AccessToken.objects.filter(application=application).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("review", REVIEWS)
@pytest.mark.parametrize("grant", ["code", "refresh"])
@pytest.mark.parametrize("when", ["before the locks", "under the locks"])
def test_a_review_in_another_transaction_leaves_no_token(
    monkeypatch: pytest.MonkeyPatch,
    review: Callable[[PartnerApplication], None],
    grant: str,
    when: str,
) -> None:
    """The review runs in its own thread and transaction. Started before
    the request's locks it commits first, and the request is refused.
    Started under them it waits for the token, then ends it."""
    # A committed Audit Event could not be flushed after the test.
    monkeypatch.setattr(approval, "record_event", lambda **kwargs: None)
    application = assistant_application()
    code, verifier = stored_code(application)
    _, raw = stored_tokens(application)
    errors: list[BaseException] = []

    def run() -> None:
        try:
            review(PartnerApplication.objects.get(pk=application.pk))
        except BaseException as error:  # reported below
            errors.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)

    def act() -> None:
        thread.start()
        # Under the locks it cannot finish yet: wait only a moment.
        thread.join(10 if when == "before the locks" else 0.5)
        assert thread.is_alive() is (when == "under the locks")

    under = "validate_refresh_token" if grant == "refresh" else "confirm_redirect_uri"
    method = "authenticate_client_id" if when == "before the locks" else under
    _after(monkeypatch, method, act)

    if grant == "code":
        response = exchange(application, code, verifier)
    else:
        response = refresh(application, raw)
    thread.join(20)

    assert not thread.is_alive()
    assert errors == []
    if when == "before the locks":
        assert response.status_code in (400, 401), response.content
    else:
        assert response.status_code == 200, response.content
    assert live_tokens(application) == 0
    assert not RefreshToken.objects.filter(
        application=application, revoked__isnull=True
    ).exists()


@pytest.mark.parametrize("review", REVIEWS)
def test_ending_an_assistant_ends_every_players_tokens(
    review: Callable[[PartnerApplication], None],
) -> None:
    application, other = assistant_application(), assistant_application()
    pairs = [stored_tokens(application) for _ in range(2)]
    stored_tokens(other)

    review(application)

    assert live_tokens(application) == 0
    for _access, raw in pairs:
        _refused(refresh(application, raw))
    assert live_tokens(other) == 2


# What did not change.


def test_a_platform_still_uses_its_secret() -> None:
    application = linking_application(ScopeSet.READ_ONLY)
    basic = basic_auth(application.client_id)
    code, verifier = stored_code(application, "ratings:read")

    issued = exchange(application, code, verifier, authorization=basic)
    assert issued.status_code == 200, issued.content
    refreshed = refresh(
        application, issued.json()["refresh_token"], client_secret=LINKING_SECRET
    )
    assert refreshed.status_code == 200, refreshed.content
    own = post(
        application,
        grant_type="client_credentials",
        scope="ratings:read",
        client_secret=LINKING_SECRET,
    )
    assert own.status_code == 200, own.content


def test_a_marked_application_needs_both_approvals() -> None:
    """Step by step, from the mark on: nothing before the last one."""
    application = mark_assistant(
        reviewable_application(redirect_uris=LINKING_REDIRECT_URI)
    )
    _, raw = stored_tokens(application)

    _refused(refresh(application, raw))
    approve(application, ScopeSet.NONE)
    _refused(refresh(application, raw))
    approve_linking(application)
    assert refresh(application, raw).status_code == 200
