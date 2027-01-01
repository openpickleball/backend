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
- in every remaining string, a URL or a path too, email addresses (also
  with a URL-encoded at sign), bearer tokens, ``name=value`` secrets, and
  IP addresses are replaced;
- the admin's path (``ADMIN_URL``, ADR 0045) is written ``/[admin]``, as in
  the logs, except in the place of an error in the code (a file, module, or
  function name). No hook sees an envelope's headers, so ``OpenTransport``
  cleans them: a trace header keeps only the names Sentry needs, each value
  scrubbed or checked for its shape;
- a log is the message of the record's runtime line, with its request or
  task, its status code, and its exception's class
  (``config.logging.SafeRecordFilter``, ADR 0183), never an extra, a
  parameter, or the line's ``stack`` field;
- Valkey spans and breadcrumbs keep only the command name, never the
  key, and outgoing HTTP spans and breadcrumbs keep only the method,
  scheme, and host.

SQL spans and breadcrumbs carry the query text with placeholders only:
``data_collection``'s ``database_query_data`` stays off.
"""

import logging
import re
from array import array
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from functools import lru_cache
from typing import Any, Final, cast
from urllib.parse import urlsplit

import sentry_sdk
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from sentry_sdk.envelope import Envelope
from sentry_sdk.integrations.boto3 import Boto3Integration
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import (
    LoggingIntegration,
    ignore_logger,
    ignore_logger_for_events,
)
from sentry_sdk.transport import HttpTransport
from sentry_sdk.types import Event, Hint, Log, SpanJSON

FILTERED: Final = "[Filtered]"

# The one Celery Beat entry with a cron monitor (#142, ADR 0169). Through the
# Celery integration, beat checks in when it sends the task and the worker
# when the task ends, so the monitor reports a stopped beat or worker, which
# nothing on the worker can report itself. Every other entry is watched by
# config/scheduled_jobs.py, which reports a late or failing job as an error
# event. Those events must keep their fingerprint in the scrub hooks.
HEARTBEAT_BEAT_ENTRY: Final = "worker-heartbeat"
# Matches every other entry's name. The SDK adds "$" to a pattern that does
# not end in one, so this ends in ".*$": a bare lookahead would match no name.
OTHER_BEAT_ENTRIES: Final = f"^(?!{re.escape(HEARTBEAT_BEAT_ENTRY)}$).*$"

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
# The fields of a runtime line that config.logging.context_fields adds to a
# Sentry log (#956, ADR 0183). A field added to one is added to both.
_KEPT_LOG_ATTRIBUTES: Final = frozenset(
    {"request_id", "task_name", "task_id", "queue", "status_code", "exc_type"}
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
# An address in a URL, whose at sign and dots can be encoded once or more.
_ENCODED_EMAIL: Final = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}(?:@|%(?:25){0,8}40)[A-Za-z0-9-]{1,63}"
    r"(?:(?:\.|%(?:25){0,8}2E)[A-Za-z0-9-]{1,63}){1,8}",
    re.IGNORECASE,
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


# The rules for paths run on the whole text, so they must take linear time.
# Then longer text is cut, so the other rules stay cheap on any input.
_MAX_TEXT: Final = 16384
_TRUNCATED: Final = " [truncated]"


def scrub_text(text: str) -> str:
    """Replace emails, tokens, named secrets, IP addresses, Log in with OPEN
    consent handles, rating card tokens, and the admin's path in text."""
    paths = _admin_paths(text)
    if not paths:
        # A rule or the cut can still lay one bare, by taking the letters
        # that stood right before or after it.
        return without_admin_path(_scrub_secrets(text))
    # The admin's path can stand in an address or a token. Written first, it
    # would break them in parts that no rule knows. Written last, a part of
    # it could be left where a rule took the other part. So the rules see the
    # text as it is, and each character they keep is traced to its place.
    traced = _Traced(text)
    for pattern, replace in _PATH_RULES:
        traced.sub(pattern, replace)
    traced.cut()
    for pattern, replace in _RULES:
        traced.sub(pattern, replace)
    return _write_admin_paths(traced, paths)


def _ipv6(match: re.Match[str]) -> str:
    found = match.group(0)
    return FILTERED if "::" in found or found.count(":") >= 5 else found


type _Replace = Callable[[re.Match[str]], str]

# In this order. An address on an IP host goes whole, so emails come first.
# IPv4 before IPv6, so a mapped address loses every octet.
_RULES: Final[tuple[tuple[re.Pattern[str], _Replace], ...]] = (
    (_EMAIL, lambda match: FILTERED),
    (_IPV4, lambda match: FILTERED),
    (_BEARER, lambda match: f"{match.group(1)} {FILTERED}"),
    (_NAMED_SECRET, lambda match: f"{match.group(1)}={FILTERED}"),
    (_COLON_SECRET, lambda match: f"{match.group(1)}{FILTERED}"),
    (_DETAIL, lambda match: f"DETAIL: {FILTERED}"),
    (_INPUT_VALUE, lambda match: f"input_value={FILTERED}"),
    (_KEY_DETAIL, lambda match: f"{match.group(1)}=({FILTERED})"),
    (_IPV6, _ipv6),
    # Last: it can take the name of a secret, such as in "q%40api.token=x",
    # which the rules above need to find the value.
    (_ENCODED_EMAIL, lambda match: FILTERED),
)


def _scrub_secrets(text: str) -> str:
    """Every rule of ``scrub_text`` but the admin's path. A file, module, or
    function name gets only these: the path can be an ordinary word, such as
    ``operations/``, and Sentry groups events by these names."""
    # Paths go before every other rule, and before the cut: one that changed
    # or cut off part of a path or a token would hide the rest of it.
    text = without_path_tokens(text)
    if len(text) > _MAX_TEXT:
        text = text[:_MAX_TEXT] + _TRUNCATED
    for pattern, replace in _RULES:
        text = pattern.sub(replace, text)
    return text


def _same_start(one: str, other: str) -> int:
    """How many characters the two have in common at their start."""
    for at, (first, second) in enumerate(zip(one, other, strict=False)):
        if first != second:
            return at
    return min(len(one), len(other))


class _Traced:
    """Text that knows, for each character, its place in the first text, or
    -1 for a character that a rule wrote."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.places = array("q", range(len(text)))

    def sub(self, pattern: re.Pattern[str], replace: _Replace) -> None:
        texts: list[str] = []
        places = array("q")
        end = 0
        for match in pattern.finditer(self.text):
            found, written = match.group(0), replace(match)
            # A rule keeps the start of what it found, such as a name.
            kept = _same_start(found, written)
            places += self.places[end : match.start() + kept]
            places += array("q", [-1]) * (len(written) - kept)
            texts += (self.text[end : match.start()], written)
            end = match.end()
        if texts:
            self.text = "".join((*texts, self.text[end:]))
            self.places = places + self.places[end:]

    def cut(self) -> None:
        if len(self.text) > _MAX_TEXT:
            self.text = self.text[:_MAX_TEXT] + _TRUNCATED
            self.places = self.places[:_MAX_TEXT]
            self.places += array("q", [-1]) * len(_TRUNCATED)


def _write_admin_paths(traced: _Traced, paths: list[tuple[int, int]]) -> str:
    """The text with ``/[admin]`` for each of ``paths``, which are places in
    the first text, also where only part of one is left."""
    # Places only grow, so what is left of the paths comes in their order.
    left: dict[int, list[int]] = {}
    number = 0
    for at, place in enumerate(traced.places):
        if place < 0:
            continue
        while number < len(paths) and paths[number][1] <= place:
            number += 1
        if number == len(paths):
            break
        if paths[number][0] <= place:
            left.setdefault(number, []).append(at)
    written = list(traced.text)
    for places in left.values():
        # A slash alone names nothing.
        if any(written[at].isalnum() for at in places):
            written[places[0]] = ADMIN_MARK
            for at in places[1:]:
                written[at] = ""
    # Once more, for a path that only now stands alone: the word before it
    # read as the path, and a rule took that one.
    return without_admin_path("".join(written))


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
            without_admin_path(key) if isinstance(key, str) else key: (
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
# take quadratic time. It also hides a value right after another one, so a run
# of them is one match.
_SIGNED_VALUE: Final = re.compile(
    r"(?<![\w-])(?:[\w-]{8,}(?::|%3A)[0-9A-Z]{4,10}(?::|%3A)[\w-]{43})+",
    re.ASCII | re.IGNORECASE,
)
# The start of a Log in with OPEN consent path (#75), whose handle is as good
# as a token while it lives but has no shape of its own, and of a rating
# card's address. Nothing after it is trusted to end the secret.
_SECRET_PATH: Final = re.compile(
    r"(/me/+link-requests|/embed/+v2/+cards).+", re.IGNORECASE | re.DOTALL
)


_PATH_RULES: Final[tuple[tuple[re.Pattern[str], _Replace], ...]] = (
    (_SIGNED_VALUE, lambda match: FILTERED),
    (_SECRET_PATH, lambda match: f"{match.group(1)}/{FILTERED}"),
)


def without_path_tokens(text: str) -> str:
    """``text`` without any signed value, and with everything after the start
    of a consent path (``/api/v1/me/link-requests/<handle>``) or a rating
    card address (``/embed/v2/cards/<token>``) replaced, to the end of the
    text. What follows the address is lost with it."""
    for pattern, replace in _PATH_RULES:
        text = pattern.sub(replace, text)
    return text


# What stands for the admin's path.
ADMIN_MARK: Final = "/[admin]"
# A slash as text can hold it: plain, or URL-encoded once or more.
_SLASH: Final = r"(?:/|%(?:25){0,8}2F)"
# Where a path can start without its first slash: not inside a word, but
# after an encoded character or an escape such as "\n".
_PATH_START: Final = r"(?:(?<![\w-])|(?<=%[0-9A-F]{2})|(?<=\\[nrt]))"


@lru_cache(maxsize=8)
def _admin_path_pattern(stem: str) -> re.Pattern[str]:
    """Matches the admin's path in text, and captures what to keep after it.
    ``stem`` has no slash at its ends.

    With its first slash it always counts. Without it, as in Django's
    ``NoReverseMatch``, an ordinary word such as ``admin`` counts only before
    a slash. A stem with a hyphen, an underscore, or a digit is no ordinary
    word, so it counts alone too.
    """
    # NoReverseMatch quotes a route as a regular expression, and a repr of it
    # doubles each backslash. The number of them is bounded, so long text
    # costs little.
    path = _SLASH.join(
        r"\\{0,8}-".join(re.escape(part) for part in segment.split("-"))
        for segment in stem.split("/")
    )
    end = r"(?![\w-])"
    if re.search("[A-Za-z]", stem) and re.search("[0-9_-]", stem):
        pattern = rf"(?:{_SLASH}|{_PATH_START}){path}{end}()"
    else:
        # A page can have the same ordinary name: with the admin at
        # operations/, its Operations page is /operations/operations/. That
        # name is kept, also in text that went through here before.
        pattern = (
            rf"(?:{_SLASH}{path}{end}|{_PATH_START}{path}(?={_SLASH})|/\[admin\])"
            rf"((?:{_SLASH}{path}{end})?)"
        )
    # Django routes paths case-sensitively, but a 404 can still spell the
    # admin's path in another case.
    return re.compile(pattern, re.IGNORECASE)


def _admin_paths(text: str) -> list[tuple[int, int]]:
    """Where the admin's path (``ADMIN_URL``, ADR 0045) stands in ``text``.

    Settings are read only once Django has loaded them: gunicorn's master
    formats its own lines before any settings exist, and Sentry starts while
    they load. Reading them here must never load them.
    """
    try:
        if not settings.configured:
            return []
        admin_url = str(getattr(settings, "ADMIN_URL", "") or "")
    except (ImproperlyConfigured, AttributeError):
        return []
    stem = admin_url.strip("/")
    if not stem:
        return []
    return [
        (match.start(), match.start(1))
        for match in _admin_path_pattern(stem).finditer(text)
    ]


def without_admin_path(text: str) -> str:
    """``text`` with the admin's path written ``/[admin]``, and no other
    change. Never use the result as the input of ``scrub_text``: the mark can
    stand in an address or a token, which its rules then no longer know."""
    parts: list[str] = []
    end = 0
    for start, stop in _admin_paths(text):
        parts += (text[end:start], ADMIN_MARK)
        end = stop
    return "".join((*parts, text[end:]))


def _without_query(url: str) -> str:
    """The URL with no query. Its path still has to be scrubbed."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return FILTERED
    if not parts.scheme:
        return url
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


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
        return f"{method} {scrub_text(_origin(url))}" if url else method
    return scrub_text(name)


def _scrub_attribute(key: str, value: Any) -> Any:
    """Scrub the value of a span's or a log's attribute."""
    if key.startswith("code.") and isinstance(value, str):
        return _scrub_secrets(value)
    return _scrub(value)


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
            return True, scrub_text(_origin(value))
        return True, scrub_text(_without_query(value))
    return True, _scrub_attribute(key, value)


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


# What a stack frame says about its place in the code.
_CODE_KEYS: Final = ("filename", "abs_path", "module", "function")


def _stack_frames(event: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """Every stack frame of an event: of its exceptions, its threads, and
    its own."""
    holders: list[Any] = [event]
    for name in ("exception", "threads"):
        group = event.get(name)
        values = group.get("values") if isinstance(group, Mapping) else group
        if isinstance(values, list | tuple):
            holders.extend(values)
    for holder in holders:
        stack = holder.get("stacktrace") if isinstance(holder, Mapping) else None
        frames = stack.get("frames") if isinstance(stack, Mapping) else None
        if isinstance(frames, list | tuple):
            yield from (frame for frame in frames if isinstance(frame, Mapping))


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
    # _scrub keeps the shape of the event, so the frames are in step.
    for given, frame in zip(_stack_frames(raw), _stack_frames(scrubbed), strict=True):
        for key in _CODE_KEYS:
            if isinstance(given.get(key), str):
                # _scrub made this frame, so it is a dict.
                cast(dict[str, Any], frame)[key] = _scrub_secrets(given[key])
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
    """Sentry's ``before_send_log``: scrub every log record's text and attributes.

    ``config.logging.SafeRecordFilter`` has already taken out an exception's
    text, which this hook cannot tell apart from other text. It leaves
    ``scrub_text`` to this hook, so a log is safe only after both. The SDK
    drops a log when this hook raises.
    """
    raw = cast(dict[str, Any], log)
    if isinstance(raw.get("body"), str):
        raw["body"] = scrub_text(raw["body"])
    attributes = raw.get("attributes")
    if isinstance(attributes, Mapping):
        # Only the SDK's own attributes, the logger's place in the code, and
        # the context fields of the runtime line are kept. A record's extras
        # (Django passes the request) and the request's attributes (the user
        # agent, the URL) all go. The body is the formatted message, so the
        # separate parameters go too: a parameter alone cannot be told apart
        # from a secret.
        raw["attributes"] = {
            key: _scrub_attribute(str(key), value)
            for key, value in attributes.items()
            if key in _KEPT_LOG_ATTRIBUTES
            or (
                str(key).startswith(_KEPT_LOG_ATTRIBUTE_PREFIXES)
                and not str(key).startswith("sentry.message.parameter")
            )
        }
    return cast(Log, raw)


# What an envelope's trace header can hold that Sentry needs, and the shape
# each value has. The SDK sets them (sentry-sdk 3.1, its Baggage class), but
# replay_id comes only from a client's baggage header. A client can set them
# all, and any other name, with that header.
_TRACE_ID: Final = re.compile(r"[0-9a-f]{32}")
_NUMBER: Final = re.compile(r"[0-9]{1,20}(?:\.[0-9]{1,20})?(?:e-?[0-9]{1,3})?")
_TRACE_VALUES: Final[Mapping[str, re.Pattern[str]]] = {
    "public_key": re.compile("[0-9A-Za-z]{1,64}"),
    "trace_id": _TRACE_ID,
    "replay_id": _TRACE_ID,
    "sample_rate": _NUMBER,
    "sample_rand": _NUMBER,
    "sampled": re.compile("true|false"),
    "org_id": re.compile("[0-9]{1,20}"),
}
_TRACE_TEXTS: Final = frozenset({"release", "environment", "transaction"})
# The version after the name of a release, such as open-app@1.2.3, which
# would otherwise read as an email address.
_RELEASE: Final = re.compile(r"([^@]+)@([0-9]+(?:\.[0-9]+){0,2})")


def _scrub_trace_value(name: str, value: str) -> str | None:
    """A value of the trace header as it may be sent, or None."""
    shape = _TRACE_VALUES.get(name)
    if shape is not None:
        return value if shape.fullmatch(value) else None
    if name == "release" and "@" in value:
        release = _RELEASE.fullmatch(value)
        if release is None:
            return FILTERED
        return f"{scrub_text(release.group(1))}@{release.group(2)}"
    return scrub_text(value)


def scrub_envelope_headers(envelope: Envelope) -> None:
    """Scrub the ``trace`` header of an envelope.

    The SDK puts it on events and spans, and no ``before_send`` hook sees it.
    It holds the transaction's name, and every ``sentry-`` item of the
    request's own baggage header. Only the names Sentry knows are kept. A
    value that has the wrong shape or cannot be scrubbed is left out, and the
    envelope is still sent.
    """
    trace = envelope.headers.pop("trace", None)
    if isinstance(trace, str):
        # The SDK sends none of this kind.
        with suppress(Exception):
            envelope.headers["trace"] = scrub_text(trace)
    if not isinstance(trace, Mapping):
        return
    # A new one: the SDK can still use the one it gave.
    kept: dict[str, str] = {}
    for name, value in trace.items():
        if name not in _TRACE_VALUES and name not in _TRACE_TEXTS:
            continue
        # No log line on an error: it could become another envelope.
        with suppress(Exception):
            scrubbed = _scrub_trace_value(name, value)
            if scrubbed is not None:
                kept[name] = scrubbed
    envelope.headers["trace"] = kept


class OpenTransport(HttpTransport):
    """The SDK's default transport, with the envelope headers scrubbed."""

    def capture_envelope(self, envelope: Envelope) -> None:
        scrub_envelope_headers(envelope)
        super().capture_envelope(envelope)


def init_sentry(
    *,
    dsn: str,
    environment: str,
    release: str | None,
    traces_sample_rate: float,
    enable_logs: bool,
) -> None:
    """Start the Sentry SDK. Settings call this only when ``SENTRY_DSN`` is set."""
    # sentry-sdk 3 no longer turns this on by itself. Error records become
    # events, as before; records become Sentry logs only with
    # SENTRY_ENABLE_LOGS.
    log_integration = LoggingIntegration(
        level=logging.INFO if enable_logs else None,
        event_level=logging.ERROR,
    )
    if enable_logs:
        # Imported here, because config.logging imports this module.
        from config.logging import SafeRecordFilter

        # The handler is private to the SDK, and before_send_log gets no
        # record, so this is the one place to make the record safe. If an
        # upgrade renames the handler, this line must stop startup: without
        # the filter, logs would go out unfiltered.
        handler: logging.Handler = log_integration._logs_handler  # type: ignore[assignment]
        handler.addFilter(SafeRecordFilter())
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
        transport=OpenTransport,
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
                exclude_beat_tasks=[OTHER_BEAT_ENTRIES],
            ),
            log_integration,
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
