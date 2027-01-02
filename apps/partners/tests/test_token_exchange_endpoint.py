"""``POST /oauth/exchange/`` (issue #945, ADR 0189): who may call it, what it
takes, and every answer. Made-up data only.
"""

import base64
import json
import logging
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import DatabaseError, connection
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.social_adapter import lock_account
from apps.partners import token_exchange
from apps.partners.auth import PartnerAuth
from apps.partners.models import AssistantApiToken
from apps.partners.scopes import Scope
from apps.partners.tests.assistant_flow import refresh
from apps.partners.tests.exchange_flow import (
    ACCESS_TOKEN_TYPE,
    EXCHANGE_GRANT,
    EXCHANGE_URL,
    basic,
    exchange,
    form,
    player_account,
    player_token,
    send,
)
from apps.partners.tests.factories import assistant_application, linking_application
from apps.partners.tests.linking_flow import TOKEN_URL
from apps.partners.token_exchange import find_api_token, revoke_secrets, rotate_secret
from config import request_counters
from config.auth import account_auth
from config.logging import JsonFormatter
from config.tests.broken_cache import FAULTS, Fault, broken_cache
from config.tests.counter_store import CounterStore
from config.tests.sentry_client import everything_sent, items

pytestmark = pytest.mark.django_db

INVALID_CLIENT = {"error": "invalid_client", "reason": "invalid_client"}
MALFORMED = {"error": "invalid_request", "reason": "malformed_request"}
BAD_TOKEN = {"error": "invalid_request", "reason": "invalid_subject_token"}
THROTTLED = {"error": "temporarily_unavailable", "reason": "throttled"}


@pytest.fixture
def secret() -> str:
    return rotate_secret().raw


def _assert_answer(response: Any, status: int, body: dict[str, Any]) -> None:
    assert response.status_code == status, response.content
    assert response.json() == body
    _assert_private(response)


def _assert_private(response: Any) -> None:
    assert response["Content-Type"] == "application/json"
    assert response["Cache-Control"] == "no-store"
    assert response["Pragma"] == "no-cache"


# Success


def test_both_secrets_together_give_an_api_token(secret: str) -> None:
    raw, stored = player_token()

    response = exchange(raw, secret)

    body = response.json()
    api_token = body.pop("access_token")
    assert response.status_code == 200
    # No refresh token, and nothing about the player.
    assert body == {
        "issued_token_type": ACCESS_TOKEN_TYPE,
        "token_type": "Bearer",
        "expires_in": 60,
        "scope": "players:read",
    }
    _assert_private(response)
    found = find_api_token(api_token)
    assert found is not None
    assert found.player_token == stored


def test_a_charset_of_utf_8_is_fine(secret: str) -> None:
    response = send(
        urlencode(form(player_token()[0])),
        secret,
        content_type="application/x-www-form-urlencoded; charset=UTF-8",
    )
    assert response.status_code == 200


# Who may call


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Basic",
        "Basic ",
        "Basic !!!!",
        "Basic \u00e9\u00e9\u00e9\u00e9",
        "Basic " + base64.b64encode(b"open-mcp").decode(),
        "Basic " + base64.b64encode(b"open-mcp:\xff\xfe").decode(),
        basic(""),
        basic("made-up"),
        basic("\x00"),
        "Bearer made-up",
    ],
)
def test_no_or_a_wrong_secret_is_refused(
    authorization: str | None, secret: str
) -> None:
    headers = {} if authorization is None else {"Authorization": authorization}

    response = send(urlencode(form(player_token()[0])), None, **headers)

    _assert_answer(response, 401, INVALID_CLIENT)
    assert response["WWW-Authenticate"] == 'Basic realm="OPEN"'
    assert not AssistantApiToken.objects.exists()


def test_the_secret_counts_only_with_its_client_id(secret: str) -> None:
    raw, _ = player_token()
    for authorization in (
        basic(secret, "other"),
        basic(secret, ""),
        basic(secret, "OPEN-MCP"),
        f"Bearer {secret}",
    ):
        response = send(urlencode(form(raw)), None, Authorization=authorization)
        _assert_answer(response, 401, INVALID_CLIENT)


def test_the_secret_in_the_body_or_the_address_is_refused(secret: str) -> None:
    raw, _ = player_token()
    sent = {"client_id": "open-mcp", "client_secret": secret}

    _assert_answer(exchange(raw, None, **sent), 401, INVALID_CLIENT)
    path = f"{EXCHANGE_URL}?{urlencode(sent)}"
    _assert_answer(send(urlencode(form(raw)), None, path=path), 401, INVALID_CLIENT)


def test_neither_secret_stands_in_for_the_other(secret: str) -> None:
    raw, _ = player_token()

    _assert_answer(exchange(raw, raw), 401, INVALID_CLIENT)
    _assert_answer(exchange(secret, secret), 400, BAD_TOKEN)
    _assert_answer(exchange("", secret), 400, BAD_TOKEN)


def test_a_revoked_secret_is_refused(secret: str) -> None:
    raw, _ = player_token()
    revoke_secrets()
    _assert_answer(exchange(raw, secret), 401, INVALID_CLIENT)


def test_a_secret_revoked_while_the_exchange_runs_is_refused(
    secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, _ = player_token()

    def revoke_first(account_id: int) -> None:
        revoke_secrets()
        lock_account(account_id)

    monkeypatch.setattr(token_exchange, "lock_account", revoke_first)

    response = exchange(raw, secret)

    _assert_answer(response, 401, INVALID_CLIENT)
    assert response["WWW-Authenticate"] == 'Basic realm="OPEN"'


def _subject_tokens(settings: Any) -> dict[str, str]:
    """One token of each kind the server can tell apart."""
    held = player_account()
    type(held).objects.filter(pk=held.pk).update(is_staff=True)
    return {
        "good": player_token()[0],
        "held": player_token(account=held)[0],
        "wrong scope": player_token(scope="profile:read")[0],
        "unknown": "made-up",
    }


def test_only_the_server_can_tell_a_held_token_from_a_bad_one(
    secret: str, settings: Any
) -> None:
    tokens = _subject_tokens(settings)

    told = {name: exchange(raw, secret).json() for name, raw in tokens.items()}
    assert told["held"]["reason"] == "mfa_required"
    assert told["wrong scope"] == told["unknown"] == BAD_TOKEN

    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 1000
    for wrong in (None, "made-up"):
        answers = set()
        for raw in tokens.values():
            response = exchange(raw, wrong)
            answers.add(
                (
                    response.status_code,
                    response.content,
                    tuple(sorted(response.items())),
                )
            )
        # The X-Request-ID is new for each request and says nothing.
        bodies = {(status, body) for status, body, _ in answers}
        names = {tuple(name for name, _ in headers) for _, _, headers in answers}
        assert len(bodies) == 1
        assert len(names) == 1


def test_a_request_without_the_secret_never_reads_a_players_token(
    secret: str,
) -> None:
    raw, _ = player_token()

    with CaptureQueriesContext(
        connection,
    ) as queries:
        exchange(raw, "made-up")

    assert [q for q in queries if "oauth2_provider" in q["sql"]] == []


# What it takes


@pytest.mark.parametrize(
    "name",
    [
        "actor_token",
        "actor_token_type",
        "resource",
        "audience",
        "scope",
        "requested_token_type",
        "expires_in",
        "client_id",
        "client_secret",
        "made_up",
    ],
)
@pytest.mark.parametrize("value", ["", "3600"])
def test_any_other_parameter_is_refused(name: str, value: str, secret: str) -> None:
    raw, _ = player_token()
    _assert_answer(exchange(raw, secret, **{name: value}), 400, MALFORMED)
    assert not AssistantApiToken.objects.exists()


@pytest.mark.parametrize("name", ["grant_type", "subject_token", "subject_token_type"])
def test_each_parameter_is_needed_once(name: str, secret: str) -> None:
    values = form(player_token()[0])

    twice = urlencode([*values.items(), (name, values[name])])
    _assert_answer(send(twice, secret), 400, MALFORMED)
    del values[name]
    _assert_answer(send(urlencode(values), secret), 400, MALFORMED)


@pytest.mark.parametrize(
    "token_type",
    ["", "Bearer", "urn:ietf:params:oauth:token-type:refresh_token"],
)
def test_another_kind_of_subject_token_is_refused(token_type: str, secret: str) -> None:
    response = exchange(player_token()[0], secret, subject_token_type=token_type)
    _assert_answer(response, 400, MALFORMED)


@pytest.mark.parametrize("grant", ["", "client_credentials", "refresh_token"])
def test_another_grant_type_is_refused(grant: str, secret: str) -> None:
    response = exchange(player_token()[0], secret, grant_type=grant)
    _assert_answer(
        response,
        400,
        {"error": "unsupported_grant_type", "reason": "unsupported_grant_type"},
    )


def test_a_query_string_is_refused(secret: str) -> None:
    raw, _ = player_token()
    for query in ("x=1", urlencode(form(raw))):
        response = send(urlencode(form(raw)), secret, path=f"{EXCHANGE_URL}?{query}")
        _assert_answer(response, 400, MALFORMED)


@pytest.mark.parametrize(
    "content_type",
    [
        "",
        "application/json",
        "multipart/form-data; boundary=x",
        "text/plain",
        "application/x-www-form-urlencoded; charset=latin-1",
        "application/x-www-form-urlencoded; charset=made-up",
        "application/x-www-form-urlencoded; charset=",
    ],
)
def test_another_content_type_is_refused(content_type: str, secret: str) -> None:
    response = send(
        urlencode(form(player_token()[0])), secret, content_type=content_type
    )
    _assert_answer(response, 400, MALFORMED)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"&&&",
        b"made-up",
        b"\xff\xfe=1",
        b"subject_token=%ff&grant_type=x&subject_token_type=y",
        json.dumps({"grant_type": EXCHANGE_GRANT}).encode(),
    ],
)
def test_a_body_that_is_no_form_is_refused(body: bytes, secret: str) -> None:
    _assert_answer(send(body, secret), 400, MALFORMED)


@pytest.mark.parametrize("raw", ["\x00", "\u00e9\u4e16", "x" * 200_000, " "])
def test_a_token_nobody_issued_is_bad(raw: str, secret: str) -> None:
    _assert_answer(exchange(raw, secret), 400, BAD_TOKEN)


def test_a_body_over_the_limit_is_refused_unread(secret: str) -> None:
    response = exchange("x" * 3_000_000, secret)
    assert response.status_code == 413


@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_any_other_method_is_refused(method: str, secret: str) -> None:
    response = Client().generic(
        method, EXCHANGE_URL, headers={"Authorization": basic(secret)}
    )
    assert response.status_code == 405
    assert response["Allow"] == "POST"
    _assert_private(response)


def test_it_needs_no_csrf_token(secret: str) -> None:
    response = Client(enforce_csrf_checks=True).post(
        EXCHANGE_URL,
        urlencode(form(player_token()[0])),
        content_type="application/x-www-form-urlencoded",
        headers={"Authorization": basic(secret)},
    )
    assert response.status_code == 200


# Holds


def test_a_hold_tells_the_player_what_to_do(secret: str, settings: Any) -> None:
    account = player_account()
    raw, _ = player_token(account=account)
    settings.PRIVACY_POLICY_VERSION += 1

    response = exchange(raw, secret)

    _assert_answer(
        response,
        403,
        {
            "error": "interaction_required",
            "reason": "agreements_required",
            "error_description": (
                f"Open OPEN at {settings.FRONTEND_URL} and accept the new Terms of "
                "Service or Privacy Policy. Then try again."
            ),
        },
    )

    type(account).objects.filter(pk=account.pk).update(is_staff=True)
    body = exchange(raw, secret).json()
    assert body["reason"] == "mfa_required"
    assert "two-factor" in body["error_description"]


# Limits


@pytest.fixture
def one_a_minute(settings: Any) -> None:
    settings.TOKEN_EXCHANGE_THROTTLE_PER_MINUTE = 1


def _assert_throttled(response: Any) -> None:
    _assert_answer(response, 429, THROTTLED)
    assert int(response["Retry-After"]) >= 1


@pytest.mark.usefixtures("one_a_minute")
def test_each_player_has_a_limit_over_all_of_their_tokens(secret: str) -> None:
    account = player_account()
    first, second = player_token(account=account)[0], player_token(account=account)[0]
    assert exchange(first, secret).status_code == 200

    _assert_throttled(exchange(first, secret))
    _assert_throttled(exchange(second, secret))

    assert AssistantApiToken.objects.count() == 1
    assert exchange(player_token()[0], secret).status_code == 200


def test_the_day_has_a_limit_too(secret: str, settings: Any) -> None:
    settings.TOKEN_EXCHANGE_THROTTLE_PER_DAY = 1
    raw, _ = player_token()
    assert exchange(raw, secret).status_code == 200

    response = exchange(raw, secret)

    _assert_throttled(response)


@pytest.mark.usefixtures("one_a_minute")
def test_a_held_token_counts_and_a_bad_one_does_not(secret: str, settings: Any) -> None:
    account = player_account()
    raw, _ = player_token(account=account)
    for _ in range(3):
        bad, _ = player_token(account=account, scope="profile:read")
        assert exchange(bad, secret).status_code == 400
    settings.PRIVACY_POLICY_VERSION += 1

    assert exchange(raw, secret).status_code == 403
    _assert_throttled(exchange(raw, secret))


def _from(ip: str, raw: str, secret: str | None) -> Any:
    return send(urlencode(form(raw)), secret, **{"do-connecting-ip": ip})


def test_junk_without_the_secret_is_limited_by_address_and_stops_nobody_else(
    secret: str, settings: Any
) -> None:
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 2
    raw, _ = player_token()
    stranger, other = "203.0.113.7", "203.0.113.8"
    statuses = [_from(stranger, raw, "made-up").status_code for _ in range(4)]
    assert statuses == [401, 401, 429, 429]
    _assert_throttled(_from(stranger, raw, None))

    # Another address, and the server itself at the very same one.
    assert _from(other, raw, None).status_code == 401
    assert _from(stranger, raw, secret).status_code == 200
    # The limit of the other OAuth endpoints is another one.
    response = Client().post(TOKEN_URL, {}, headers={"do-connecting-ip": stranger})
    assert response.status_code != 429


def test_the_server_is_never_limited_for_its_bad_tokens(
    secret: str, settings: Any
) -> None:
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 1
    settings.TOKEN_EXCHANGE_THROTTLE_PER_MINUTE = 1

    statuses = {exchange("made-up", secret).status_code for _ in range(5)}

    assert statuses == {400}
    assert exchange(player_token()[0], secret).status_code == 200


@pytest.mark.parametrize("fault", FAULTS)
def test_without_the_cache_it_says_nothing_about_the_token(
    fault: Fault, secret: str, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, _ = player_token()
    with broken_cache(fault, settings, monkeypatch):
        answers = [exchange(raw, secret), exchange(raw, "made-up")]

    for response in answers:
        assert response.status_code == 503
        assert response.json()["code"] == "unavailable"
        assert response["Retry-After"] == "30"
    assert not AssistantApiToken.objects.exists()
    assert exchange(raw, secret).status_code == 200


@pytest.mark.parametrize(
    "junk", ["", "x", "a" * 42, "a" * 44, "a" * 42 + "!", "a" * 43 + "\n"]
)
def test_a_secret_of_another_shape_costs_no_query(junk: str, secret: str) -> None:
    """Any stranger can send one, past the limit too."""
    with CaptureQueriesContext(connection) as queries:
        response = exchange("made-up", junk)

    assert response.status_code == 401
    assert len(queries) == 0


# What is counted


def test_each_failure_is_counted_by_its_reason(
    secret: str, settings: Any, counter_store: CounterStore
) -> None:
    raw, _ = player_token()
    cases: list[tuple[Callable[[], Any], str]] = [
        (lambda: exchange(raw, "made-up"), "exchange_callers"),
        (lambda: exchange(raw, None), "exchange_callers"),
        (lambda: exchange(raw, secret, scope="x"), "token_exchanges:invalid_request"),
        (
            lambda: exchange(raw, secret, grant_type="x"),
            "token_exchanges:unsupported_grant_type",
        ),
        (
            lambda: exchange("made-up", secret),
            "token_exchanges:invalid_subject_token",
        ),
    ]
    for request, field in cases:
        counter_store.hashes.clear()
        request()
        assert counter_store.refusals() == {field: 1}


def test_an_expired_token_is_answered_like_any_bad_one_and_not_counted(
    secret: str, counter_store: CounterStore
) -> None:
    """Each player's token expires in an hour, and its next use comes here."""
    expired, _ = player_token(expires_in=-timedelta(seconds=1))

    bad = exchange("made-up", secret)
    counter_store.hashes.clear()
    response = exchange(expired, secret)

    _assert_answer(response, 400, BAD_TOKEN)
    assert response.content == bad.content
    for answer in (response, bad):
        del answer["X-Request-ID"]
    assert response.headers == bad.headers
    assert counter_store.refusals() == {}


def test_every_other_bad_token_is_counted(
    secret: str, counter_store: CounterStore
) -> None:
    suspended = assistant_application()
    raws = [
        player_token(scope="profile:read")[0],
        player_token(resource=["https://elsewhere.example.com/mcp"])[0],
        player_token(suspended)[0],
    ]
    suspended.suspended_at = timezone.now()
    suspended.save(update_fields=["suspended_at"])
    for raw in raws:
        counter_store.hashes.clear()
        assert exchange(raw, secret).status_code == 400
        assert counter_store.refusals() == {"token_exchanges:invalid_subject_token": 1}


@pytest.mark.parametrize(
    "wrong",
    ["platform", "no account", "scope", "resource", "no resource", "suspended"],
)
def test_an_expired_token_with_anything_else_wrong_is_counted(
    wrong: str, secret: str, counter_store: CounterStore
) -> None:
    """Only the secret and a token from elsewhere give these, never an
    assistant whose hour is over."""
    application = (
        linking_application() if wrong == "platform" else assistant_application()
    )
    resources = {"resource": ["https://elsewhere.example.com/mcp"], "no resource": []}
    raw, token = player_token(
        application,
        scope="profile:read" if wrong == "scope" else "players:read",
        resource=resources.get(wrong),
        expires_in=-timedelta(seconds=1),
    )
    if wrong == "no account":
        token.user = None
        token.save(update_fields=["user"])
    if wrong == "suspended":
        application.suspended_at = timezone.now()
        application.save(update_fields=["suspended_at"])

    _assert_answer(exchange(raw, secret), 400, BAD_TOKEN)

    assert counter_store.refusals() == {"token_exchanges:invalid_subject_token": 1}


def test_a_limit_is_no_refused_partner_request(secret: str, settings: Any) -> None:
    """All staff see those on the Requests tab, by their ``code``."""
    settings.TOKEN_EXCHANGE_THROTTLE_PER_MINUTE = 0
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0
    raw, _ = player_token()
    for response in (exchange(raw, secret), exchange(raw, None)):
        assert response.status_code == 429
        names = set(request_counters._names(response.wsgi_request, response, 0.0))
        assert "limited:partner" in names
        assert not [name for name in names if name.startswith("partner")]


def test_success_holds_limits_and_methods_are_no_failures(
    secret: str, settings: Any, counter_store: CounterStore
) -> None:
    raw, _ = player_token()
    settings.TOKEN_EXCHANGE_THROTTLE_PER_MINUTE = 2
    assert exchange(raw, secret).status_code == 200
    settings.PRIVACY_POLICY_VERSION += 1
    assert exchange(raw, secret).status_code == 403
    assert Client().get(EXCHANGE_URL).status_code == 405
    assert counter_store.refusals() == {}

    assert exchange(raw, secret).status_code == 429
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0
    assert exchange(raw, None).status_code == 429
    assert counter_store.refusals() == {
        "rate_limited:token_exchange": 1,
        "rate_limited:token_exchange_client": 1,
    }


# Nothing leaks


@pytest.fixture
def every_log() -> Iterator[None]:
    root = logging.getLogger()
    before = root.level
    root.setLevel(logging.DEBUG)
    yield
    root.setLevel(before)


@pytest.mark.usefixtures("every_log", "sentry_on")
def test_no_secret_reaches_a_log_an_error_or_sentry(
    secret: str,
    settings: Any,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    raw, _ = player_token()
    bad, _ = player_token(scope="profile:read")
    done = exchange(raw, secret)
    api_token = done.json()["access_token"]
    answers = [
        exchange(bad, secret),
        exchange(raw, secret, scope=raw),
        exchange(raw, None),
        exchange(raw, raw),
        send(urlencode(form(raw)), secret, path=f"{EXCHANGE_URL}?token={raw}"),
    ]
    settings.PRIVACY_POLICY_VERSION += 1
    answers.append(exchange(raw, secret))
    settings.PRIVACY_POLICY_VERSION -= 1

    def broken(*args: Any, **kwargs: Any) -> None:
        raise DatabaseError("made-up failure")

    monkeypatch.setattr(token_exchange, "_refuse_held", broken)
    client = Client(raise_request_exception=False)
    failed = client.post(
        EXCHANGE_URL,
        urlencode(form(raw)),
        content_type="application/x-www-form-urlencoded",
        headers={"Authorization": basic(secret)},
    )
    assert failed.status_code == 500
    answers.append(failed)

    assert items("event"), "the failure reached Sentry"
    printed = capsys.readouterr()
    text = "\n".join(
        [
            everything_sent(),
            printed.out,
            printed.err,
            caplog.text,
            *(JsonFormatter().format(record) for record in caplog.records),
            *(answer.content.decode() for answer in answers),
        ]
    )
    for value in (raw, bad, secret, api_token, basic(secret).split()[1]):
        assert value not in text


# Where the API token does not work


def _api_token(secret: str) -> str:
    token: str = exchange(player_token()[0], secret).json()["access_token"]
    return token


def test_no_operation_takes_the_api_token_yet(secret: str) -> None:
    raw = _api_token(secret)
    bearer = {"Authorization": f"Bearer {raw}"}

    for path in ("/api/v1/me", "/api/v1/partner/matches", "/api/v1/me/player"):
        assert Client().get(path, headers=bearer).status_code == 401, path
    assert (
        Client().get("/api/v1/me/player", headers={"X-Session-Token": raw}).status_code
        == 401
    )
    request = RequestFactory().get("/", headers=bearer)
    for scope in Scope:
        assert PartnerAuth(scopes=[scope])(request) is None
    request.user = AnonymousUser()
    request.session = Client().session
    methods: list[Any] = list(account_auth)
    assert [one(request) for one in methods] == [None, None]


def test_the_api_token_cannot_be_exchanged_or_refreshed(secret: str) -> None:
    application = assistant_application()
    raw = exchange(player_token(application)[0], secret).json()["access_token"]

    _assert_answer(exchange(raw, secret), 400, BAD_TOKEN)
    response = refresh(application, raw)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_the_token_endpoint_does_not_exchange(secret: str) -> None:
    application = assistant_application()
    raw, _ = player_token(application)

    for headers in ({}, {"Authorization": basic(secret)}):
        for client_id in ({}, {"client_id": application.client_id}):
            response = Client().post(
                TOKEN_URL, {**form(raw), **client_id}, headers=headers
            )
            assert response.status_code in (400, 401)
            assert "access_token" not in response.json()
    assert not AssistantApiToken.objects.exists()
