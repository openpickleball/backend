"""The per-application throttle on partner operations (issue #119).

``partner_throttle`` counts a ``PartnerAuth`` request under its Partner
Application, never its token or an Account, in a minute and a day window
from settings. An Account request on an operation that also takes
``account_auth`` spends that Account's one budget instead. These tests
mount placeholders on their own API and URLconf, as ``test_auth.py``
does, so each case has an operation of its own shape. Tokens are made
up.
"""

import secrets
import uuid
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.http import HttpRequest
from django.test import Client, override_settings
from django.urls import include, path
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.partners.auth import PartnerAuth
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import approved_application, linking_application
from config.api import OpenNinjaAPI
from config.auth import account_auth
from config.throttling import (
    FALLBACK_BUCKET,
    PartnerThrottle,
    account_throttle,
    partner_bucket,
    partner_throttle,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = [pytest.mark.django_db, pytest.mark.urls(__name__)]

AccessToken = get_access_token_model()

DAY = 86_400
# Eight hours into a UTC day, on a minute boundary: far from either edge.
START = 20_833 * DAY + 8 * 3_600

_api = OpenNinjaAPI(urls_namespace=f"test-partner-throttle-{uuid.uuid4().hex}")


@_api.get(
    "/read",
    auth=PartnerAuth(scopes=[Scope.RATINGS_READ]),
    throttle=partner_throttle,
    operation_id="placeholder_throttled_read",
)
def read(request: HttpRequest) -> dict[str, bool]:
    return {"ok": True}


@_api.get(
    "/write",
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    throttle=partner_throttle,
    operation_id="placeholder_throttled_write",
)
def write(request: HttpRequest) -> dict[str, bool]:
    return {"ok": True}


@_api.get(
    "/either",
    auth=[*account_auth, PartnerAuth(scopes=[Scope.RATINGS_READ])],
    throttle=partner_throttle,
    operation_id="placeholder_throttled_either",
)
def either(request: HttpRequest) -> dict[str, bool]:
    return {"ok": True}


urlpatterns = [path("partner-test/", _api.urls), path("", include("config.urls"))]

READ = "/partner-test/read"
WRITE = "/partner-test/write"
EITHER = "/partner-test/either"
ME = "/api/v1/accounts/me"
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
LOW = {"API_PARTNER_THROTTLE_PER_MINUTE": 2, "API_PARTNER_THROTTLE_PER_DAY": 100}


class _Clock:
    def __init__(self) -> None:
        self.now = float(START)

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Clock]:
    """A cleared cache and a fixed clock, so no window edge resets a count."""
    cache.clear()
    pinned = _Clock()
    monkeypatch.setattr(partner_throttle, "timer", pinned)
    monkeypatch.setattr(account_throttle, "timer", pinned)
    yield pinned
    cache.clear()


def _token(
    application: PartnerApplication | None,
    scope: str = "ratings:read matches:write",
    user: Any = None,
) -> tuple[str, Any]:
    """A made-up access token stored as django-oauth-toolkit stores one."""
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        user=user,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw, token


def _get(url: str, raw: str | None = None) -> "Response":
    headers = {} if raw is None else {"Authorization": f"Bearer {raw}"}
    return Client().get(url, headers=headers)


def _statuses(url: str, raw: str, count: int) -> list[int]:
    return [_get(url, raw).status_code for _ in range(count)]


# The bucket


def test_bucket_is_the_application_never_the_token_or_account() -> None:
    application = approved_application()
    account = UserFactory.create()
    _, first = _token(application, user=account)
    _, second = _token(application)

    assert partner_bucket(SimpleNamespace(auth=first)) == str(application.pk)  # type: ignore[arg-type]
    assert partner_bucket(SimpleNamespace(auth=second)) == str(application.pk)  # type: ignore[arg-type]


def test_a_request_without_an_access_token_has_no_partner_bucket() -> None:
    account = UserFactory.create()

    assert partner_bucket(SimpleNamespace(auth=account)) is None  # type: ignore[arg-type]
    assert partner_bucket(SimpleNamespace(auth=None)) is None  # type: ignore[arg-type]
    assert partner_bucket(SimpleNamespace()) is None  # type: ignore[arg-type]


def test_a_token_without_an_application_is_counted_in_the_fallback_bucket() -> None:
    _, token = _token(None)

    assert partner_bucket(SimpleNamespace(auth=token)) == FALLBACK_BUCKET  # type: ignore[arg-type]


@override_settings(**LOW)
def test_cache_keys_hold_the_application_pk_under_the_partner_scope(
    clock: _Clock,
) -> None:
    application = approved_application()
    raw, _ = _token(application)

    assert _get(READ, raw).status_code == 200

    window = int(clock.now // 60)
    assert cache.get(f"throttle:partner:minute:{application.pk}:{window}") == 1


@override_settings(**LOW)
def test_other_auth_is_counted_in_the_fallback_bucket_not_by_its_pk(
    clock: _Clock,
) -> None:
    # Neither an access token nor an Account: never the Account budget of
    # the Account with the same pk, and never uncounted.
    throttle = PartnerThrottle("partner-test", account_throttle)
    throttle.timer = clock
    other = SimpleNamespace(auth=SimpleNamespace(pk=1))

    assert [throttle.allow_request(other) for _ in range(3)] == [True, True, False]  # type: ignore[arg-type]
    assert throttle.wait() is not None
    window = int(clock.now // 60)
    assert cache.get(f"throttle:partner-test:minute:{FALLBACK_BUCKET}:{window}") == 3
    assert cache.get(f"throttle:account:minute:1:{window}") is None


def test_partner_throttle_wraps_the_shared_account_throttle() -> None:
    assert isinstance(partner_throttle, PartnerThrottle)
    assert partner_throttle.scope == "partner"
    assert partner_throttle.account is account_throttle


# Behavior through Django


@override_settings(**LOW)
def test_past_the_limit_is_a_throttled_error_with_retry_after() -> None:
    raw, _ = _token(approved_application())
    assert _statuses(READ, raw, 2) == [200, 200]

    response = _get(READ, raw)

    assert response.status_code == 429
    assert response.json() == THROTTLED
    assert response["Retry-After"].isdigit()
    assert 1 <= int(response["Retry-After"]) <= 60


@override_settings(API_PARTNER_THROTTLE_PER_MINUTE=100, API_PARTNER_THROTTLE_PER_DAY=1)
def test_day_refusal_retry_after_is_until_the_day_ends() -> None:
    raw, _ = _token(approved_application())
    assert _get(READ, raw).status_code == 200

    response = _get(READ, raw)

    assert response.status_code == 429
    assert 60 < int(response["Retry-After"]) <= DAY


@override_settings(**LOW)
def test_two_applications_have_separate_limits() -> None:
    first, _ = _token(approved_application())
    second, _ = _token(approved_application())
    assert _statuses(READ, first, 3) == [200, 200, 429]

    assert _statuses(READ, second, 3) == [200, 200, 429]


@override_settings(**LOW)
def test_tokens_of_one_application_share_its_limit() -> None:
    application = approved_application()
    first, _ = _token(application)
    second, _ = _token(application)
    assert _get(READ, first).status_code == 200
    assert _get(READ, second).status_code == 200

    assert _get(READ, first).status_code == 429
    assert _get(READ, second).status_code == 429


@override_settings(**LOW)
def test_partner_operations_share_one_application_budget() -> None:
    raw, _ = _token(approved_application())
    assert _get(READ, raw).status_code == 200
    assert _get(WRITE, raw).status_code == 200

    assert _get(READ, raw).status_code == 429
    assert _get(WRITE, raw).status_code == 429


@override_settings(**LOW)
def test_refused_tokens_are_not_counted() -> None:
    application = approved_application(scope_set=ScopeSet.READ_ONLY)
    raw, _ = _token(application, scope="ratings:read")
    for _ in range(3):
        assert _get(READ).status_code == 401
        assert _get(READ, "made-up-unknown-token").status_code == 401
        assert _get(WRITE, raw).status_code == 403

    assert _statuses(READ, raw, 3) == [200, 200, 429]


@override_settings(**LOW)
def test_a_changed_rate_applies_on_the_next_request() -> None:
    raw, _ = _token(approved_application())
    assert _statuses(READ, raw, 3) == [200, 200, 429]

    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=5):
        assert _get(READ, raw).status_code == 200


@override_settings(
    API_PARTNER_THROTTLE_PER_MINUTE=1000,
    API_PARTNER_THROTTLE_PER_DAY=1000,
    API_ACCOUNT_THROTTLE_PER_MINUTE=2,
    API_ACCOUNT_THROTTLE_PER_DAY=100,
)
def test_an_account_on_a_mixed_operation_spends_its_account_budget() -> None:
    account = UserFactory.create()
    client = Client()
    client.force_login(account)
    assert client.get(EITHER).status_code == 200
    assert client.get(ME).status_code == 200

    refused = client.get(EITHER)

    assert refused.status_code == 429
    assert refused.json() == THROTTLED
    assert 1 <= int(refused["Retry-After"]) <= 60
    assert client.get(ME).status_code == 429


@override_settings(
    API_PARTNER_THROTTLE_PER_MINUTE=2,
    API_PARTNER_THROTTLE_PER_DAY=100,
    API_ACCOUNT_THROTTLE_PER_MINUTE=1000,
    API_ACCOUNT_THROTTLE_PER_DAY=1000,
)
def test_an_application_and_an_account_never_share_a_budget() -> None:
    account = UserFactory.create()
    # A token for a player holds the linking scopes (#75).
    application = linking_application()
    raw, _ = _token(application, user=account)
    assert _statuses(EITHER, raw, 3) == [200, 200, 429]

    client = Client()
    client.force_login(account)
    assert [client.get(EITHER).status_code for _ in range(3)] == [200, 200, 200]


@override_settings(
    API_PARTNER_THROTTLE_PER_MINUTE=1000,
    API_PARTNER_THROTTLE_PER_DAY=1000,
    API_ACCOUNT_THROTTLE_PER_MINUTE=2,
    API_ACCOUNT_THROTTLE_PER_DAY=100,
)
def test_a_token_is_never_counted_against_its_account() -> None:
    account = UserFactory.create()
    raw, _ = _token(linking_application(), user=account)
    assert _statuses(READ, raw, 5) == [200] * 5

    client = Client()
    client.force_login(account)
    assert [client.get(ME).status_code for _ in range(3)] == [200, 200, 429]


def test_the_document_shows_the_429_on_partner_operations() -> None:
    schema = _api.get_openapi_schema()

    for url in ("/partner-test/read", "/partner-test/write", "/partner-test/either"):
        responses = schema["paths"][url]["get"]["responses"]
        # ninja keys responses by int status.
        response = {str(code): body for code, body in responses.items()}["429"]
        assert "Retry-After" in response["headers"], url
