"""An AI assistant's connection ends 90 days after the player allowed it
(issue #944, ADR 0191).

However often its tokens are refreshed, and whatever else the player allows
meanwhile. No access token outlives it. Platforms have no such end. The age
of a connection is made up by moving its stored start.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauthlib.common import Request  # type: ignore[import-untyped]

from apps.accounts.tests.factories import UserFactory
from apps.partners import assistant_connections
from apps.partners.linked_apps import (
    LinkedAppNotFound,
    linked_app_scopes,
    linked_apps,
    revoke_linked_app,
)
from apps.partners.models import AssistantConnection, LinkConsent, PartnerApplication
from apps.partners.oauth import ClientNotAuthenticated, PartnerOAuth2Validator
from apps.partners.player_tokens import live_player_tokens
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
from apps.partners.tests.factories import assistant_application, linking_application
from apps.partners.tests.linking_flow import (
    TOKEN_URL,
    approved_code,
    player_tokens,
    signed_in,
)
from apps.partners.tests.linking_flow import refresh as platform_refresh
from apps.partners.throttles import live_assistant_bucket
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

LIFETIME = timedelta(days=90)
HOUR = 3600


@pytest.fixture(autouse=True)
def _fresh_limits() -> None:
    cache.clear()


@pytest.fixture
def assistant() -> PartnerApplication:
    return assistant_application()


def _connect(application: PartnerApplication, account: Any) -> dict[str, Any]:
    """Sign in, allow the assistant, and exchange the code."""
    code, verifier = approved_code(signed_in(account), application, SCOPE)
    response = exchange(application, code, verifier)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def _ago(**left: Any) -> datetime:
    """A start that leaves a connection this much time."""
    return timezone.now() - LIFETIME + timedelta(**left)


def _refused(response: Any) -> None:
    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_grant"


def _token_rows() -> list[Any]:
    return [
        list(model.objects.order_by("pk").values())
        for model in (AccessToken, RefreshToken, AssistantConnection)
    ]


# What starts a connection.


def test_a_connection_dates_from_when_the_player_allowed_it(
    assistant: PartnerApplication,
) -> None:
    account = PlayerFactory.create().account
    code, verifier = approved_code(signed_in(account), assistant, SCOPE)
    allowed = timezone.now() - timedelta(seconds=40)
    Grant.objects.filter(code=code).update(created=allowed)

    assert exchange(assistant, code, verifier).status_code == 200

    row = AssistantConnection.objects.get()
    assert row.allowed_at == allowed
    assert row.token_family == RefreshToken.objects.get().token_family


def test_refreshes_never_move_the_end(assistant: PartnerApplication) -> None:
    tokens = _connect(assistant, PlayerFactory.create().account)
    before = AssistantConnection.objects.values().get()

    raw = tokens["refresh_token"]
    for _ in range(3):
        response = refresh(assistant, raw)
        assert response.status_code == 200, response.content
        assert response.json()["expires_in"] == HOUR
        raw = response.json()["refresh_token"]

    assert AssistantConnection.objects.values().get() == before


def test_a_new_sign_in_leaves_the_end_of_an_earlier_one(
    assistant: PartnerApplication,
) -> None:
    account = PlayerFactory.create().account
    first = _connect(assistant, account)
    AssistantConnection.objects.update(allowed_at=_ago(minutes=10))
    before = AssistantConnection.objects.values().get()

    _connect(assistant, account)

    assert AssistantConnection.objects.count() == 2
    assert AssistantConnection.objects.values().get(pk=before["id"]) == before
    assert refresh(assistant, first["refresh_token"]).json()["expires_in"] <= 600


def test_an_exchange_over_the_assistants_limit_starts_none(
    assistant: PartnerApplication, settings: Any
) -> None:
    settings.OAUTH_ASSISTANT_THROTTLE_PER_MINUTE = 0
    code, verifier = stored_code(assistant)

    assert exchange(assistant, code, verifier).status_code == 429

    assert not AssistantConnection.objects.exists()


# Its end.


def test_an_access_token_never_outlives_its_connection(
    assistant: PartnerApplication,
) -> None:
    allowed = _ago(minutes=10)
    _, raw = stored_tokens(assistant, allowed_at=allowed)

    response = refresh(assistant, raw)

    assert response.status_code == 200, response.content
    assert 590 <= response.json()["expires_in"] <= 600
    token = AccessToken.objects.get()
    assert token.expires <= allowed + LIFETIME


def test_the_stored_expiry_is_cut_to_the_microsecond(
    assistant: PartnerApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even when the seconds left are read a moment before they are used."""
    allowed = _ago(minutes=10)
    _, raw = stored_tokens(assistant, allowed_at=allowed)
    monkeypatch.setattr(assistant_connections, "seconds_left", lambda allowed_at: 900)

    assert refresh(assistant, raw).status_code == 200

    assert AccessToken.objects.get().expires == allowed + LIFETIME


@pytest.mark.parametrize("left", [{"seconds": 0}, {"milliseconds": 900}, {"days": -5}])
def test_an_ended_connection_gets_no_token(
    assistant: PartnerApplication, left: dict[str, int]
) -> None:
    _, raw = stored_tokens(assistant, allowed_at=_ago(**left))
    before = _token_rows()

    _refused(refresh(assistant, raw))

    assert _token_rows() == before


def test_a_token_with_no_connection_is_refused(assistant: PartnerApplication) -> None:
    _, raw = stored_tokens(assistant)
    AssistantConnection.objects.all().delete()
    before = _token_rows()

    _refused(refresh(assistant, raw))

    assert _token_rows() == before


def test_a_token_with_no_family_is_refused(assistant: PartnerApplication) -> None:
    _, raw = stored_tokens(assistant)
    RefreshToken.objects.update(token_family=None)

    _refused(refresh(assistant, raw))


def test_a_replay_ends_the_family_of_an_ended_connection(
    assistant: PartnerApplication,
) -> None:
    tokens = _connect(assistant, PlayerFactory.create().account)
    assert refresh(assistant, tokens["refresh_token"]).status_code == 200
    AssistantConnection.objects.update(allowed_at=_ago(days=-1))

    _refused(refresh(assistant, tokens["refresh_token"]))

    assert not RefreshToken.objects.filter(revoked__isnull=True).exists()
    assert not AccessToken.objects.exists()


def test_a_save_with_no_noted_start_stores_nothing(
    assistant: PartnerApplication,
) -> None:
    """Also when the client sends a parameter of that name."""
    sent = {
        "grant_type": "refresh_token",
        "resource": ASSISTANT_RESOURCE,
        "open_allowed_at": timezone.now().isoformat(),
    }
    request = Request(TOKEN_URL, "POST", body=urlencode(sent))
    validator = PartnerOAuth2Validator()
    assert validator.authenticate_client_id(assistant.client_id, request)
    request.user = UserFactory.create()

    with pytest.raises(ClientNotAuthenticated):
        validator.save_bearer_token(
            {"access_token": "made-up", "refresh_token": "made-up", "scope": SCOPE},
            request,
        )

    assert not AccessToken.objects.exists()


# A platform.


def test_a_platform_has_no_connection_and_no_end() -> None:
    application = linking_application()
    account = PlayerFactory.create().account
    tokens = player_tokens(application, account)
    RefreshToken.objects.update(created=_ago(days=-100))

    renewed = platform_refresh(application, tokens["refresh_token"])

    assert renewed.status_code == 200, renewed.content
    assert renewed.json()["expires_in"] == HOUR
    assert not AssistantConnection.objects.exists()
    AccessToken.objects.update(expires=timezone.now() - timedelta(days=1))
    assert live_player_tokens(account.pk, timezone.now()).count() == 1


# What else reads whether a connection is live.


def _expired_but_refreshable(
    application: PartnerApplication, account: Any, allowed_at: datetime
) -> str:
    _, raw = stored_tokens(application, account=account, allowed_at=allowed_at)
    AccessToken.objects.update(expires=timezone.now() - timedelta(minutes=1))
    return raw


def test_a_refresh_token_is_live_only_while_its_connection_is(
    assistant: PartnerApplication,
) -> None:
    account = PlayerFactory.create().account
    raw = _expired_but_refreshable(assistant, account, _ago(days=1))
    data = {
        "grant_type": "refresh_token",
        "client_id": assistant.client_id,
        "refresh_token": raw,
    }

    assert live_player_tokens(account.pk, timezone.now()).count() == 1
    assert live_assistant_bucket(data) == f"{assistant.pk}:{account.pk}"

    AssistantConnection.objects.update(allowed_at=_ago(seconds=0))

    assert not live_player_tokens(account.pk, timezone.now()).exists()
    with CaptureQueriesContext(connection) as queries:
        assert live_assistant_bucket(data) is None
    assert len(queries) == 1


def test_an_ended_connection_leaves_the_linked_apps(
    assistant: PartnerApplication,
) -> None:
    account = PlayerFactory.create().account
    _connect(assistant, account)
    assert [item.application for item in linked_apps(account)] == [assistant.client_id]

    AccessToken.objects.update(expires=timezone.now() - timedelta(minutes=1))
    AssistantConnection.objects.update(allowed_at=_ago(seconds=0))

    assert LinkConsent.objects.filter(account=account).exists()
    assert linked_apps(account) == []
    with CaptureQueriesContext(connection) as queries:
        assert linked_app_scopes(account.pk, assistant.pk) == frozenset()
    assert len(queries) == 1


def test_an_ended_connection_cannot_be_removed(assistant: PartnerApplication) -> None:
    account = PlayerFactory.create().account
    _connect(assistant, account)
    AccessToken.objects.all().delete()

    with pytest.raises(LinkedAppNotFound):
        revoke_linked_app(account, assistant.client_id)


def test_an_allowed_assistant_is_linked_before_it_exchanges_its_code(
    assistant: PartnerApplication,
) -> None:
    account = PlayerFactory.create().account
    approved_code(signed_in(account), assistant, SCOPE)

    assert [item.scopes for item in linked_apps(account)] == [[SCOPE]]


def test_linked_at_is_the_last_time_the_player_allowed_it(
    assistant: PartnerApplication,
) -> None:
    account = PlayerFactory.create().account
    approved = timezone.now() - timedelta(days=60)
    PartnerApplication.objects.update(linking_approved_at=approved)
    _connect(assistant, account)
    LinkConsent.objects.update(
        first_granted_at=timezone.now() - timedelta(days=30),
        granted_at=timezone.now() - timedelta(days=30),
    )
    again = timezone.now()

    _connect(assistant, account)

    consent = LinkConsent.objects.get()
    assert consent.first_granted_at == consent.granted_at >= again
    assert linked_apps(account)[0].linked_at == consent.granted_at


# The rule itself.


def test_a_family_with_no_row_is_not_live() -> None:
    assert assistant_connections.allowed_at(uuid.uuid4()) is None
    assert assistant_connections.allowed_at(None) is None
