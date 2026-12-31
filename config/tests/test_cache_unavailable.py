"""With Valkey down, a limited request answers 503 and does nothing (#933).

Sign-in, password reset, the OAuth endpoints, and the throttled API operations
count in the cache first. When the cache does not answer, the answer is a 503
with ``Retry-After``: the limit is never skipped. Both kinds of outage use a
real socket (``config/tests/broken_cache.py``). Made-up data only.
"""

import logging
import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
import redis
from allauth.account.models import EmailAddress
from django.conf import settings as django_settings
from django.core import mail
from django.core.cache.backends.locmem import LocMemCache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.adapter import AccountAdapter
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import APP, BROWSER, PASSWORD, post
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.tests.factories import LINKING_SECRET, linking_application
from apps.partners.tests.linking_flow import authorize_url, basic_auth, signed_in
from config.api import api
from config.tests.broken_cache import FAULTS, Fault, broken_cache
from config.throttling import AccountThrottle

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

EMAIL = "known.player@example.org"
UNKNOWN_EMAIL = "nobody.here@example.org"
MESSAGE = "The service is not available right now. Try again later."
API_BODY = {"code": "unavailable", "message": MESSAGE, "errors": []}
ACCOUNTS_BODY = {
    "status": 503,
    "errors": [{"code": "unavailable", "message": MESSAGE}],
}
ME = "/api/v1/accounts/me"
PARTNER_MATCHES = "/api/v1/partner/matches"
COMMUNITY = "/api/v1/insights/community"
LOGGER = "config.unavailable"

type Send = Callable[[], Any]

faults = pytest.mark.parametrize("fault", FAULTS)
headless_paths = pytest.mark.parametrize(
    "path",
    [
        f"{BROWSER}/auth/login",
        f"{APP}/auth/login",
        f"{BROWSER}/auth/password/request",
        f"{APP}/auth/password/request",
    ],
)


@pytest.fixture
def account() -> Any:
    user = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=user, email=EMAIL, primary=True, verified=True)
    return user


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


def _assert_unavailable(response: Any, body: dict[str, Any]) -> None:
    assert response.status_code == 503, response.content
    assert response.json() == body
    assert response["Retry-After"] == "30"
    assert response["Cache-Control"] == "no-store"


def _headless(path: str, email: str) -> Any:
    data = {"email": email}
    if path.endswith("login"):
        data["password"] = PASSWORD
    return post(Client(raise_request_exception=False), path, data)


def _token(application: PartnerApplication) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope="matches:read",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _views_that_ran(monkeypatch: pytest.MonkeyPatch, operation_id: str) -> list[str]:
    """The name of the operation, once for each time its view runs."""
    (operation,) = [
        found
        for bound_router in api._get_bound_routers()
        for path_view in bound_router.path_operations.values()
        for found in path_view.operations
        if found.operation_id == operation_id
    ]
    ran: list[str] = []
    view = operation.view_func

    def record(*args: Any, **kwargs: Any) -> Any:
        ran.append(operation_id)
        return view(*args, **kwargs)

    monkeypatch.setattr(operation, "view_func", record)
    return ran


# Sign-in and password reset


@faults
@headless_paths
@pytest.mark.usefixtures("account", "commit_after_each_request")
def test_an_account_request_answers_503_and_does_nothing(
    path: str, fault: Fault, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str] = []
    authenticate = AccountAdapter.authenticate

    def record(self: AccountAdapter, request: Any, **credentials: Any) -> Any:
        user = authenticate(self, request, **credentials)
        checked.append("checked")
        return user

    monkeypatch.setattr(AccountAdapter, "authenticate", record)

    with broken_cache(fault, settings, monkeypatch):
        response = _headless(path, EMAIL)

    _assert_unavailable(response, ACCOUNTS_BODY)
    assert checked == []
    assert mail.outbox == []
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies
    assert "meta" not in response.json()


@faults
@headless_paths
@pytest.mark.usefixtures("account")
def test_the_answer_is_the_same_with_and_without_an_account(
    path: str, fault: Fault, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def seen(email: str) -> tuple[Any, ...]:
        with broken_cache(fault, settings, monkeypatch) as commands:
            response = _headless(path, email)
        headers = {
            name: value
            for name, value in response.headers.items()
            if name != "X-Request-ID"
        }
        # As many tries, so it waits as long.
        return response.status_code, headers, response.content, commands

    known, unknown = seen(EMAIL), seen(UNKNOWN_EMAIL)

    assert known == unknown
    assert known[0] == 503
    assert len(known[3]) == 1


@headless_paths
@pytest.mark.usefixtures("account")
def test_the_same_account_requests_work_with_the_cache_up(path: str) -> None:
    assert _headless(path, EMAIL).status_code == 200


# The OAuth endpoints


def _oauth_requests(application: PartnerApplication) -> dict[str, Send]:
    client = signed_in(UserFactory.create())
    client.raise_request_exception = False
    url = authorize_url(application)
    headers = {"Authorization": basic_auth(application.client_id, LINKING_SECRET)}
    raw = _token(application)
    grant = {"grant_type": "client_credentials", "scope": "matches:read"}
    return {
        "token": lambda: client.post("/oauth/token/", grant, headers=headers),
        "revoke": lambda: client.post(
            "/oauth/revoke_token/", {"token": raw}, headers=headers
        ),
        "authorize": lambda: client.get(url),
    }


@faults
@pytest.mark.parametrize("name", ["token", "revoke", "authorize"])
def test_an_oauth_request_answers_503_and_does_nothing(
    name: str,
    fault: Fault,
    application: PartnerApplication,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = _oauth_requests(application)[name]

    with broken_cache(fault, settings, monkeypatch) as commands:
        response = send()

    _assert_unavailable(response, API_BODY)
    assert len(commands) == 1
    # The one token made for the revoke is still there, and no other is.
    assert AccessToken.objects.count() == 1
    assert LinkRequest.objects.count() == 0
    if name == "authorize":
        assert response["Referrer-Policy"] == "no-referrer"


@pytest.mark.parametrize(
    ("name", "status"), [("token", 200), ("revoke", 200), ("authorize", 302)]
)
def test_the_same_oauth_requests_work_with_the_cache_up(
    name: str, status: int, application: PartnerApplication
) -> None:
    assert _oauth_requests(application)[name]().status_code == status


# The API


@faults
@pytest.mark.parametrize("debug", [False, True])
def test_a_signed_in_operation_answers_503_before_its_view(
    debug: bool, fault: Fault, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.DEBUG = debug
    ran = _views_that_ran(monkeypatch, "get_current_account")
    client = Client(raise_request_exception=False)
    client.force_login(UserFactory.create())
    assert client.get(ME).status_code == 200
    assert ran == ["get_current_account"]
    ran.clear()

    with broken_cache(fault, settings, monkeypatch) as commands:
        response = client.get(ME)

    _assert_unavailable(response, API_BODY)
    assert ran == []
    assert len(commands) == 1


@faults
def test_a_partner_operation_answers_503_before_its_view(
    fault: Fault,
    application: PartnerApplication,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = _views_that_ran(monkeypatch, "list_partner_matches")
    client = Client(raise_request_exception=False)
    headers = {"Authorization": f"Bearer {_token(application)}"}
    assert client.get(PARTNER_MATCHES, headers=headers).status_code == 200
    assert ran == ["list_partner_matches"]
    ran.clear()

    with broken_cache(fault, settings, monkeypatch) as commands:
        response = client.get(PARTNER_MATCHES, headers=headers)

    _assert_unavailable(response, API_BODY)
    assert ran == []
    assert len(commands) == 1


@faults
@pytest.mark.parametrize("debug", [False, True])
def test_a_cache_that_fails_inside_a_view_answers_503(
    debug: bool,
    fault: Fault,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Valkey goes down after the throttle counted the request.
    settings.DEBUG = debug
    monkeypatch.setattr(AccountThrottle, "allow_request", lambda *args: True)
    client = Client(raise_request_exception=False)
    client.force_login(UserFactory.create())

    with broken_cache(fault, settings, monkeypatch):
        response = client.get(COMMUNITY)

    _assert_unavailable(response, API_BODY)
    assert len([r for r in caplog.records if r.name == LOGGER]) == 1


# What is logged, and what stays a 500


def _fail_with(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(LocMemCache, "add", fail)


def _one_request_of_each_area(application: PartnerApplication) -> list[Send]:
    client = Client(raise_request_exception=False)
    client.force_login(UserFactory.create())
    return [
        lambda: client.get(ME),
        lambda: _headless(f"{BROWSER}/auth/login", UNKNOWN_EMAIL),
        _oauth_requests(application)["token"],
    ]


@pytest.mark.parametrize("area", [0, 1, 2])
@pytest.mark.parametrize(
    "error_type", [redis.exceptions.ConnectionError, redis.exceptions.TimeoutError]
)
def test_one_warning_names_the_error_type_and_nothing_else(
    error_type: type[Exception],
    area: int,
    application: PartnerApplication,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    send = _one_request_of_each_area(application)[area]
    _fail_with(monkeypatch, error_type("Error at made-up-host.invalid:6379"))

    with caplog.at_level(logging.DEBUG):
        response = send()

    assert response.status_code == 503
    (record,) = [r for r in caplog.records if r.name == LOGGER]
    assert record.levelno == logging.WARNING
    assert error_type.__name__ in record.getMessage()
    assert "made-up-host" not in caplog.text
    assert "made-up-host" not in response.content.decode()


@pytest.mark.parametrize("area", [0, 1, 2])
@pytest.mark.parametrize(
    "error", [RuntimeError("a bug"), redis.exceptions.ResponseError("OOM")]
)
def test_any_other_error_is_still_a_500(
    error: Exception,
    area: int,
    application: PartnerApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = _one_request_of_each_area(application)[area]
    _fail_with(monkeypatch, error)

    response = send()

    assert response.status_code == 500
    assert "Retry-After" not in response
