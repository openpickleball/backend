"""What the web counts about its requests (#808, ADR 0165, OD5, OD18, OD23).

**No request waits for Valkey.** The middleware adds to a counter in memory.
One thread in each web process, the watcher, writes it to Valkey every
``FLUSH_SECONDS`` through ``config.counters``, in the hash of each 5 minutes.
A process that is killed outright loses at most that much, and a write that
failed is not tried again (OD23).

**The watcher also looks at its process once a second,** on the whole second,
so all processes look at the same moment. A look counts as ``looks``, and as
``busy`` when a request is being handled. So a request that never ends is seen
too. How many processes were busy in the same second is the number of requests
at once. A window without ``looks`` was not counted at all, and is a gap.

**The fields.** Each is a word, then names from code (OD2):

- ``result:<area>:<result>`` and ``time:<area>:<range>`` for each request
- ``limited:<area>`` for each 429
- ``errors:<operation>`` and ``slow:<operation>``: an operation is recorded
  only for a server error or a slow request (OD5)
- ``partner:<code>`` and ``partner_field:<code>`` for a refused partner request
- ``looks``, ``busy``, ``on:<second>``, and ``up:<second>`` from the watcher
- ``restarts`` and ``timeouts`` from ``gunicorn.conf.py``

Never a path as sent, a header, a body, an application, or an Account (OD3).
The sign-in area is in no ranking and has no count of 429s (OD32). Nor is there
a code of a refused token or an error of OAuth, also not as ``other``: only
superusers may see how often OPEN refuses a token
(``config/security_counts.py``, OD26).

Health checks are not counted, but they do keep a process busy. gunicorn
answers a request that it cannot read itself, so none of those is counted.
"""

import json
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from enum import StrEnum
from functools import lru_cache
from typing import TYPE_CHECKING, Final, Literal

from django.http import Http404, HttpRequest, HttpResponseBase
from django.urls import ResolverMatch, resolve
from sentry_sdk.scope import Scope, ScopeType, use_isolation_scope, use_scope

from config import counters, response_times
from config.counters import Command
from config.health_probe import PROBE_PATHS
from config.request_labels import (
    OPERATION_IDS,
    OTHER,
    PARTNER_CODES,
    PARTNER_FIELD_CODES,
    TOKEN_REFUSALS,
)

if TYPE_CHECKING:
    from ninja.operation import Operation

    from apps.matches.submission_format import SubmissionFailureOut

logger = logging.getLogger(__name__)


class Area(StrEnum):
    """The parts of OPEN that requests are counted by (OD5)."""

    APP = "app"
    PARTNER = "partner"
    SIGN_IN = "sign_in"
    PUBLIC = "public"
    ADMIN = "admin"
    OTHER = "other"


class Result(StrEnum):
    SUCCESS = "2xx"
    REDIRECT = "3xx"
    REFUSED = "4xx"
    SERVER_ERROR = "5xx"


# A request that takes longer is slow.
SLOW_REQUEST_SECONDS: Final = 1.0
FLUSH_SECONDS: Final = 10
# How often a process says that it is there.
UP_SECONDS: Final = 30
# An error in counting is logged once in this time.
LOG_SECONDS: Final = 30
# A partner's error answer over this many bytes is not read.
MAX_ANSWER_BYTES: Final = 64 * 1024
# Two are in use while one is written. More means that nothing writes them.
MAX_WINDOWS: Final = 4
WATCHER: Final = "open-request-counters"

_time = time.time
_clock = time.monotonic


# The counts of this process


class _Process:
    """What one process holds. A forked process makes its own."""

    def __init__(self) -> None:
        self.pid = os.getpid()
        # gunicorn's abort handler may count in the middle of a count of the
        # same thread.
        self.lock = threading.RLock()
        # The start of each 5 minutes, and its fields.
        self.windows: dict[int, Counter[str]] = {}
        # The requests being handled now.
        self.going = 0
        self.looked = 0
        self.logged_at: float | None = None
        self.thread: threading.Thread | None = None
        self.stopping = threading.Event()

    def add(self, at: float, fields: Iterable[tuple[str, int]]) -> None:
        window = counters.window_start(at)
        with self.lock:
            if window not in self.windows and len(self.windows) >= MAX_WINDOWS:
                del self.windows[min(self.windows)]
            counts = self.windows.setdefault(window, Counter())
            for name, count in fields:
                counts[name] += count


_process: _Process | None = None
_making = threading.RLock()


def _here() -> _Process:
    global _process
    found = _process
    if found is None or found.pid != os.getpid():
        with _making:
            found = _process
            if found is None or found.pid != os.getpid():
                found = _process = _Process()
    return found


def forget() -> None:
    """Drop what this process holds. For tests."""
    global _process
    if _process is not None:
        _process.stopping.set()
    _process = None


def _log(error: Exception) -> None:
    """Only the class of the error (OD18), and not once for each request."""
    process = _here()
    now = time.monotonic()
    if process.logged_at is None or now - process.logged_at >= LOG_SECONDS:
        process.logged_at = now
        logger.warning("The requests were not counted: %s", type(error).__name__)


# The watcher


def start() -> None:
    """Start the watcher, once in each process.

    Never call it in a process that forks: a fork beside a second thread can
    hang the child.
    """
    process = _here()
    if process.thread is not None:
        return
    with process.lock:
        if process.thread is not None:
            return
        thread = threading.Thread(
            target=_watch, args=[process], name=WATCHER, daemon=True
        )
        thread.start()
        # Only one that runs is kept, so the next request tries again.
        process.thread = thread


def _watch(process: _Process) -> None:
    """The scopes are new, so nothing here joins the trace of the request that
    started the thread (as in ``counters``)."""
    flushed = time.monotonic()
    with (
        use_isolation_scope(Scope(ty=ScopeType.ISOLATION)),
        use_scope(Scope(ty=ScopeType.CURRENT)),
    ):
        while not process.stopping.wait(1 - time.time() % 1):
            try:
                _look(process, time.time())
                if time.monotonic() - flushed >= FLUSH_SECONDS:
                    flushed = time.monotonic()
                    _flush(process)
            except Exception as exc:  # The next second is another try.
                _log(exc)


def _look(process: _Process, now: float) -> None:
    second = int(now)
    # The wait may end a little early, and then again on time.
    if second == process.looked:
        return
    process.looked = second
    at = second - counters.window_start(second)
    fields = [("looks", 1)]
    if going := process.going:
        fields += [("busy", 1), (f"on:{at}", going)]
    if at % UP_SECONDS == 0:
        fields.append((f"up:{at}", 1))
    process.add(second, fields)


def _flush(process: _Process) -> None:
    with process.lock:
        windows, process.windows = process.windows, {}
    commands: list[Command] = []
    for window, counts in windows.items():
        key = counters.window_key("web", window)
        commands += [("HINCRBY", key, name, count) for name, count in counts.items()]
        commands.append(("EXPIRE", key, counters.KEEP_SECONDS))
    if commands:
        counters.write(commands)


def flush() -> None:
    """Write what this process has counted. It waits for Valkey, at most
    ``counters.WAIT_SECONDS``. While the watcher writes, it waits for that
    write first, about 0.35 seconds in all."""
    _flush(_here())


def stop() -> None:
    """End the watcher and write what is left, as the process ends."""
    process = _here()
    process.stopping.set()
    if process.thread is not None:
        process.thread.join(counters.WAIT_SECONDS)
    _flush(process)


def note(what: Literal["restarts", "timeouts"]) -> None:
    """Count something that happened to the process itself."""
    _here().add(_time(), [(what, 1)])


# Which area and operation a request belongs to

_API: Final = "api/v1/"
_OAUTH: Final = "oauth/"
# Everything but the admin, whose address is a setting. What is left under
# ``api/v1/`` is the API's document and its pages.
_MOUNTS: Final = (
    ("_allauth/", Area.SIGN_IN),
    # The page that a player opens in Log in with OPEN. The other addresses
    # under ``oauth/`` are called by a partner's server or an AI assistant,
    # and ``oauth/exchange/`` by OPEN's own MCP server (#945).
    ("oauth/authorize/", Area.SIGN_IN),
    (_OAUTH, Area.PARTNER),
    ("embed/", Area.PUBLIC),
    (".well-known/", Area.PUBLIC),
    (_API, Area.PUBLIC),
)


def _operation_area(operation: "Operation") -> Area:
    from apps.partners.auth import PartnerAuth

    if any(isinstance(auth, PartnerAuth) for auth in operation.auth_callbacks):
        return Area.PARTNER
    return Area.APP if operation.auth_callbacks else Area.PUBLIC


@lru_cache(maxsize=1)
def _routes() -> dict[str, dict[str, tuple[Area, str | None]]]:
    """The area and the operation id of each method of each API route.

    The empty method is for one that no operation takes: it has the area of
    the route's first operation.
    """
    from config.api import api

    found: dict[str, dict[str, tuple[Area, str | None]]] = {}
    for router in api._get_bound_routers():
        # ninja makes one pattern for each operation, in this order.
        operations = [
            operation
            for view in router.path_operations.values()
            for operation in view.operations
        ]
        patterns = router.urls_paths(router.prefix)
        for pattern, operation in zip(patterns, operations, strict=True):
            methods = found.setdefault(f"{_API}{pattern.pattern}", {})
            area = _operation_area(operation)
            methods.setdefault("", (area, None))
            for method in operation.methods:
                methods.setdefault(method, (area, operation.operation_id))
    return found


def _place(match: ResolverMatch, method: str) -> tuple[Area, str | None]:
    """The area of a route, and its operation if it has one."""
    if "admin" in match.app_names:
        return Area.ADMIN, None
    if methods := _routes().get(match.route):
        return methods.get(method) or methods[""]
    for prefix, area in _MOUNTS:
        if match.route.startswith(prefix):
            return area, None
    return Area.OTHER, None


def _match(request: HttpRequest) -> ResolverMatch | None:
    """The route. A middleware may answer before Django looks it up."""
    if request.resolver_match is not None:
        return request.resolver_match
    try:
        return resolve(request.path_info)
    except Http404:
        return None


# The names that a request counts under

_OPERATIONS: Final = frozenset(OPERATION_IDS)
_CODES: Final = frozenset(PARTNER_CODES)
_FIELD_CODES: Final = frozenset(PARTNER_FIELD_CODES)
# Where the bulk endpoint leaves the codes of each match that it refused.
_FAILURES: Final = "_open_counted_failures"


def _result(status: int) -> Result:
    if status >= 500:
        return Result.SERVER_ERROR
    if status >= 400:
        return Result.REFUSED
    return Result.REDIRECT if status >= 300 else Result.SUCCESS


def _names(
    request: HttpRequest, response: HttpResponseBase | None, took: float
) -> Iterator[str]:
    match = _match(request)
    area, operation = (
        (Area.OTHER, None)
        if match is None
        else _place(match, (request.method or "").upper())
    )
    status = 500 if response is None else response.status_code
    result = _result(status)
    yield f"result:{area}:{result}"
    yield f"time:{area}:{response_times.label_for(took)}"
    if area is Area.SIGN_IN:
        return
    label = operation if operation in _OPERATIONS else OTHER
    if status == 429:
        yield f"limited:{area}"
    if result is Result.SERVER_ERROR:
        yield f"errors:{label}"
    if took > SLOW_REQUEST_SECONDS:
        yield f"slow:{label}"
    if area is Area.PARTNER:
        if response is not None and result is Result.REFUSED:
            code, field_codes = _codes_of(response)
            # OAuth answers with ``error``, so an answer there without a
            # ``code`` may be a refused token, also when it cannot be read.
            if isinstance(code, str) or not _is_oauth(match):
                yield from _code_names(code, field_codes)
        for code, field_codes in getattr(request, _FAILURES, ()):
            yield from _code_names(code, field_codes)


def _code_names(code: object, field_codes: Iterable[object]) -> Iterator[str]:
    if isinstance(code, str) and code in TOKEN_REFUSALS:
        return
    yield f"partner:{_known(code, _CODES)}"
    # Once for each answer, however many fields have it.
    for name in {_known(one, _FIELD_CODES) for one in field_codes}:
        yield f"partner_field:{name}"


def _known(code: object, codes: frozenset[str]) -> str:
    return code if isinstance(code, str) and code in codes else OTHER


def _is_oauth(match: ResolverMatch | None) -> bool:
    """Whether this is the token, the revoke, or the exchange endpoint."""
    return match is not None and match.route.startswith(_OAUTH)


def _codes_of(response: HttpResponseBase) -> tuple[object, list[object]]:
    """The code of an error answer, and those of its fields."""
    content = getattr(response, "content", b"")
    if response.streaming or len(content) > MAX_ANSWER_BYTES:
        return None, []
    try:
        answer = json.loads(content)
    except (ValueError, RecursionError):
        return None, []
    if not isinstance(answer, dict):
        return None, []
    errors = answer.get("errors")
    fields = errors if isinstance(errors, list) else []
    return answer.get("code"), [
        one.get("code") for one in fields if isinstance(one, dict)
    ]


def note_failures(
    request: HttpRequest, failures: "Iterable[SubmissionFailureOut]"
) -> None:
    """Tell the middleware the codes of the matches that a bulk request
    refused. Its answer is a 200, so nothing else counts them.

    The other matches are recorded by now, so this never raises."""
    try:
        codes = [(one.code, [error.code for error in one.errors]) for one in failures]
        setattr(request, _FAILURES, codes)
    except Exception as exc:  # Counting must never change the answer.
        _log(exc)


# The middleware


class RequestCountersMiddleware:
    """Counts each request after its answer. It never changes an answer, and
    never stops an exception, such as the SystemExit that ends a request over
    gunicorn's time limit."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        process = _here()
        try:
            start()
        except Exception as exc:  # Counting must never change the answer.
            _log(exc)
        with process.lock:
            process.going += 1
        response: HttpResponseBase | None = None
        began = _clock()
        try:
            response = self.get_response(request)
            return response
        finally:
            took = _clock() - began
            with process.lock:
                process.going -= 1
            _count(process, request, response, took)


def _count(
    process: _Process,
    request: HttpRequest,
    response: HttpResponseBase | None,
    took: float,
) -> None:
    try:
        if request.path_info not in PROBE_PATHS:
            names = _names(request, response, took)
            process.add(_time(), [(name, 1) for name in names])
    except Exception as exc:  # Counting must never change the answer.
        _log(exc)


# Reading


def read_counts(starts: Iterable[float]) -> list[dict[str, int]]:
    """What the web counted in each 5 minutes from ``starts``. Raises when
    Valkey fails."""
    windows = counters.read(
        [("HGETALL", counters.window_key("web", at)) for at in starts]
    )
    return [{name: int(n) for name, n in window.items()} for window in windows]
