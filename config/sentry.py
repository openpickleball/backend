"""Opt-in error, trace, log, and cron monitoring with Sentry (#65).

``config/settings.py`` calls ``init_sentry()`` only when ``SENTRY_DSN`` is
set, so local development, tests, and self-hosted deployments without it
send nothing. Nothing here reads the environment.

Sentry must never receive personal data (hard rule 1, ADR 0009). The SDK
runs without user data, cookies, query strings, request bodies, SQL
and Valkey values, or local variables in stack frames
(``data_collection``), and every event, span, check-in, and log record
passes through the scrub hooks below before it leaves the process
(sentry-sdk 3 collects most of this by default, so each category is
turned off by name):

- request bodies, cookies, query strings, and every header and WSGI
  value outside a short allowlist are dropped, and the URL loses its
  query string;
- the user is dropped;
- a span keeps only a known list of attributes (no user agent, command
  line, query string, or header outside the allowlist);
- a value under a key that names a secret or personal data (a password,
  token, secret, cookie, session, CSRF value, authorization, signature,
  email, IP address, or any key ending in ``key``) becomes
  ``[Filtered]``;
- in every remaining string, email addresses, bearer tokens,
  ``name=value`` secrets, and IPv4 addresses are replaced;
- Valkey spans and breadcrumbs keep only the command name, never the
  key, and outgoing HTTP spans and breadcrumbs keep only the method,
  scheme, and host.

SQL spans and breadcrumbs carry the query text with placeholders only:
``data_collection``'s ``database_query_data`` stays off.
"""

import logging
import re
from collections.abc import Mapping
from typing import Any, Final, cast
from urllib.parse import urlsplit

import sentry_sdk
from django.http import HttpRequest
from sentry_sdk.integrations.boto3 import Boto3Integration
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import (
    LoggingIntegration,
    ignore_logger,
    ignore_logger_for_events,
)
from sentry_sdk.types import Event, Hint, Log, MonitorConfig, SpanJSON

FILTERED: Final = "[Filtered]"

# Cron monitors (#65). Every Celery Beat entry but the ones excluded
# below becomes a monitor named after the entry, with the entry's
# schedule, through the Celery integration: beat checks in when it sends
# the task and the worker when the task ends, so a job that stops
# running, never reaches a worker, or fails shows as a failed monitor.
# The replay entry is left out of the automatic monitors and checks in
# from the task itself, so its monitor can carry a maximum runtime. Only
# the runs beat sent check in: the task is also queued after match
# changes, and those runs must not hide a beat that stopped.
REPLAY_MONITOR_SLUG: Final = "replay-ratings"
# The beat entry's schedule (CELERY_BEAT_SCHEDULE["replay-ratings"], a
# test keeps them equal). A run missed for 15 minutes is dropped, so the
# margin is one interval. The task's hard time limit is 30 minutes.
REPLAY_MONITOR_CONFIG: Final[MonitorConfig] = {
    "schedule": {"type": "crontab", "value": "*/15 * * * *"},
    "timezone": "UTC",
    "checkin_margin": 15,
    "max_runtime": 30,
}
# recompute_ratings (#48, ADR 0058) is run by hand, after an engine or
# spec change, so it has no real schedule. Sentry needs one, so it is a
# year, with a day's margin: the monitor reports a run that fails or
# passes its maximum runtime, and a year with no run at all as missed.
RECOMPUTE_MONITOR_SLUG: Final = "recompute-ratings"
RECOMPUTE_MONITOR_CONFIG: Final[MonitorConfig] = {
    "schedule": {"type": "interval", "value": 1, "unit": "year"},
    "timezone": "UTC",
    "checkin_margin": 1440,
    "max_runtime": 60,
}

# The status page alert (#544, config/status_page_alert.py) has no monitor.
# It alerts through an error event of its own, and the other entries'
# monitors already report a stopped beat or worker, so a monitor would only
# use up quota.
STATUS_PAGE_BEAT_ENTRY: Final = "check-status-page-runs"

# The operations samples (#804, ADR 0165 OD20) have no monitors either.
# worker-heartbeat runs as often on the same queue and has one, so more
# would only use up quota. An error in a task still sends an error event.
OPERATIONS_BEAT_ENTRIES: Final = (
    "take-operations-samples",
    "roll-up-operations-samples",
)

# Request headers and WSGI values kept on an event. Everything else goes:
# cookies, Authorization, allauth's session token and emailed keys, the
# device token, the client IP headers, the user agent, and the referer
# (which can carry a query string).
_KEPT_HEADERS: Final = frozenset(
    {"accept", "accept-encoding", "content-length", "content-type", "host", "origin"}
)
_KEPT_ENV: Final = frozenset({"SERVER_NAME", "SERVER_PORT"})
# Log record attributes kept: the SDK's own, the logger, the code
# location, and the server.
_KEPT_LOG_ATTRIBUTE_PREFIXES: Final = (
    "sentry.",
    "logger.",
    "code.",
    "server.",
    "thread.",
    "process.",
)
# Span attributes kept (sentry-sdk 3 sends spans on their own). Everything
# else goes: the user agent, the command line, the URL's query, cache and
# Valkey keys, and every request header outside _KEPT_HEADERS.
_KEPT_SPAN_ATTRIBUTE_PREFIXES: Final = (
    "sentry.",
    "thread.",
    "process.runtime.",
    "code.",
    "server.",
    "network.protocol.",
    "messaging.",
)
_KEPT_SPAN_ATTRIBUTES: Final = frozenset(
    {
        "http.request.method",
        "http.response.status_code",
        "http.route",
        "url.path",
        "url.full",
        "db.system.name",
        "db.namespace",
        "db.operation.name",
        "db.query.text",
    }
)
_HEADER_ATTRIBUTE: Final = "http.request.header."

# Keys whose value is always dropped, compared lowercased. A key that
# contains one of these words, or ends in "key", is filtered.
_SENSITIVE_KEY_WORDS: Final = (
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "cookie",
    "session",
    "csrf",
    "signature",
    "email",
    "ip_address",
    "remote_addr",
    "forwarded",
    "client-ip",
    "client_ip",
    "connecting-ip",
    "real-ip",
    "dsn",
    "user_agent",
    "user-agent",
    # Web push (ADR 0075): the VAPID key and a subscription's receiver key.
    "vapid",
    "p256dh",
)
# Sentry's own keys that look sensitive but are not: the DSN's public key
# in the trace's dynamic sampling context, which Sentry needs.
_KEPT_KEYS: Final = frozenset({"public_key"})
# "auth" is a push subscription's secret (ADR 0075); "endpoint" names a
# device at its push service.
_SENSITIVE_KEYS: Final = frozenset(
    {"code", "keys", "args", "kwargs", "user", "auth", "endpoint"}
)

_EMAIL: Final = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]{1,63}"
    r"(?:\.[A-Za-z0-9-]{1,63}){1,8}"
)
# A VAPID Authorization value is "vapid t=<JWT>, k=<public key>".
_BEARER: Final = re.compile(r"(?i)\b(bearer|basic|token|vapid)\s+[A-Za-z0-9._~+/=-]+")
_NAMED_SECRET: Final = re.compile(
    r"(?i)\b([\w.-]{0,64}(?:password|passwd|secret|token|key|code|session|csrf|"
    r"signature|email|dsn)[\w.-]{0,64})=([^&\s;,'\"]+)"
)
_COLON_SECRET: Final = re.compile(
    r"(?i)\b([\w.-]{0,64}(?:password|passwd|secret|token)[\w.-]{0,64}"
    r"(?<!error)(?<!exception)(?<!warning)[\"']?:\s*)('[^']*'|\"[^\"]*\"|\S+)"
)
# Postgres adds the failing row or key values after DETAIL.
_DETAIL: Final = re.compile(r"DETAIL:.*", re.DOTALL)
_IPV4: Final = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
# Candidate IPv6 addresses: hex groups and colons. Only a run with "::"
# or at least five colons counts, so a time such as 12:30:45 is kept.
_IPV6: Final = re.compile(
    r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])"
)
# Values pydantic and Postgres quote in their error messages.
# pydantic's input_value runs to its ", input_type=" or the line's end,
# so a dict or list value goes whole.
_INPUT_VALUE: Final = re.compile(r"input_value=.*?(?=, input_type=|$)", re.MULTILINE)
_KEY_DETAIL: Final = re.compile(r"(Key \([^)]*\))=\([^)]*\)")


# Longer text is cut first, so scrubbing stays cheap on any input.
_MAX_TEXT: Final = 16384


def scrub_text(text: str) -> str:
    """Replace emails, tokens, named secrets, IP addresses, Log in with OPEN
    consent handles, and rating card tokens in text."""
    if len(text) > _MAX_TEXT:
        text = text[:_MAX_TEXT] + " [truncated]"
    # Before every other rule: one that changed part of a path or a token
    # would hide the rest of it from this one.
    text = without_path_tokens(text)
    # Then emails: an address on an IP host goes whole. IPv4 before
    # IPv6, so a mapped address loses every octet.
    text = _EMAIL.sub(FILTERED, text)
    text = _IPV4.sub(FILTERED, text)
    text = _BEARER.sub(lambda match: f"{match.group(1)} {FILTERED}", text)
    text = _NAMED_SECRET.sub(lambda match: f"{match.group(1)}={FILTERED}", text)
    text = _COLON_SECRET.sub(lambda match: f"{match.group(1)}{FILTERED}", text)
    text = _DETAIL.sub(f"DETAIL: {FILTERED}", text)
    text = _INPUT_VALUE.sub(f"input_value={FILTERED}", text)
    text = _KEY_DETAIL.sub(lambda match: f"{match.group(1)}=({FILTERED})", text)
    return _IPV6.sub(_ipv6, text)


def _ipv6(match: re.Match[str]) -> str:
    found = match.group(0)
    return FILTERED if "::" in found or found.count(":") >= 5 else found


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _KEPT_KEYS:
        return False
    return (
        lowered in _SENSITIVE_KEYS
        or lowered.endswith("key")
        or any(word in lowered for word in _SENSITIVE_KEY_WORDS)
    )


def _scrub(value: Any) -> Any:
    """Scrub a value recursively: filter sensitive keys, clean every string."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, Mapping):
        return {
            key: (
                FILTERED
                if isinstance(key, str) and _is_sensitive_key(key)
                else _scrub(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [_scrub(item) for item in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    # Any other object is sent as its type only. Its text can hold
    # anything: a request's repr, for example, holds its query string.
    if isinstance(value, HttpRequest):
        return f"<{type(value).__name__}: {value.method}>"
    return f"<{type(value).__name__}>"


# A value Django's TimestampSigner signed (value:time:signature), such as the
# token in a rating card's address (#717, ADR 0149). Whoever holds a live one
# can use it, and a client can send it in any path, so it is known by its own
# shape and not by where it stands. Without the lookbehind, long text would
# take quadratic time.
_SIGNED_VALUE: Final = re.compile(
    r"(?<![\w-])[\w-]{8,}(?::|%3A)[0-9A-Z]{4,10}(?::|%3A)[\w-]{43}",
    re.ASCII | re.IGNORECASE,
)
# The start of a Log in with OPEN consent path (#75), whose handle is as good
# as a token while it lives but has no shape of its own, and of a rating
# card's address. Nothing after it is trusted to end the secret.
_SECRET_PATH: Final = re.compile(
    r"(/me/+link-requests|/embed/+v2/+cards).+", re.IGNORECASE | re.DOTALL
)


def without_path_tokens(text: str) -> str:
    """``text`` without any signed value, and with everything after the start
    of a consent path (``/api/v1/me/link-requests/<handle>``) or a rating
    card address (``/embed/v2/cards/<token>``) replaced, to the end of the
    text. What follows the address is lost with it."""
    text = _SIGNED_VALUE.sub(FILTERED, text)
    return _SECRET_PATH.sub(lambda match: f"{match.group(1)}/{FILTERED}", text)


def _without_query(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return FILTERED
    if not parts.scheme:
        return without_path_tokens(url)
    return without_path_tokens(f"{parts.scheme}://{parts.netloc}{parts.path}")


def _origin(url: object) -> str:
    if not isinstance(url, str):
        return FILTERED
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return FILTERED
    return f"{parts.scheme}://{host}{port}" if parts.scheme else FILTERED


def _scrub_request(request: dict[str, Any]) -> dict[str, Any]:
    kept: dict[str, Any] = {}
    if isinstance(request.get("method"), str):
        kept["method"] = request["method"]
    if isinstance(request.get("url"), str):
        kept["url"] = _without_query(request["url"])
    headers = request.get("headers")
    if isinstance(headers, Mapping):
        kept["headers"] = {
            name: value
            for name, value in headers.items()
            if str(name).lower() in _KEPT_HEADERS
        }
    env = request.get("env")
    if isinstance(env, Mapping):
        kept["env"] = {name: value for name, value in env.items() if name in _KEPT_ENV}
    return cast(dict[str, Any], _scrub(kept))


def _command_only(description: str) -> str:
    command = description.split(" ", 1)[0]
    return f"{command} {FILTERED}" if command != description else command


def _span_name(name: str, attributes: Mapping[str, Any]) -> str:
    op = str(attributes.get("sentry.op") or "")
    if op.startswith("cache"):
        # A cache span's name is the key itself.
        return op
    if attributes.get("db.system.name") == "redis" or str(
        attributes.get("sentry.origin") or ""
    ).startswith("auto.db.redis"):
        return _command_only(name)
    if op.startswith("http.client"):
        method, _, url = name.partition(" ")
        return f"{method} {_origin(url)}" if url else method
    return scrub_text(name)


def _span_attribute(
    key: str, value: Any, attributes: Mapping[str, Any]
) -> tuple[bool, Any]:
    """Whether a span attribute is kept, and its value."""
    if key in _KEPT_SPAN_ATTRIBUTES or key.startswith(_KEPT_SPAN_ATTRIBUTE_PREFIXES):
        pass
    elif key.startswith(_HEADER_ATTRIBUTE):
        if key.removeprefix(_HEADER_ATTRIBUTE).lower() not in _KEPT_HEADERS:
            return False, None
    else:
        return False, None
    if key == "db.query.text" and attributes.get("db.system.name") == "redis":
        # A Valkey command's text holds its key.
        return False, None
    if key == "url.full" and isinstance(value, str):
        if str(attributes.get("sentry.op") or "").startswith("http.client"):
            return True, _origin(value)
        return True, _without_query(value)
    if key == "url.path" and isinstance(value, str):
        return True, without_path_tokens(value)
    return True, _scrub(value)


# What the SDK's HTTP integrations call the URL and its parts in a
# breadcrumb: sentry-sdk 3's names and the older ones.
_URL_KEYS: Final = frozenset({"url", "url.full"})
_URL_PART_KEYS: Final = frozenset(
    {"http.query", "http.fragment", "url.path", "url.query", "url.fragment"}
)


def _scrub_breadcrumb(crumb: dict[str, Any]) -> dict[str, Any]:
    category = str(crumb.get("category") or "")
    if category == "redis" and isinstance(crumb.get("message"), str):
        crumb["message"] = _command_only(crumb["message"])
        crumb["data"] = {}
    elif category in {"httplib", "http"} and isinstance(crumb.get("data"), dict):
        data = crumb["data"]
        crumb["data"] = {
            key: (_origin(value) if key in _URL_KEYS else value)
            for key, value in data.items()
            if key not in _URL_PART_KEYS
        }
    return cast(dict[str, Any], _scrub(crumb))


def scrub_event(event: Event) -> Event:
    """Remove personal data and secrets from an error event or check-in."""
    raw = cast(dict[str, Any], event)
    raw.pop("user", None)
    logentry = raw.get("logentry")
    if isinstance(logentry, dict):
        # The formatted message is kept and scrubbed. A parameter alone
        # cannot be told apart from a secret, so the parameters go.
        logentry.pop("params", None)
    request = raw.pop("request", None)
    breadcrumbs = raw.pop("breadcrumbs", None)
    # Package names and versions only. Skipped, so a package such as
    # django-oauth-toolkit keeps its version.
    modules = raw.pop("modules", None)
    scrubbed = cast(dict[str, Any], _scrub(raw))
    if isinstance(request, dict):
        scrubbed["request"] = _scrub_request(request)
    if isinstance(breadcrumbs, dict) and isinstance(breadcrumbs.get("values"), list):
        scrubbed["breadcrumbs"] = {
            **breadcrumbs,
            "values": [
                _scrub_breadcrumb(crumb)
                for crumb in breadcrumbs["values"]
                if isinstance(crumb, dict)
            ],
        }
    elif isinstance(breadcrumbs, list):
        scrubbed["breadcrumbs"] = [
            _scrub_breadcrumb(crumb) for crumb in breadcrumbs if isinstance(crumb, dict)
        ]
    if modules is not None:
        scrubbed["modules"] = modules
    return cast(Event, scrubbed)


def before_send(event: Event, hint: Hint) -> Event | None:
    """Sentry's ``before_send``: scrub every error event."""
    return scrub_event(event)


def before_send_span(span: SpanJSON, hint: Hint) -> SpanJSON:
    """Sentry's ``before_send_span``: scrub every span's name and attributes.

    sentry-sdk 3 sends each span on its own, and only its name and
    attributes can be changed here (a span cannot be dropped). Only the
    attributes OPEN knows to be safe are kept: the user agent, the
    command line, the query string, and every header outside the kept
    list go.
    """
    raw = cast(dict[str, Any], span)
    attributes = raw.get("attributes")
    attributes = attributes if isinstance(attributes, Mapping) else {}
    if isinstance(raw.get("name"), str):
        raw["name"] = _span_name(raw["name"], attributes)
    kept: dict[str, Any] = {}
    for key, value in attributes.items():
        keep, scrubbed = _span_attribute(str(key), value, attributes)
        if keep:
            kept[str(key)] = scrubbed
    raw["attributes"] = kept
    return cast(SpanJSON, raw)


def before_send_check_in(event: Event, hint: Hint) -> Event | None:
    """Sentry's ``before_send_check_in``: scrub every cron check-in."""
    return scrub_event(event)


def before_send_log(log: Log, hint: Hint) -> Log | None:
    """Sentry's ``before_send_log``: scrub every log record's text and attributes."""
    raw = cast(dict[str, Any], log)
    if isinstance(raw.get("body"), str):
        raw["body"] = scrub_text(raw["body"])
    attributes = raw.get("attributes")
    if isinstance(attributes, Mapping):
        # Only the SDK's own attributes and the logger's place in the code
        # are kept. A record's extras (Django passes the request) and the
        # request's attributes (the user agent, the URL) all go. The body
        # is the formatted message, so the separate parameters go too: a
        # parameter alone cannot be told apart from a secret.
        raw["attributes"] = {
            key: _scrub(value)
            for key, value in attributes.items()
            if str(key).startswith(_KEPT_LOG_ATTRIBUTE_PREFIXES)
            and not str(key).startswith("sentry.message.parameter")
        }
    return cast(Log, raw)


def init_sentry(
    *,
    dsn: str,
    environment: str,
    release: str | None,
    traces_sample_rate: float,
    enable_logs: bool,
) -> None:
    """Start the Sentry SDK. Settings call this only when ``SENTRY_DSN`` is set."""
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release,
        traces_sample_rate=traces_sample_rate,
        # sentry-sdk 3 collects user identity, request bodies, cookies,
        # query strings, SQL and Valkey values, queue message bodies, and
        # local variables by default. Each is turned off here; the headers
        # the scrub hooks keep are the only ones collected.
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {
                "request": {"mode": "allowlist", "terms": sorted(_KEPT_HEADERS)}
            },
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "graphql": {"document": False, "variables": False},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
        max_request_body_size="never",
        # No sentry-trace or baggage header on any outbound request: the
        # default sends them (with the public key, release, and
        # environment) to every host, partner and organizer hosts too.
        trace_propagation_targets=[],
        before_send=before_send,
        before_send_span=before_send_span,
        before_send_log=before_send_log,
        before_send_check_in=before_send_check_in,
        # boto3's spans name the profile picture bucket's URL and object
        # keys (#169), so its integration, which sentry-sdk turns on by
        # itself when boto3 is installed, stays off.
        disabled_integrations=[Boto3Integration()],
        integrations=[
            # Transactions are named by URL pattern, never the path with
            # its codes. Cache spans stay off: cache keys can hold a
            # client IP.
            DjangoIntegration(cache_spans=False),
            CeleryIntegration(
                monitor_beat_tasks=True,
                exclude_beat_tasks=[
                    f"^{re.escape(name)}$"
                    for name in (
                        REPLAY_MONITOR_SLUG,
                        STATUS_PAGE_BEAT_ENTRY,
                        *OPERATIONS_BEAT_ENTRIES,
                    )
                ],
            ),
            # sentry-sdk 3 no longer turns this on by itself. Error records
            # become events, as before; records become Sentry logs only
            # with SENTRY_ENABLE_LOGS.
            LoggingIntegration(
                level=logging.INFO if enable_logs else None,
                event_level=logging.ERROR,
            ),
        ],
    )
    # Django logs every request for a host outside ALLOWED_HOSTS at error
    # level. Scanners send these all day; they are not OPEN's errors.
    # sentry-sdk 3 names the two: ignore_logger_for_events covers events
    # and breadcrumbs, ignore_logger covers Sentry logs.
    ignore_logger_for_events("django.security.DisallowedHost")
    ignore_logger("django.security.DisallowedHost")
    # urllib3's records name request targets, hosts, and addresses, where
    # webhook secrets live (#120, ADR 0065). The outbound client also drops
    # them for its own requests (apps/outbound_http/client.py).
    # boto3's records name the profile picture bucket's URL and object
    # keys (#169).
    for name in (
        "urllib3",
        "urllib3.*",
        "boto3",
        "boto3.*",
        "botocore",
        "botocore.*",
        "s3transfer",
        "s3transfer.*",
    ):
        ignore_logger_for_events(name)
        ignore_logger(name)
