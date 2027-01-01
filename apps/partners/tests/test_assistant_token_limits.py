"""The limits of an AI assistant's token requests (issue #943, ADR 0159).

Every player of one assistant comes from a few addresses of its provider,
and a stranger can make the provider send junk from them. So a request with
a live code or refresh token of that assistant is counted by player, never
refused for its IP address. Everything else is counted by IP address, as
before. The assistant's own limit counts only a token about to be stored.
The clock is pinned, so no test crosses a window edge. Made-up data only.
"""

from collections import Counter
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    SCOPE,
    AccessToken,
    Grant,
    RefreshToken,
    exchange,
    post,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    assistant_application,
    linking_application,
)
from apps.partners.tests.linking_flow import TOKEN_URL, authorize_url, basic_auth
from apps.partners.throttles import assistant_throttle, live_assistant_bucket
from apps.partners.views import oauth_endpoint_throttle
from config.tests.broken_cache import FAULTS, Fault, broken_cache
from config.throttling import DAY, MINUTE, FixedWindowThrottle

pytestmark = pytest.mark.django_db

NOW = float(20_833 * DAY + 30)
OTHER = "https://api.example.com/mcp"
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))


@pytest.fixture
def assistant() -> PartnerApplication:
    return assistant_application()


def _counted(scope: str, bucket: str) -> int:
    """How many requests the minute window of ``bucket`` has counted."""
    key = f"throttle:{scope}:minute:{bucket}:{int(NOW // MINUTE)}"
    return int(cache.get(key, 0))


def _by_ip() -> int:
    return _counted("oauth", "unknown")


def _by_assistant(application: PartnerApplication) -> int:
    return _counted("oauth_assistant", str(application.pk))


def _by_player(application: PartnerApplication, account: Any) -> int:
    return _counted("oauth_assistant_player", f"{application.pk}:{account.pk}")


def _counts(application: PartnerApplication, account: Any) -> tuple[int, int, int]:
    return (
        _by_ip(),
        _by_player(application, account),
        _by_assistant(application),
    )


def _rows() -> list[Any]:
    return [
        list(model.objects.order_by("pk").values())
        for model in (Grant, AccessToken, RefreshToken)
    ]


def _throttled(response: Any) -> None:
    assert response.status_code == 429, response.content
    assert response.json() == THROTTLED
    assert int(response["Retry-After"]) >= 1
    assert response["Cache-Control"] == "no-store"


# A live code or token.


def test_a_live_code_and_token_count_by_player_and_assistant(
    assistant: PartnerApplication,
) -> None:
    account = UserFactory.create()
    code, verifier = stored_code(assistant, account=account)

    issued = exchange(assistant, code, verifier)
    assert issued.status_code == 200, issued.content
    assert _counts(assistant, account) == (0, 1, 1)

    renewed = refresh(assistant, issued.json()["refresh_token"])
    assert renewed.status_code == 200, renewed.content
    assert _counts(assistant, account) == (0, 2, 2)


def test_a_live_code_and_token_work_when_their_address_is_over_the_limit(
    assistant: PartnerApplication, settings: Any
) -> None:
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 3
    code, verifier = stored_code(assistant)
    _, raw = stored_tokens(assistant)
    for _ in range(3):
        assert exchange(assistant, "made-up", verifier).status_code == 400
    _throttled(refresh(assistant, "made-up"))

    assert exchange(assistant, code, verifier).status_code == 200
    assert refresh(assistant, raw).status_code == 200
    _throttled(refresh(assistant, "made-up"))


def test_one_player_over_the_limit_stops_no_other(
    assistant: PartnerApplication, settings: Any
) -> None:
    settings.OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE = 2
    account = UserFactory.create()
    _, first = stored_tokens(assistant, account=account)
    for _ in range(2):
        first = refresh(assistant, first).json()["refresh_token"]
    before = _rows()

    _throttled(refresh(assistant, first))

    assert _rows() == before
    # Neither the address nor the assistant paid for it.
    assert _counts(assistant, account) == (0, 3, 2)
    _, other = stored_tokens(assistant)
    assert refresh(assistant, other).status_code == 200


def test_the_day_limit_of_a_player(
    assistant: PartnerApplication, settings: Any
) -> None:
    settings.OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY = 1
    _, raw = stored_tokens(assistant)
    renewed = refresh(assistant, raw)

    response = refresh(assistant, renewed.json()["refresh_token"])

    _throttled(response)
    assert int(response["Retry-After"]) == DAY - 30


# A live one that fails.


@pytest.mark.parametrize(
    ("extra", "status"),
    [
        ({"resource": OTHER}, 400),
        ({"resource": None}, 400),
        ({"scope": "ratings:read"}, 400),
        ({"client_secret": LINKING_SECRET}, 401),
    ],
)
@pytest.mark.parametrize("grant", ["code", "refresh"])
def test_a_live_one_that_fails_counts_by_address_too(
    assistant: PartnerApplication, grant: str, extra: dict[str, Any], status: int
) -> None:
    account = UserFactory.create()
    code, verifier = stored_code(assistant, account=account)
    _, raw = stored_tokens(assistant, account=account)

    response = (
        exchange(assistant, code, verifier, **extra)
        if grant == "code"
        else refresh(assistant, raw, **extra)
    )

    assert response.status_code == status, response.content
    assert _counts(assistant, account) == (1, 1, 0)


def test_a_wrong_verifier_never_counts_toward_the_assistant(
    assistant: PartnerApplication,
) -> None:
    account = UserFactory.create()
    code, _ = stored_code(assistant, account=account)

    assert exchange(assistant, code, "x" * 43).status_code == 400

    assert _counts(assistant, account) == (1, 1, 0)


def test_the_count_of_a_failed_one_refuses_and_reports_nothing(
    assistant: PartnerApplication, settings: Any, counter_store: Any
) -> None:
    """Over the address's limit already, it still gets its own answer, and
    the Security tab hears of no limit."""
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 1
    assert refresh(assistant, "made-up").status_code == 400
    _, raw = stored_tokens(assistant)

    response = refresh(assistant, raw, resource=OTHER)

    assert response.status_code == 400, response.content
    assert _by_ip() == 2
    assert counter_store.refusals() == {
        "partner_tokens:invalid_grant": 1,
        "partner_tokens:invalid_target": 1,
    }


# Everything else counts by address, before anything is read.


def _used_code(assistant: PartnerApplication) -> dict[str, Any]:
    code, verifier = stored_code(assistant)
    assert exchange(assistant, code, verifier).status_code == 200
    return {"code": code, "code_verifier": verifier}


def _expired_code(assistant: PartnerApplication) -> dict[str, Any]:
    code, verifier = stored_code(assistant)
    Grant.objects.update(expires=timezone.now())
    return {"code": code, "code_verifier": verifier}


def _other_clients_code(assistant: PartnerApplication) -> dict[str, Any]:
    code, verifier = stored_code(assistant_application())
    return {"code": code, "code_verifier": verifier}


def _used_token(assistant: PartnerApplication) -> dict[str, Any]:
    """One whose family its first replay ends. A replay that still ends one
    goes through (``test_fix_assistant_review``)."""
    code, verifier = stored_code(assistant)
    raw = exchange(assistant, code, verifier).json()["refresh_token"]
    assert refresh(assistant, raw).status_code == 200
    return {"refresh_token": raw}


def _revoked_token(assistant: PartnerApplication) -> dict[str, Any]:
    """Revoked, with its access token still there."""
    _, raw = stored_tokens(assistant)
    RefreshToken.objects.update(revoked=timezone.now())
    return {"refresh_token": raw}


def _expired_token(assistant: PartnerApplication) -> dict[str, Any]:
    _, raw = stored_tokens(assistant)
    AccessToken.objects.update(expires=timezone.now() - timedelta(days=400))
    return {"refresh_token": raw}


def _other_clients_token(assistant: PartnerApplication) -> dict[str, Any]:
    return {"refresh_token": stored_tokens(assistant_application())[1]}


def _access_token(assistant: PartnerApplication) -> dict[str, Any]:
    return {"refresh_token": stored_tokens(assistant)[0]}


def _token_as_a_code(assistant: PartnerApplication) -> dict[str, Any]:
    return {"code": stored_tokens(assistant)[1], "code_verifier": "x" * 43}


def _code_as_a_token(assistant: PartnerApplication) -> dict[str, Any]:
    return {"refresh_token": stored_code(assistant)[0]}


@pytest.mark.parametrize(
    "make",
    [
        _used_code,
        _expired_code,
        _other_clients_code,
        _used_token,
        _revoked_token,
        _expired_token,
        _other_clients_token,
        _access_token,
        _token_as_a_code,
        _code_as_a_token,
    ],
)
def test_one_that_is_not_live_is_refused_over_the_address_limit(
    assistant: PartnerApplication,
    settings: Any,
    make: Callable[[PartnerApplication], dict[str, Any]],
) -> None:
    data = make(assistant)
    grant = "authorization_code" if "code" in data else "refresh_token"
    before = Counter(assistant=_by_assistant(assistant), ip=_by_ip())
    sent = {"grant_type": grant, "redirect_uri": LINKING_REDIRECT_URI, **data}

    assert post(assistant, **sent).status_code == 400

    assert _by_ip() == before["ip"] + 1
    assert _by_assistant(assistant) == before["assistant"]
    # Junk uses up the address's limit, which is far above what a player's own
    # count could hold by now: only the address can refuse the next one.
    while _by_ip() < 8:
        assert refresh(assistant, "made-up").status_code == 400
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 8
    _throttled(post(assistant, **sent))


def test_the_last_value_of_a_repeated_parameter_decides(
    assistant: PartnerApplication, settings: Any
) -> None:
    """As django-oauth-toolkit reads it, so a live token in front of junk
    gets no one past the address's limit."""
    _, raw = stored_tokens(assistant)
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0
    data = {
        "grant_type": "refresh_token",
        "client_id": assistant.client_id,
        "refresh_token": [raw, "made-up"],
    }

    _throttled(Client().post(TOKEN_URL, data))

    for name, junk in (("client_id", "made-up"), ("grant_type", "password")):
        sent = {**data, "refresh_token": raw, name: [data[name], junk]}
        _throttled(Client().post(TOKEN_URL, sent))


def test_a_live_token_in_the_query_counts_by_address(
    assistant: PartnerApplication, settings: Any
) -> None:
    _, raw = stored_tokens(assistant)
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0

    response = Client().post(
        f"{TOKEN_URL}?refresh_token={raw}",
        {"grant_type": "refresh_token", "client_id": assistant.client_id},
    )

    _throttled(response)


def test_a_platforms_live_code_and_token_count_by_address(settings: Any) -> None:
    platform = linking_application()
    basic = basic_auth(platform.client_id)
    code, verifier = stored_code(platform, "ratings:read")
    _, raw = stored_tokens(platform, "ratings:read")
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 1

    issued = exchange(platform, code, verifier, authorization=basic)

    assert issued.status_code == 200, issued.content
    assert _by_ip() == 1
    _throttled(refresh(platform, raw, authorization=basic))
    # Its id in the body makes it no assistant.
    _throttled(refresh(platform, raw, client_secret=LINKING_SECRET))


def test_the_other_two_endpoints_keep_the_address_limit(
    assistant: PartnerApplication, settings: Any
) -> None:
    _, raw = stored_tokens(assistant)
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0

    _throttled(post(assistant, REVOKE_URL, token=raw))
    _throttled(Client().get(authorize_url(assistant, scope=SCOPE)))


@pytest.mark.parametrize("name", ["client_id", "refresh_token", "scope"])
def test_a_nul_in_any_value_is_counted_by_address_with_no_query(
    assistant: PartnerApplication, settings: Any, name: str
) -> None:
    _, raw = stored_tokens(assistant)
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0
    data = {
        "grant_type": "refresh_token",
        "client_id": assistant.client_id,
        "refresh_token": raw,
        name: "made-up\x00",
    }

    with CaptureQueriesContext(connection) as queries:
        response = Client().post(TOKEN_URL, data)

    _throttled(response)
    assert queries.captured_queries == []


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (
            "grant_type=refresh_token",
            "application/x-www-form-urlencoded; charset=latin-1",
        ),
        (
            "grant_type=refresh_token",
            "application/x-www-form-urlencoded; charset=utf-7",
        ),
        ("made-up", "multipart/form-data; boundary="),
        ("a=1&" * 2000, "application/x-www-form-urlencoded"),
    ],
)
def test_a_body_nobody_can_parse_is_counted_then_fails_as_before(
    settings: Any, body: str, content_type: str
) -> None:
    client = Client(raise_request_exception=False)

    response = client.post(TOKEN_URL, body, content_type=content_type)

    assert response.status_code == 400, response.content
    assert _by_ip() == 1
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 1
    _throttled(client.post(TOKEN_URL, body, content_type=content_type))


def test_a_live_lookup_is_one_query(assistant: PartnerApplication) -> None:
    _, raw = stored_tokens(assistant)

    with CaptureQueriesContext(connection) as queries:
        bucket = live_assistant_bucket(
            {
                "grant_type": "refresh_token",
                "client_id": assistant.client_id,
                "refresh_token": raw,
            }
        )

    assert bucket is not None
    assert len(queries) == 1


# The assistant's own limit.


@pytest.mark.parametrize("window", ["MINUTE", "DAY"])
@pytest.mark.parametrize("grant", ["code", "refresh"])
def test_over_the_assistants_limit_nothing_is_used_up(
    assistant: PartnerApplication, settings: Any, grant: str, window: str
) -> None:
    setattr(settings, f"OAUTH_ASSISTANT_THROTTLE_PER_{window}", 1)
    assert refresh(assistant, stored_tokens(assistant)[1]).status_code == 200
    code, verifier = stored_code(assistant)
    _, raw = stored_tokens(assistant)
    before = _rows()

    def send() -> Any:
        if grant == "code":
            return exchange(assistant, code, verifier)
        return refresh(assistant, raw)

    _throttled(send())

    assert _rows() == before
    # A refusal of the limit is no failed request of the address.
    assert _by_ip() == 0
    setattr(settings, f"OAUTH_ASSISTANT_THROTTLE_PER_{window}", 5)
    assert send().status_code == 200


def test_junk_under_an_assistants_id_never_uses_its_limit(
    assistant: PartnerApplication, settings: Any
) -> None:
    settings.OAUTH_ASSISTANT_THROTTLE_PER_MINUTE = 1
    for _ in range(5):
        assert refresh(assistant, "made-up").status_code == 400
        assert exchange(assistant, "made-up", "x" * 43).status_code == 400

    assert _by_assistant(assistant) == 0
    assert refresh(assistant, stored_tokens(assistant)[1]).status_code == 200


def test_one_assistants_limit_stops_no_other(
    assistant: PartnerApplication, settings: Any
) -> None:
    settings.OAUTH_ASSISTANT_THROTTLE_PER_MINUTE = 1
    assert refresh(assistant, stored_tokens(assistant)[1]).status_code == 200
    _throttled(refresh(assistant, stored_tokens(assistant)[1]))

    other = assistant_application()
    assert refresh(other, stored_tokens(other)[1]).status_code == 200


def test_the_limits_report_their_own_names(
    assistant: PartnerApplication, settings: Any, counter_store: Any
) -> None:
    settings.OAUTH_ASSISTANT_THROTTLE_PER_MINUTE = 0
    _throttled(refresh(assistant, stored_tokens(assistant)[1]))
    settings.OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE = 0
    _throttled(refresh(assistant, stored_tokens(assistant)[1]))

    assert counter_store.refusals() == {
        "rate_limited:oauth_assistant": 1,
        "rate_limited:oauth_assistant_player": 1,
    }


@pytest.mark.parametrize("fault", FAULTS)
def test_an_outage_at_the_save_uses_nothing_up(
    assistant: PartnerApplication,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    fault: Fault,
) -> None:
    """The cache goes down after the request was let in: a 503, and the
    same code still works."""
    code, verifier = stored_code(assistant)
    before = _rows()
    allow = assistant_throttle.allow_bucket

    def broken(*args: Any) -> bool:
        with broken_cache(fault, settings, monkeypatch):
            return allow(*args)

    with monkeypatch.context() as patch:
        patch.setattr(assistant_throttle, "allow_bucket", broken)
        response = exchange(assistant, code, verifier)

    assert response.status_code == 503, response.content
    assert _rows() == before
    assert exchange(assistant, code, verifier).status_code == 200


# What the shared throttle gained.


def test_a_count_alone_never_refuses() -> None:
    from django.test import RequestFactory

    request = RequestFactory().post(TOKEN_URL)

    for _ in range(3):
        oauth_endpoint_throttle.count_request(request)

    assert _by_ip() == 3
