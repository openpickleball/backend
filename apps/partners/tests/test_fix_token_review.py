"""Review round 1 on Log in with OPEN (issue #75): the token endpoint.

- A client credentials request is judged by its grant type, never by a
  ``response_type`` added to it.
- A token save rereads the application: a player token is stored only
  while the application may still link, and a client credentials token
  only while it is approved. A withdrawal, suspension, or revocation that
  commits between validation and save leaves no live token (the race is
  made deterministic by running it right after validation).
- A code exchange locks the grant row, so two exchanges of one code never
  both store a token pair.

Secrets, codes, and tokens are made up.
"""

import base64
import hashlib
import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)

from apps.accounts.tests.factories import UserFactory
from apps.partners.approval import (
    revoke_application,
    suspend_application,
    withdraw_linking,
)
from apps.partners.models import PartnerApplication
from apps.partners.oauth import PartnerOAuth2Validator
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    linking_application,
    reviewer,
)

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()
TOKEN_URL = "/oauth/token/"
REASON = "Made-up review reason."


def _basic(application: PartnerApplication) -> str:
    pair = f"{application.client_id}:{LINKING_SECRET}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def _post(application: PartnerApplication, **data: str) -> Any:
    return Client().post(
        TOKEN_URL, data, headers={"Authorization": _basic(application)}
    )


def _grant(application: PartnerApplication) -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    code = secrets.token_urlsafe(32)
    Grant.objects.create(
        application=application,
        user=UserFactory.create(),
        code=code,
        expires=timezone.now() + timedelta(seconds=60),
        redirect_uri=LINKING_REDIRECT_URI,
        scope="profile:read ratings:read",
        code_challenge=challenge,
        code_challenge_method="S256",
    )
    return code, verifier


def _exchange(application: PartnerApplication, code: str, verifier: str) -> Any:
    return _post(
        application,
        grant_type="authorization_code",
        code=code,
        redirect_uri=LINKING_REDIRECT_URI,
        code_verifier=verifier,
    )


def _refresh_token(application: PartnerApplication) -> str:
    code, verifier = _grant(application)
    response = _exchange(application, code, verifier)
    assert response.status_code == 200, response.content
    return str(response.json()["refresh_token"])


# Finding 2: an injected response_type


def test_client_credentials_with_response_type_code_keeps_the_scope_set() -> None:
    application = linking_application(ScopeSet.READ_ONLY)

    response = _post(
        application,
        grant_type="client_credentials",
        scope="profile:read",
        response_type="code",
    )

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_scope"
    assert not AccessToken.objects.exists()


def test_client_credentials_with_response_type_code_gets_its_scope_set() -> None:
    application = linking_application(ScopeSet.SUBMITTER)

    response = _post(
        application,
        grant_type="client_credentials",
        scope="matches:write",
        response_type="code",
    )

    assert response.status_code == 200, response.content
    assert response.json()["scope"] == "matches:write"


# Finding 6: a review that commits between validation and save


def _withdraw(application: PartnerApplication) -> None:
    withdraw_linking(application, actor=reviewer(), reason=REASON)


def _suspend(application: PartnerApplication) -> None:
    suspend_application(application, actor=reviewer(), reason=REASON)


def _revoke(application: PartnerApplication) -> None:
    revoke_application(application, actor=reviewer(), reason=REASON)


REVIEWS = [_withdraw, _suspend, _revoke]


def _after(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    review: Callable[[PartnerApplication], None],
    application: PartnerApplication,
) -> None:
    """Run ``review`` once the validator's ``method`` has passed."""
    original = getattr(PartnerOAuth2Validator, method)
    done: list[bool] = []

    def racing(self: PartnerOAuth2Validator, *args: Any, **kwargs: Any) -> Any:
        passed = original(self, *args, **kwargs)
        if passed and not done:
            done.append(True)
            review(PartnerApplication.objects.get(pk=application.pk))
        return passed

    monkeypatch.setattr(PartnerOAuth2Validator, method, racing)


def _no_live_player_token() -> None:
    assert not AccessToken.objects.filter(user__isnull=False).exists()
    assert not RefreshToken.objects.filter(revoked__isnull=True).exists()


@pytest.mark.parametrize("review", REVIEWS)
def test_a_refresh_racing_a_review_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, review: Callable[[PartnerApplication], None]
) -> None:
    application = linking_application()
    raw = _refresh_token(application)
    _after(monkeypatch, "validate_refresh_token", review, application)

    response = _post(application, grant_type="refresh_token", refresh_token=raw)

    assert response.status_code == 401, response.content
    assert response.json()["error"] == "invalid_client"
    _no_live_player_token()


@pytest.mark.parametrize("review", REVIEWS)
def test_a_code_exchange_racing_a_review_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, review: Callable[[PartnerApplication], None]
) -> None:
    application = linking_application()
    code, verifier = _grant(application)
    # After the code checks: a review deletes the grant row, which a later
    # read of it would miss.
    _after(monkeypatch, "confirm_redirect_uri", review, application)

    response = _exchange(application, code, verifier)

    assert response.status_code == 401, response.content
    assert response.json()["error"] == "invalid_client"
    _no_live_player_token()


@pytest.mark.parametrize("review", [_suspend, _revoke])
def test_client_credentials_racing_a_suspension_store_nothing(
    monkeypatch: pytest.MonkeyPatch, review: Callable[[PartnerApplication], None]
) -> None:
    application = linking_application()
    _after(monkeypatch, "authenticate_client", review, application)

    response = _post(application, grant_type="client_credentials", scope="ratings:read")

    assert response.status_code == 401, response.content
    assert response.json()["error"] == "invalid_client"
    assert not AccessToken.objects.exists()


def test_client_credentials_racing_a_withdrawal_still_get_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = linking_application()
    _after(monkeypatch, "authenticate_client", _withdraw, application)

    response = _post(application, grant_type="client_credentials", scope="ratings:read")

    assert response.status_code == 200, response.content


# Finding 7: one exchange per code


def test_a_code_exchange_locks_the_grant_row() -> None:
    application = linking_application()
    code, verifier = _grant(application)
    table = Grant._meta.db_table

    with CaptureQueriesContext(connection) as captured:
        response = _exchange(application, code, verifier)

    assert response.status_code == 200, response.content
    locked = [
        query["sql"]
        for query in captured.captured_queries
        if table in query["sql"] and "FOR UPDATE" in query["sql"]
    ]
    assert locked


def test_the_token_endpoint_runs_in_one_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = linking_application()
    code, verifier = _grant(application)
    seen: list[bool] = []
    original = PartnerOAuth2Validator.validate_code

    def watching(self: PartnerOAuth2Validator, *args: Any, **kwargs: Any) -> bool:
        seen.append(connection.in_atomic_block)
        result: bool = original(self, *args, **kwargs)
        return result

    monkeypatch.setattr(PartnerOAuth2Validator, "validate_code", watching)
    # The test case's own transaction makes every block atomic, so count
    # savepoint depth instead: one more level than the test's own.
    depth_outside = len(connection.savepoint_ids)
    depths: list[int] = []

    def depth(self: PartnerOAuth2Validator, *args: Any, **kwargs: Any) -> bool:
        depths.append(len(connection.savepoint_ids))
        return watching(self, *args, **kwargs)

    monkeypatch.setattr(PartnerOAuth2Validator, "validate_code", depth)

    assert _exchange(application, code, verifier).status_code == 200
    assert depths
    assert depths[0] > depth_outside
