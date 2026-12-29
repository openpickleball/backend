"""Opt-in Sentry that never sends personal data (#65).

Without ``SENTRY_DSN`` the SDK never starts. With it, every error event,
span, check-in, and log record is scrubbed (``config/sentry.py``), and the
one cron monitor checks in. The in-process tests start a real Sentry client
with OPEN's options and a transport that keeps every envelope in memory,
so nothing leaves the process. Made-up data and hosts only.
"""

import base64
import io
import json
import logging
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast

import pytest
import sentry_sdk
from celery import beat, shared_task
from celery.schedules import crontab
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.handlers.wsgi import WSGIHandler
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport
from sentry_sdk.types import Event, Log, SpanJSON

from apps.accounts.tests.headless import APP, BROWSER
from apps.outbound_http.client import OutboundResponse, ResponseHeaders
from apps.ratings import services
from apps.ratings.tasks import replay_ratings
from config import scheduled_jobs, status_page_alert
from config import sentry as open_sentry
from config.celery import app as celery_app
from config.celery import check_scheduled_jobs
from config.tests.test_settings import BASE_DIR, LOCAL_DEBUG, PRODUCTION_LIKE, _env

# Made-up values that must never reach Sentry.
EMAIL = "robin.quillfeather@example.org"
NAME = "Robin+Quillfeather"
AGENT = "MadeUpAgent/9.9 (zq-device)"
FILTERED = "[Filtered]"
TOKEN = "tok-q7z3x9-made-up"
IP = "203.0.113.77"
DSN = "https://publickey7q@sentry.example.invalid/42"
# A made-up host that must never appear in a settings error.
MARKER = "sentry-q7z.example.invalid"


# Startup, in a fresh process.

PRINT_CLIENT = """
import json
import django
import sentry_sdk
from django.conf import settings
django.setup()
client = sentry_sdk.get_client()
options = client.options
print(json.dumps({
    "active": client.is_active(),
    "dsn": settings.SENTRY_DSN,
    "data_collection": options.get("data_collection"),
    "max_request_body_size": options.get("max_request_body_size"),
    "environment": options.get("environment"),
    "release": options.get("release"),
    "traces_sample_rate": options.get("traces_sample_rate"),
    "logs_level": getattr(
        getattr(client.integrations.get("logging"), "_logs_handler", None),
        "level",
        None,
    ),
    "event_level": getattr(
        getattr(client.integrations.get("logging"), "_event_handler", None),
        "level",
        None,
    ),
    "hooks": [
        getattr(options.get(name), "__qualname__", None)
        for name in (
            "before_send",
            "before_send_span",
            "before_send_log",
            "before_send_check_in",
        )
    ],
    "integrations": sorted(client.integrations) if client.is_active() else [],
}))
"""


def _run(values: dict[str, str], **sentry: str) -> subprocess.CompletedProcess[str]:
    env = _env(values)
    env.update(sentry)
    return subprocess.run(
        [sys.executable, "-c", PRINT_CLIENT],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _loaded(values: dict[str, str], **sentry: str) -> dict[str, Any]:
    result = _run(values, **sentry)
    assert result.returncode == 0, result.stderr
    loaded: dict[str, Any] = json.loads(result.stdout)
    return loaded


@pytest.mark.parametrize("values", [PRODUCTION_LIKE, LOCAL_DEBUG])
@pytest.mark.parametrize("dsn", ["", "   "])
def test_without_a_dsn_sentry_never_starts(values: dict[str, str], dsn: str) -> None:
    loaded = _loaded(values, SENTRY_DSN=dsn, SENTRY_ENABLE_LOGS="true")

    assert loaded["active"] is False
    assert loaded["dsn"] == ""


def test_the_test_run_has_no_client() -> None:
    assert settings.SENTRY_DSN == ""
    assert sentry_sdk.get_client().is_active() is False


def test_a_dsn_starts_sentry_with_the_privacy_options() -> None:
    loaded = _loaded(PRODUCTION_LIKE, SENTRY_DSN=DSN, SENTRY_RELEASE="v0.1.0")

    assert loaded["active"] is True
    collection = loaded["data_collection"]
    assert collection["user_info"] is False
    assert collection["cookies"] == {"mode": "off"}
    assert collection["url_query_params"] == {"mode": "off"}
    assert collection["http_bodies"] == []
    assert collection["database_query_data"] is False
    assert collection["queues"] is False
    assert collection["stack_frame_variables"] is False
    assert collection["graphql"] == {"document": False, "variables": False}
    assert collection["gen_ai"] == {"inputs": False, "outputs": False}
    assert collection["mcp"] == {"inputs": False, "outputs": False}
    assert collection["http_headers"]["request"]["mode"] == "allowlist"
    assert loaded["max_request_body_size"] == "never"
    assert loaded["environment"] == "production"
    assert loaded["release"] == "v0.1.0"
    assert loaded["traces_sample_rate"] == 0.05
    # Error records become events; records become Sentry logs only with
    # SENTRY_ENABLE_LOGS.
    assert loaded["logs_level"] is None
    assert loaded["event_level"] == logging.ERROR
    assert loaded["hooks"] == [
        "before_send",
        "before_send_span",
        "before_send_log",
        "before_send_check_in",
    ]
    assert {"django", "celery"} <= set(loaded["integrations"])


def test_values_are_read_from_the_environment() -> None:
    loaded = _loaded(
        LOCAL_DEBUG,
        SENTRY_DSN="http://publickey7q@localhost:9000/3",
        SENTRY_TRACES_SAMPLE_RATE="1",
        SENTRY_ENABLE_LOGS="on",
        SENTRY_ENVIRONMENT="local-dev",
    )

    assert loaded["active"] is True
    assert loaded["environment"] == "local-dev"
    assert loaded["traces_sample_rate"] == 1.0
    assert loaded["logs_level"] == logging.INFO


def test_environment_defaults_to_development_with_debug_on() -> None:
    loaded = _loaded(LOCAL_DEBUG, SENTRY_DSN=DSN)

    assert loaded["environment"] == "development"


@pytest.mark.parametrize(
    ("name", "value", "values"),
    [
        ("SENTRY_DSN", f"not a dsn {MARKER}", PRODUCTION_LIKE),
        ("SENTRY_DSN", f"ftp://publickey@{MARKER}/42", PRODUCTION_LIKE),
        ("SENTRY_DSN", f"http://publickey@{MARKER}/42", PRODUCTION_LIKE),
        ("SENTRY_DSN", f"https://{MARKER}/42", PRODUCTION_LIKE),
        ("SENTRY_DSN", f"https://publickey:secret@{MARKER}/42", PRODUCTION_LIKE),
        ("SENTRY_DSN", f"https://publickey@{MARKER}/project", PRODUCTION_LIKE),
        ("SENTRY_DSN", f"https://publickey@{MARKER}/42?x=1", PRODUCTION_LIKE),
        ("SENTRY_DSN", f"https://publickey@{MARKER}:99999/42", PRODUCTION_LIKE),
        ("SENTRY_ENVIRONMENT", f"has space {MARKER}", LOCAL_DEBUG),
        ("SENTRY_ENVIRONMENT", f"a/{MARKER}", LOCAL_DEBUG),
        ("SENTRY_RELEASE", f"v1/{MARKER}", LOCAL_DEBUG),
        ("SENTRY_TRACES_SAMPLE_RATE", f"1.5{MARKER}", LOCAL_DEBUG),
        ("SENTRY_TRACES_SAMPLE_RATE", "1.5", LOCAL_DEBUG),
        ("SENTRY_TRACES_SAMPLE_RATE", "-0.1", LOCAL_DEBUG),
        ("SENTRY_ENABLE_LOGS", f"maybe{MARKER}", LOCAL_DEBUG),
    ],
)
def test_a_bad_value_stops_startup_without_echoing_it(
    name: str, value: str, values: dict[str, str]
) -> None:
    result = _run(values, **{name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert MARKER not in result.stdout + result.stderr


# The scrub hooks, on sample events.


def _dumped(value: Any) -> str:
    return json.dumps(value, default=str)


def _assert_clean(text: str) -> None:
    for secret in (EMAIL, TOKEN, IP):
        at = text.find(secret)
        assert at == -1, text[max(at - 300, 0) : at + 60]


def test_scrub_text_replaces_emails_tokens_secrets_and_ips() -> None:
    text = (
        f"login {EMAIL} from {IP} with Bearer {TOKEN} and "
        f"?client_secret={TOKEN}&password={TOKEN}"
    )

    scrubbed = open_sentry.scrub_text(text)

    _assert_clean(scrubbed)
    assert scrubbed.startswith("login [Filtered] from [Filtered] with Bearer")


@pytest.mark.parametrize(
    "text",
    [
        "from 2001:db8::7 now",
        "from 2001:db8:0:1:2:3:4:7 now",
        "input_value='Robin Quillfeather', input_type=str",
        'DETAIL:  Key ("display_name")=(Robin Quillfeather) already exists.',
        "violates check constraint\nDETAIL:  Failing row contains (7, Robin Quillfeather).",
    ],
)
def test_scrub_text_replaces_ipv6_and_quoted_values(text: str) -> None:
    scrubbed = open_sentry.scrub_text(text)

    assert "2001:db8" not in scrubbed
    assert "Quillfeather" not in scrubbed
    assert FILTERED in scrubbed


@pytest.mark.parametrize(
    "text",
    [
        f"password: {TOKEN}",
        f"{{'password': 'two {TOKEN}'}}",
        f"::ffff:{IP}",
        f"john.smith@{IP}",
        f"[type=model_type, input_value={{'display_name': 'Robin {TOKEN}'}}, "
        "input_type=dict]",
        f"input_value=['Robin', '{TOKEN}', 3], input_type=list]",
    ],
)
def test_scrub_text_replaces_whole_values(text: str) -> None:
    scrubbed = open_sentry.scrub_text(text)

    _assert_clean(scrubbed)
    assert "113.77" not in scrubbed


def test_scrub_text_keeps_exception_names() -> None:
    text = "InvalidTokenError: invalid client credentials"

    assert open_sentry.scrub_text(text) == text


@pytest.mark.parametrize("unit", ["a-", "a.", "a@", "1:"])
def test_scrub_text_is_fast_on_long_text(unit: str) -> None:
    started = time.monotonic()
    open_sentry.scrub_text(unit * 50_000)

    assert time.monotonic() - started < 1


def test_scrub_text_keeps_times() -> None:
    assert open_sentry.scrub_text("at 12:30:45 UTC") == "at 12:30:45 UTC"


def test_before_send_scrubs_an_error_event() -> None:
    event: dict[str, Any] = {
        "level": "error",
        "message": f"Failed for {EMAIL}",
        "logentry": {"message": "Failed for %s", "params": [EMAIL]},
        "exception": {
            "values": [{"type": "ValueError", "value": f"bad token={TOKEN}"}]
        },
        "user": {"id": "1", "email": EMAIL, "ip_address": IP},
        "request": {
            "method": "POST",
            "url": f"https://api.example.org/oauth/token/?code={TOKEN}",
            "query_string": f"email={EMAIL}",
            "data": {"password": TOKEN, "email": EMAIL},
            "cookies": {"sessionid": TOKEN},
            "headers": {
                "Host": "api.example.org",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {TOKEN}",
                "Cookie": f"sessionid={TOKEN}",
                "X-Session-Token": TOKEN,
                "X-Email-Verification-Key": TOKEN,
                "X-Password-Reset-Key": TOKEN,
                "X-Device-Token": TOKEN,
                "Do-Connecting-Ip": IP,
                "X-Forwarded-For": IP,
                "User-Agent": f"made-up-agent {TOKEN}",
                "Referer": f"https://app.example.org/?email={EMAIL}",
            },
            "env": {"REMOTE_ADDR": IP, "SERVER_NAME": "web", "SERVER_PORT": "8000"},
        },
        "extra": {"client_secret": TOKEN, "note": f"for {EMAIL}"},
        "contexts": {"celery-job": {"args": [EMAIL], "kwargs": {"to": EMAIL}}},
        "tags": {"session_key": TOKEN},
        "breadcrumbs": {
            "values": [
                {"category": "redis", "message": f"GET :1:throttle:{IP}", "data": {}},
                {
                    "category": "httplib",
                    "data": {
                        "url": f"https://api.example.org/range/{TOKEN}",
                        "http.query": f"key={TOKEN}",
                        "method": "GET",
                    },
                },
                {"category": "django.request", "message": f"Bad request {EMAIL}"},
            ]
        },
        "modules": {"django-oauth-toolkit": "3.4.1"},
    }

    scrubbed = cast(dict[str, Any], open_sentry.before_send(cast(Event, event), {}))

    _assert_clean(_dumped(scrubbed))
    assert "user" not in scrubbed
    assert scrubbed["request"] == {
        "method": "POST",
        "url": "https://api.example.org/oauth/token/",
        "headers": {"Host": "api.example.org", "Content-Type": "application/json"},
        "env": {"SERVER_NAME": "web", "SERVER_PORT": "8000"},
    }
    crumbs = scrubbed["breadcrumbs"]["values"]
    assert crumbs[0]["message"] == "GET [Filtered]"
    assert crumbs[1]["data"] == {"url": "https://api.example.org", "method": "GET"}
    assert scrubbed["modules"] == {"django-oauth-toolkit": "3.4.1"}
    assert scrubbed["exception"]["values"][0]["type"] == "ValueError"


def _span(name: str, **attributes: Any) -> dict[str, Any]:
    return {
        "trace_id": "0" * 32,
        "span_id": "1" * 16,
        "name": name,
        "status": "ok",
        "is_segment": False,
        "start_timestamp": 1.0,
        "attributes": {
            "sentry.environment": "test",
            "thread.name": "MainThread",
            "user_agent.original": AGENT,
            "process.command_args": ["manage.py", "made_up", f"--email={EMAIL}"],
            **attributes,
        },
    }


def _span_scrubbed(span: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], open_sentry.before_send_span(cast(SpanJSON, span), {}))


def test_before_send_span_keeps_only_known_attributes() -> None:
    scrubbed = _span_scrubbed(
        _span(
            "/api/v1/players/{code}",
            **{
                "sentry.op": "http.server",
                "http.request.method": "GET",
                "http.request.header.host": ["api.example.org"],
                "http.request.header.user-agent": [AGENT],
                "http.request.header.x-session-token": [TOKEN],
                "http.request.header.do-connecting-ip": [IP],
                "http.request.header.referer": [f"https://x.example/?e={EMAIL}"],
                "url.full": f"https://api.example.org/api/v1/players/search?q={NAME}",
                "url.query": f"q={NAME}",
                "url.path": "/api/v1/players/search",
                "http.route": "/api/v1/players/search",
                "http.response.status_code": 401,
                "client.address": IP,
                "user.email": EMAIL,
            },
        )
    )

    sent = _dumped(scrubbed)
    _assert_clean(sent)
    for secret in (NAME, "Quillfeather", AGENT, "zq-device", "made_up"):
        assert secret not in sent
    assert scrubbed["name"] == "/api/v1/players/{code}"
    assert scrubbed["attributes"] == {
        "sentry.environment": "test",
        "sentry.op": "http.server",
        "thread.name": "MainThread",
        "http.request.method": "GET",
        "http.request.header.host": ["api.example.org"],
        "url.full": "https://api.example.org/api/v1/players/search",
        "url.path": "/api/v1/players/search",
        "http.route": "/api/v1/players/search",
        "http.response.status_code": 401,
    }


def test_before_send_span_scrubs_valkey_cache_http_and_sql_spans() -> None:
    redis = _span_scrubbed(
        _span(
            f"GET ':1:rl:login:{EMAIL}'",
            **{
                "sentry.op": "db.query",
                "sentry.origin": "auto.db.redis",
                "db.system.name": "redis",
                "db.operation.name": "GET",
                "db.query.text": f"GET ':1:rl:login:{EMAIL}'",
                "db.redis.key": EMAIL,
            },
        )
    )
    cache = _span_scrubbed(
        _span(
            f":1:session:{TOKEN}",
            **{"sentry.op": "cache.get", "cache.key": [TOKEN], "cache.hit": True},
        )
    )
    http = _span_scrubbed(
        _span(
            f"GET https://api.example.org/range/{TOKEN}",
            **{
                "sentry.op": "http.client",
                "http.request.method": "GET",
                "url.full": f"https://api.example.org/range/{TOKEN}?x={TOKEN}",
                "http.query": f"x={TOKEN}",
                "http.response.status_code": 200,
            },
        )
    )
    sql = _span_scrubbed(
        _span(
            'SELECT 1 FROM "accounts_user" WHERE "email" = %s',
            **{
                "sentry.op": "db",
                "db.system.name": "postgresql",
                "db.query.text": 'SELECT 1 FROM "accounts_user" WHERE "email" = %s',
            },
        )
    )

    for span in (redis, cache, http, sql):
        _assert_clean(_dumped(span))
    assert redis["name"] == "GET [Filtered]"
    assert "db.query.text" not in redis["attributes"]
    assert "db.redis.key" not in redis["attributes"]
    assert redis["attributes"]["db.operation.name"] == "GET"
    assert cache["name"] == "cache.get"
    assert set(cache["attributes"]) == {
        "sentry.environment",
        "sentry.op",
        "thread.name",
    }
    assert http["name"] == "GET https://api.example.org"
    assert http["attributes"]["url.full"] == "https://api.example.org"
    assert "http.query" not in http["attributes"]
    assert sql["name"] == 'SELECT 1 FROM "accounts_user" WHERE "email" = %s'
    assert sql["attributes"]["db.query.text"] == sql["name"]


def test_before_send_log_scrubs_the_record() -> None:
    log: dict[str, Any] = {
        "severity_text": "warning",
        "body": f"Sign-in for {EMAIL} from {IP}",
        "attributes": {
            "sentry.message.template": "Sign-in for %s from %s",
            "sentry.message.parameter.0": EMAIL,
            "sentry.message.parameter.1": IP,
            "session_key": TOKEN,
            "logger.name": "apps.accounts",
        },
    }

    scrubbed = cast(dict[str, Any], open_sentry.before_send_log(cast(Log, log), {}))

    _assert_clean(_dumped(scrubbed))
    assert scrubbed["attributes"]["logger.name"] == "apps.accounts"
    assert "session_key" not in scrubbed["attributes"]
    assert "sentry.message.parameter.0" not in scrubbed["attributes"]


# A real client, with a transport that keeps envelopes in memory.


class _Captured(Transport):
    envelopes: ClassVar[list[Envelope]] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)


def _items(kind: str) -> list[dict[str, Any]]:
    items = []
    for envelope in _Captured.envelopes:
        for item in envelope.items:
            if item.type == kind and item.payload.json is not None:
                items.append(item.payload.json)
    return items


def _everything_sent() -> str:
    return "\n".join(
        envelope.serialize().decode("utf-8", "replace")
        for envelope in _Captured.envelopes
    )


@pytest.fixture
def sentry_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start Sentry with OPEN's init_sentry() and an in-memory transport."""
    real_init = sentry_sdk.init
    _Captured.envelopes = []

    def init(**options: Any) -> None:
        real_init(**options, transport=_Captured)

    monkeypatch.setattr(sentry_sdk, "init", init)
    open_sentry.init_sentry(
        dsn=DSN,
        environment="test",
        release=None,
        traces_sample_rate=1.0,
        enable_logs=True,
    )
    yield
    client = sentry_sdk.get_client()
    client.flush()
    client.close()
    sentry_sdk.get_global_scope().set_client(None)


DEEP_LIST = "[" * 100_000


@pytest.mark.django_db
@pytest.mark.parametrize("base", [APP, BROWSER])
def test_malformed_allauth_json_sends_no_error_event(
    sentry_on: None, base: str
) -> None:
    response = Client(raise_request_exception=False).post(
        f"{base}/auth/login", DEEP_LIST, content_type="application/json"
    )
    sentry_sdk.flush()

    assert response.status_code == 400
    assert _items("event") == []


@pytest.mark.django_db
def test_without_the_middleware_the_same_body_is_an_error_event(
    sentry_on: None,
) -> None:
    # The control for the test above: the error reaches Sentry, scrubbed,
    # when HeadlessJsonErrorMiddleware (#337) does not answer it.
    middleware = [
        name
        for name in settings.MIDDLEWARE
        if name != "apps.accounts.middleware.HeadlessJsonErrorMiddleware"
    ]
    with override_settings(MIDDLEWARE=middleware):
        response = Client(raise_request_exception=False).post(
            f"{APP}/auth/login?email={EMAIL}",
            DEEP_LIST,
            content_type="application/json",
            headers={
                "Authorization": f"Bearer {TOKEN}",
                "Cookie": f"sessionid={TOKEN}",
            },
        )
    sentry_sdk.flush()

    assert response.status_code == 500
    events = _items("event")
    assert [e["exception"]["values"][-1]["type"] for e in events] == ["RecursionError"]
    assert "data" not in events[0]["request"]
    _assert_clean(_everything_sent())


def test_the_trace_header_keeps_the_public_key(sentry_on: None) -> None:
    with sentry_sdk.start_span(name="made-up"):
        sentry_sdk.capture_message("made-up message")
    sentry_sdk.flush()

    headers = [envelope.headers.get("trace", {}) for envelope in _Captured.envelopes]
    assert headers
    assert all(header.get("public_key") == "publickey7q" for header in headers)


@pytest.mark.django_db
def test_sql_spans_and_breadcrumbs_carry_no_parameters(sentry_on: None) -> None:
    with sentry_sdk.start_span(name="made-up"):
        assert not get_user_model().objects.filter(email=EMAIL).exists()
        sentry_sdk.capture_message("after the query")
    sentry_sdk.flush()

    sent = _everything_sent()
    assert "accounts_user" in sent
    _assert_clean(sent)


def test_log_records_and_error_logs_are_scrubbed(sentry_on: None) -> None:
    log = logging.getLogger("apps.made_up")
    log.warning("Sign-in for %s from %s", EMAIL, IP)
    log.error("Could not send to %s with token=%s", EMAIL, TOKEN)
    sentry_sdk.get_client().flush()

    assert _items("event"), "the error log is an event"
    sent = _everything_sent()
    assert "Sign-in for" in sent
    _assert_clean(sent)


def test_disallowed_host_errors_are_not_sent(sentry_on: None) -> None:
    response = Client(raise_request_exception=False).get(
        "/api/v1/accounts/me", headers={"Host": MARKER}
    )
    sentry_sdk.flush()

    assert response.status_code == 400
    assert _items("event") == []
    assert _items("log") == []


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/api/v1/players/search", "/api/v1/no-such-path"])
def test_requests_send_no_query_user_agent_or_headers(
    sentry_on: None, path: str
) -> None:
    # A signed-out search (401) and an unknown path (404): Django logs
    # both with the request attached, and every log goes to Sentry here.
    response = Client(raise_request_exception=False).get(
        f"{path}?q={NAME}",
        headers={
            "User-Agent": AGENT,
            "X-Session-Token": TOKEN,
            "X-Email-Verification-Key": TOKEN,
            "X-Password-Reset-Key": TOKEN,
            "X-Device-Token": TOKEN,
            "Do-Connecting-Ip": IP,
            "Cookie": f"sessionid={TOKEN}",
        },
    )
    sentry_sdk.get_client().flush()

    assert response.status_code >= 400
    assert _items("log"), "Django's request log reaches Sentry as a log"
    sent = _everything_sent()
    _assert_clean(sent)
    for secret in (NAME, "Quillfeather", AGENT, "zq-device"):
        assert secret not in sent


@pytest.mark.django_db
def test_request_spans_send_no_query_user_agent_or_headers(sentry_on: None) -> None:
    # Django's test client skips the WSGI handler, where sentry-sdk 3
    # starts the request's span, so the request goes through the handler.
    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": "/api/v1/players/search",
        "QUERY_STRING": f"q={NAME}&email={EMAIL}",
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "REMOTE_ADDR": IP,
        "HTTP_HOST": "testserver",
        "HTTP_USER_AGENT": AGENT,
        "HTTP_X_SESSION_TOKEN": TOKEN,
        "HTTP_DO_CONNECTING_IP": IP,
        "HTTP_COOKIE": f"sessionid={TOKEN}",
        "HTTP_REFERER": f"https://x.example/?e={EMAIL}",
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(b""),
        "wsgi.errors": io.StringIO(),
    }

    def start_response(status: str, headers: list[tuple[str, str]], *_: Any) -> Any:
        return lambda data: None

    b"".join(WSGIHandler()(environ, start_response))
    sentry_sdk.get_client().flush()

    assert _items("span"), "the request's spans reach Sentry"
    sent = _everything_sent()
    assert "/api/v1/players/search" in sent
    _assert_clean(sent)
    for secret in (NAME, "Quillfeather", AGENT, "zq-device"):
        assert secret not in sent


# The token endpoint (#28): a client secret in the form and the Basic header.

CLIENT_SECRET = "made-up-client-secret-q7z3x9"
BASIC = base64.b64encode(f"made-up-client:{CLIENT_SECRET}".encode()).decode()


def test_a_token_endpoint_event_loses_the_secret_and_headers() -> None:
    event: dict[str, Any] = {
        "level": "error",
        "request": {
            "method": "POST",
            "url": "https://api.example.org/oauth/token/",
            "data": {
                "grant_type": "client_credentials",
                "client_id": "made-up-client",
                "client_secret": CLIENT_SECRET,
            },
            "cookies": {"sessionid": TOKEN},
            "headers": {
                "Host": "api.example.org",
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": f"Basic {BASIC}",
                "Cookie": f"sessionid={TOKEN}",
            },
        },
        "extra": {
            "body": f"grant_type=client_credentials&client_secret={CLIENT_SECRET}"
        },
    }

    scrubbed = cast(dict[str, Any], open_sentry.before_send(cast(Event, event), {}))

    sent = _dumped(scrubbed)
    for secret in (CLIENT_SECRET, BASIC, TOKEN):
        assert secret not in sent
    assert scrubbed["request"] == {
        "method": "POST",
        "url": "https://api.example.org/oauth/token/",
        "headers": {
            "Host": "api.example.org",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    }


@pytest.mark.django_db
def test_a_refused_token_request_sends_no_secret(sentry_on: None) -> None:
    response = Client(raise_request_exception=False).post(
        "/oauth/token/",
        {
            "grant_type": "client_credentials",
            "client_id": "made-up-client",
            "client_secret": CLIENT_SECRET,
            "scope": "ratings:read",
        },
        headers={"Authorization": f"Basic {BASIC}", "Cookie": f"sessionid={TOKEN}"},
    )
    sentry_sdk.get_client().flush()

    assert response.status_code == 401
    assert _items("log"), "Django's request log reaches Sentry as a log"
    sent = _everything_sent()
    for secret in (CLIENT_SECRET, BASIC, TOKEN):
        assert secret not in sent


# Cron monitors.

# The header django-celery-beat puts on every task it sends.
BEAT_HEADERS = {"periodic_task_name": "replay-ratings"}


def _check_ins() -> list[dict[str, Any]]:
    return _items("check_in")


def _apply_beat_entry(name: str) -> dict[str, Any]:
    entry_settings: dict[str, Any] = settings.CELERY_BEAT_SCHEDULE[name]
    sent: list[dict[str, Any]] = []

    class _Scheduler(beat.Scheduler):
        def apply_async(
            self,
            entry: beat.ScheduleEntry,
            producer: Any = None,
            advance: bool = True,
            **kwargs: Any,
        ) -> None:
            sent.append(dict(entry.options or {}))

    scheduler = _Scheduler(app=celery_app, lazy=True)
    entry = beat.ScheduleEntry(
        name=name,
        task=entry_settings["task"],
        schedule=entry_settings["schedule"],
        options=dict(entry_settings.get("options", {})),
        app=celery_app,
    )
    scheduler.apply_entry(entry)
    return sent[0]


def test_the_worker_heartbeat_entry_becomes_a_cron_monitor(sentry_on: None) -> None:
    options = _apply_beat_entry("worker-heartbeat")
    sentry_sdk.flush()

    assert options["headers"]["sentry-monitor-slug"] == "worker-heartbeat"
    [check_in] = _check_ins()
    assert check_in["monitor_slug"] == "worker-heartbeat"
    assert check_in["status"] == "in_progress"
    assert check_in["monitor_config"]["schedule"] == {
        "type": "crontab",
        "value": "*/5 * * * *",
    }


@pytest.mark.parametrize(
    "name",
    [
        *sorted(set(settings.CELERY_BEAT_SCHEDULE) - {"worker-heartbeat"}),
        # Not the heartbeat's own name, only close to it.
        "worker-heartbeat-2",
        "a-worker-heartbeat",
    ],
)
def test_no_other_beat_entry_has_a_cron_monitor(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # #142, and OD20 of ADR 0165: config/scheduled_jobs.py watches them.
    if name not in settings.CELERY_BEAT_SCHEDULE:
        entry = settings.CELERY_BEAT_SCHEDULE["worker-heartbeat"]
        monkeypatch.setitem(settings.CELERY_BEAT_SCHEDULE, name, entry)

    options = _apply_beat_entry(name)
    sentry_sdk.flush()

    assert "sentry-monitor-slug" not in options.get("headers", {})
    assert _check_ins() == []


def test_a_late_status_page_check_sends_one_error_event_per_run(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #544: one Sentry issue per incident, so the scrub hooks must keep
    # the fingerprint exactly.
    last = datetime(2026, 12, 21, 12, 34, 56, tzinfo=UTC)
    run = {
        "status": "completed",
        "conclusion": "success",
        "updated_at": "2026-12-21T12:34:56Z",
    }
    body = json.dumps({"workflow_runs": [run]}).encode()
    response = OutboundResponse(200, ResponseHeaders({}), body)
    monkeypatch.setattr(status_page_alert, "_get", lambda url: response)
    cache.delete(status_page_alert.LAST_CHECK_CACHE_KEY)

    status_page_alert.check_runs(last + timedelta(minutes=61))
    status_page_alert.check_runs(last + timedelta(minutes=76))
    cache.delete(status_page_alert.LAST_CHECK_CACHE_KEY)
    sentry_sdk.flush()

    events = _items("event")
    assert [e["level"] for e in events] == ["error", "error"]
    assert [e["fingerprint"] for e in events] == [
        ["status-page-checks-late", "2026-12-21T12:34:56+00:00"]
    ] * 2
    assert events[0]["logentry"]["formatted"] == (
        "The status page checks look stopped: no finished check since "
        "2026-12-21 12:34 UTC has succeeded (last read of GitHub: ok)."
    )


JOB = "made-up-job"
JOB_TASK = "config.tests.made_up_sentry_job"


@shared_task(name=JOB_TASK)
def made_up_sentry_job(argument: str) -> None:
    raise RuntimeError(f"made-up failure for {EMAIL}")


@pytest.fixture
def empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _job_alerts() -> list[dict[str, Any]]:
    return [e for e in _items("event") if e.get("logger") == "config.scheduled_jobs"]


@pytest.mark.usefixtures("sentry_on", "empty_cache")
@pytest.mark.parametrize("name", sorted(settings.CELERY_BEAT_SCHEDULE))
def test_a_late_job_sends_one_event_with_its_own_fingerprint(name: str) -> None:
    # #142: one Sentry issue per stoppage, so the scrub hooks must keep the
    # fingerprint and the job's name exactly.
    celery_app.loader.import_default_modules()
    first = datetime(2026, 12, 10, 12, 34, 56, 789012, tzinfo=UTC)
    second = datetime(2026, 12, 20, 12, 34, 56, tzinfo=UTC)
    for since in (first, second):
        now = since + timedelta(days=3)
        for entry in settings.CELERY_BEAT_SCHEDULE:
            scheduled_jobs.record_success(entry, since if entry == name else now)
        for minutes in (0, 15):
            cache.set(scheduled_jobs.LAST_CHECK_CACHE_KEY, now)
            scheduled_jobs.check_jobs(now + timedelta(minutes=minutes))
    sentry_sdk.flush()

    events = _job_alerts()
    assert [e["level"] for e in events] == ["error", "error"]
    assert [e["fingerprint"] for e in events] == [
        ["scheduled-job-late", name, "2026-12-10T12:34:56.789012+00:00"],
        ["scheduled-job-late", name, "2026-12-20T12:34:56+00:00"],
    ]
    assert events[0]["logentry"]["formatted"] == (
        f"The scheduled job {name} is late: no run has succeeded since "
        "2026-12-10 12:34 UTC."
    )


@pytest.mark.usefixtures("sentry_on", "empty_cache")
def test_a_failing_jobs_alert_holds_no_argument_or_exception_text() -> None:
    entry = {
        "task": JOB_TASK,
        "schedule": crontab(),
        "options": {"expire_seconds": 55},
    }
    since = datetime.now(UTC) - timedelta(days=1)
    with override_settings(CELERY_BEAT_SCHEDULE={JOB: entry}):
        scheduled_jobs.record_success(JOB, since)
        result = made_up_sentry_job.apply(
            args=(NAME,), headers={"periodic_task_name": JOB}, throw=False
        )
        cache.set(scheduled_jobs.LAST_CHECK_CACHE_KEY, datetime.now(UTC))
        check_scheduled_jobs.delay()
    sentry_sdk.flush()

    [alert] = _job_alerts()
    assert alert["logentry"] == {
        "message": (
            "The scheduled job %s is failing: no run has succeeded %s %s UTC, "
            "and %d failed since."
        ),
        "formatted": (
            f"The scheduled job {JOB} is failing: no run has succeeded since "
            f"{since:%Y-%m-%d %H:%M} UTC, and 1 failed since."
        ),
    }
    sent = _dumped(alert)
    for private in (EMAIL, NAME, "made-up failure", str(result.id)):
        assert private not in sent
    _assert_clean(_everything_sent())


@pytest.mark.django_db
@pytest.mark.usefixtures("empty_cache")
@pytest.mark.parametrize("fails", [False, True])
def test_a_replay_sends_no_check_in(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    def fail() -> None:
        raise RuntimeError(f"made-up failure for {EMAIL}")

    if fails:
        monkeypatch.setattr(services, "replay_ratings", fail)

    replay_ratings.apply(headers=BEAT_HEADERS, throw=False)
    replay_ratings.apply(throw=False)
    sentry_sdk.flush()

    assert _check_ins() == []
    _assert_clean(_everything_sent())


@pytest.mark.django_db
@pytest.mark.parametrize(
    "args",
    [[], ["--dry-run"], ["--format", "singles"], ["--spec-version", "0.0.1"]],
)
def test_recompute_ratings_sends_no_check_in(sentry_on: None, args: list[str]) -> None:
    if args in ([], ["--dry-run"]):
        call_command("recompute_ratings", *args, stdout=io.StringIO())
    else:
        with pytest.raises(CommandError):
            call_command("recompute_ratings", *args, stdout=io.StringIO())
    sentry_sdk.flush()

    assert _check_ins() == []


@pytest.mark.django_db
def test_a_failed_recompute_sends_no_check_in_and_no_error_text(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.ratings.management.commands import recompute_ratings as command

    def fail(**_: Any) -> None:
        raise RuntimeError(f"made-up failure for {EMAIL}")

    monkeypatch.setattr(command, "recompute_ratings", fail)

    with pytest.raises(CommandError):
        call_command("recompute_ratings", stdout=io.StringIO())
    sentry_sdk.flush()

    assert _check_ins() == []
    _assert_clean(_everything_sent())


# The outbound HTTP client (#120): urllib3's records name hosts, addresses,
# and request targets, where webhook secrets live, and Sentry's trace
# headers would go to partner and organizer hosts.

URLLIB3_LOGGERS = [
    "urllib3",
    "urllib3.connection",
    "urllib3.connectionpool",
    "urllib3.response",
    "urllib3.util.retry",
    "urllib3.poolmanager",
]


@pytest.mark.parametrize("name", URLLIB3_LOGGERS)
def test_urllib3_records_are_not_sent(sentry_on: None, name: str) -> None:
    logging.getLogger(name).error(
        "Failed to parse headers (url=https://%s/deliver/s3cr3t?token=%s)",
        MARKER,
        TOKEN,
    )
    logging.getLogger(name).warning("Certificate did not match %s", MARKER)
    sentry_sdk.get_client().flush()

    assert _items("event") == []
    assert _items("log") == []
    assert MARKER not in _everything_sent()


def test_trace_headers_go_to_no_outbound_host(sentry_on: None) -> None:
    from sentry_sdk.tracing_utils import should_propagate_trace

    sentry_client = sentry_sdk.get_client()
    assert list(sentry_client.options["trace_propagation_targets"]) == []
    for url in (
        "https://hooks.example.com/deliver",
        f"https://{MARKER}/x",
        "https://api.openpb.org/",
    ):
        assert should_propagate_trace(sentry_client, url) is False


# The profile picture storage (#169): boto3's records and spans name the
# bucket's URL and the object key, which must stay out of every report.

BOTO_LOGGERS = ["boto3", "botocore", "botocore.endpoint", "s3transfer"]


@pytest.mark.parametrize("name", BOTO_LOGGERS)
def test_boto_records_are_not_sent(sentry_on: None, name: str) -> None:
    logging.getLogger(name).error("Request to https://%s/pictures/key", MARKER)
    logging.getLogger(name).warning("Retrying pictures/%s/512.webp", MARKER)
    sentry_sdk.get_client().flush()

    assert _items("event") == []
    assert _items("log") == []
    assert MARKER not in _everything_sent()


def test_the_boto3_integration_is_off(sentry_on: None) -> None:
    from sentry_sdk.integrations.boto3 import Boto3Integration

    client = sentry_sdk.get_client()
    assert client.get_integration(Boto3Integration) is None
