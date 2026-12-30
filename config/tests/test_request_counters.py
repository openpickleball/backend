"""What the web counts about its requests (#808, ADR 0165, OD5, OD18, OD23,
OD32). Made-up data only."""

import json
import logging
import re
import socket
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from statistics import median
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.test import Client, RequestFactory
from django.urls import URLPattern, URLResolver, get_resolver
from django.urls.resolvers import ResolverMatch

from apps.operations.models import Sample
from apps.operations.services import take_samples
from apps.partners.auth import PartnerAuth
from apps.players.tests.factories import PlayerFactory
from config import counters, request_counters
from config.api import api
from config.logging import JsonFormatter
from config.request_counters import Area, RequestCountersMiddleware
from config.request_labels import OPERATION_IDS
from config.tests.counter_store import CounterStore

# The first import, before the autouse fixtures replace them.
REAL_START = request_counters.start
REAL_CONNECT = counters._connect
WAIT = counters.WAIT_SECONDS
LOGGER = "config.request_counters"
# The start of a window.
START = 1_767_000_300
SECRET = "robin.quillfeather"


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The made-up time, in epoch seconds."""
    at = [float(START)]
    monkeypatch.setattr(request_counters, "_time", lambda: at[0])
    return at


@pytest.fixture
def took(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """How long each request takes."""
    seconds = [0.03]
    clock = [0.0]

    def tick() -> float:
        # Read once before and once after each request.
        clock[0] += seconds[0]
        return clock[0]

    monkeypatch.setattr(request_counters, "_clock", tick)
    return seconds


@pytest.fixture
def counted(counter_store: CounterStore) -> Callable[[], dict[str, int]]:
    """What the store holds of the requests, all windows together."""

    def read() -> dict[str, int]:
        request_counters.flush()
        found: Counter[str] = Counter()
        for key, fields in counter_store.hashes.items():
            if key.startswith("open-counters:web:"):
                found.update({name: int(n) for name, n in fields.items()})
        return dict(found)

    return read


def _middleware(answer: Callable[[HttpRequest], Any]) -> RequestCountersMiddleware:
    return RequestCountersMiddleware(answer)


def _ok(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


# The areas (OD5)


@pytest.mark.django_db
@pytest.mark.usefixtures("took")
@pytest.mark.parametrize(
    ("method", "path", "fields"),
    [
        ("get", "/api/v1/me/player", {"result:app:4xx": 1}),
        ("get", "/api/v1/status/ratings", {"result:public:2xx": 1}),
        ("get", "/api/v1/openapi.json", {"result:public:2xx": 1}),
        ("get", "/.well-known/security.txt", {"result:public:2xx": 1}),
        ("get", "/embed/v2/card.js", {"result:public:2xx": 1}),
        ("get", "/_allauth/browser/v1/auth/session", {"result:sign_in:4xx": 1}),
        ("post", "/_allauth/app/v1/auth/login", {"result:sign_in:4xx": 1}),
        ("get", "/admin/login/", {"result:admin:2xx": 1}),
        ("get", "/no/such/path", {"result:other:4xx": 1}),
        ("get", "/api/v1/no-such-path", {"result:other:4xx": 1}),
        # Answered by CommonMiddleware before the view was looked up.
        ("get", "/admin", {"result:other:3xx": 1}),
        (
            "get",
            "/api/v1/partner/organizers",
            # A refused token is on the Security tab only (OD26, #816).
            {"result:partner:4xx": 1},
        ),
        # A method that no operation takes.
        (
            "delete",
            "/api/v1/partner/organizers",
            {"result:partner:4xx": 1, "partner:other": 1},
        ),
        (
            "post",
            "/oauth/token/",
            {"result:partner:4xx": 1},
        ),
    ],
)
def test_a_request_counts_in_its_area(
    client: Client,
    counted: Callable[[], dict[str, int]],
    method: str,
    path: str,
    fields: dict[str, int],
) -> None:
    getattr(client, method)(path)

    area = next(iter(fields)).split(":")[1]
    assert counted() == fields | {f"time:{area}:to_50ms": 1}


@pytest.mark.django_db
def test_an_answer_before_the_view_is_known_counts_in_the_area_of_its_path(
    client: Client, settings: Any, counted: Callable[[], dict[str, int]]
) -> None:
    too_large = "x" * (settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1)
    client.post("/api/v1/partner/matches", too_large, content_type="application/json")
    client.options(
        "/api/v1/me/player",
        headers={
            "Origin": settings.FRONTEND_URL,
            "Access-Control-Request-Method": "GET",
        },
    )

    found = counted()
    assert found["result:partner:4xx"] == 1
    assert found["partner:too_large"] == 1
    assert found["result:app:2xx"] == 1


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/api/v1/health/live", "/api/v1/health/ready"])
@pytest.mark.parametrize("host", ["testserver", "10.0.0.7"])
def test_a_health_check_is_not_counted(
    client: Client, counted: Callable[[], dict[str, int]], path: str, host: str
) -> None:
    client.get(path, headers={"Host": host})

    assert counted() == {}


def _patterns(
    found: list[URLPattern | URLResolver], route: str = "", apps: tuple[str, ...] = ()
) -> Iterator[ResolverMatch]:
    """Every URL pattern of the project, as Django would match it."""
    for one in found:
        whole = route + str(one.pattern)
        if isinstance(one, URLResolver):
            names = (*apps, one.app_name) if one.app_name else apps
            yield from _patterns(one.url_patterns, whole, names)
        else:
            yield ResolverMatch(
                one.callback, (), {}, one.name, app_names=list(apps), route=whole
            )


def test_every_url_pattern_has_an_area() -> None:
    """A new mount needs its area in ``_MOUNTS``."""
    matches = list(_patterns(get_resolver().url_patterns))
    assert len(matches) > 300

    without = {
        match.route
        for match in matches
        if request_counters._place(match, "GET")[0] is Area.OTHER
    }

    assert not without


def test_every_operation_counts_in_the_area_of_its_sign_in() -> None:
    found: dict[str, tuple[Area, str | None]] = {}
    expected: dict[str, tuple[Area, str | None]] = {}
    routes = {m.route: m for m in _patterns(get_resolver().url_patterns)}
    document = json.loads(
        (django_settings.BASE_DIR / "openapi/openapi.json").read_text()
    )
    for path, item in document["paths"].items():
        route = re.sub(r"{(\w+)}", r"<\1>", path.lstrip("/"))
        match = routes.get(route) or next(
            m for r, m in routes.items() if re.sub(r"<\w+:", "<", r) == route
        )
        for method, operation in item.items():
            name = operation["operationId"]
            found[name] = request_counters._place(match, method.upper())
    for router in api._get_bound_routers():
        for view in router.path_operations.values():
            for operation in view.operations:
                auth = operation.auth_callbacks
                area = (
                    Area.PARTNER
                    if any(isinstance(one, PartnerAuth) for one in auth)
                    else Area.APP
                    if auth
                    else Area.PUBLIC
                )
                name = str(operation.operation_id)
                expected[name] = (area, name)

    assert found == expected
    assert set(found) > set(OPERATION_IDS)


# Results, times, errors, and slow requests


@pytest.mark.usefixtures("now", "took")
@pytest.mark.parametrize(
    ("status", "result"),
    [(200, "2xx"), (204, "2xx"), (304, "3xx"), (404, "4xx"), (503, "5xx")],
)
def test_a_request_counts_by_the_class_of_its_status(
    rf: RequestFactory,
    counted: Callable[[], dict[str, int]],
    status: int,
    result: str,
) -> None:
    _middleware(lambda _: HttpResponse(status=status))(rf.get("/api/v1/status/network"))

    assert counted()[f"result:public:{result}"] == 1


@pytest.mark.usefixtures("now")
def test_od5_an_ordinary_request_records_no_operation(
    rf: RequestFactory, took: list[float], counted: Callable[[], dict[str, int]]
) -> None:
    took[0] = 1.0
    for path in ("/api/v1/me/player", "/api/v1/status/network", "/nowhere"):
        for status in (200, 302, 404, 429):
            answer = HttpResponse(status=status)
            _middleware(lambda _, answer=answer: answer)(rf.get(path))  # type: ignore[misc]

    found = counted()

    assert {name.split(":")[0] for name in found} == {"result", "time", "limited"}
    assert found["limited:app"] == found["limited:other"] == 1


@pytest.mark.usefixtures("now")
def test_only_a_server_error_or_a_slow_request_records_its_operation(
    rf: RequestFactory, took: list[float], counted: Callable[[], dict[str, int]]
) -> None:
    fails = _middleware(lambda _: HttpResponse(status=500))
    fails(rf.get("/api/v1/me/player"))
    took[0] = 1.01
    works = _middleware(_ok)
    works(rf.get("/api/v1/status/network"))
    works(rf.get("/admin/login/"))
    # The route is known, and no operation takes the method.
    works(rf.delete("/api/v1/status/network"))

    found = {n: c for n, c in counted().items() if n[:5] in ("error", "slow:")}

    assert found == {
        "errors:get_my_player": 1,
        "slow:get_network_status": 1,
        "slow:other": 2,
    }


@pytest.mark.usefixtures("now")
def test_od32_the_sign_in_area_is_in_no_ranking_and_no_count_of_429s(
    rf: RequestFactory, took: list[float], counted: Callable[[], dict[str, int]]
) -> None:
    took[0] = 2.0
    for status in (500, 429):
        answer = HttpResponse(status=status)
        _middleware(lambda _, answer=answer: answer)(  # type: ignore[misc]
            rf.post("/_allauth/app/v1/auth/login")
        )

    assert counted() == {
        "result:sign_in:5xx": 1,
        "result:sign_in:4xx": 1,
        "time:sign_in:to_3000ms": 2,
    }


@pytest.mark.usefixtures("now", "took")
@pytest.mark.parametrize("error", [SystemExit(1), KeyboardInterrupt(), ValueError()])
def test_a_request_that_is_cut_off_counts_as_a_server_error(
    rf: RequestFactory,
    counted: Callable[[], dict[str, int]],
    error: BaseException,
) -> None:
    """gunicorn ends a request over its time limit with SystemExit."""

    def fail(request: HttpRequest) -> HttpResponse:
        raise error

    with pytest.raises(type(error)) as raised:
        _middleware(fail)(rf.get("/api/v1/me/player"))

    assert raised.value is error
    assert request_counters._here().going == 0
    found = counted()
    assert found["result:app:5xx"] == found["errors:get_my_player"] == 1


@pytest.mark.usefixtures("took")
def test_a_request_counts_in_the_window_in_which_it_ended(
    rf: RequestFactory, now: list[float], counter_store: CounterStore
) -> None:
    middleware = _middleware(_ok)
    for at in (START - 0.01, START, START + 299.9, START + 300):
        now[0] = at
        middleware(rf.get("/nowhere"))
    request_counters.flush()

    assert {key: fields["result:other:2xx"] for key, fields in _web(counter_store)} == {
        START - 300: "1",
        START: "2",
        START + 300: "1",
    }
    assert set(counter_store.expires.values()) == {counters.KEEP_SECONDS}


def _web(store: CounterStore) -> list[tuple[int, dict[str, str]]]:
    return [
        (int(key.rsplit(":", 1)[1]), fields)
        for key, fields in store.hashes.items()
        if key.startswith("open-counters:web:")
    ]


# The codes of a partner's errors


def _partner(rf: RequestFactory, answer: Any) -> None:
    _middleware(lambda _: answer)(rf.get("/api/v1/partner/organizers"))


@pytest.mark.usefixtures("now", "took")
def test_a_refused_partner_request_counts_its_code_and_field_codes_once(
    rf: RequestFactory, counted: Callable[[], dict[str, int]]
) -> None:
    errors = [
        {"field": f"body.{SECRET}", "code": code, "message": SECRET}
        for code in ("tie", "tie", "unknown_player", "a_new_code", SECRET)
    ]
    body = {"code": "validation_error", "message": SECRET, "errors": errors}
    _partner(rf, HttpResponse(json.dumps(body), status=422))

    found = {n: c for n, c in counted().items() if n.startswith("partner")}

    assert found == {
        "partner:validation_error": 1,
        "partner_field:tie": 1,
        "partner_field:unknown_player": 1,
        "partner_field:other": 1,
    }


@pytest.mark.usefixtures("now", "took")
@pytest.mark.parametrize(
    "answer",
    [
        HttpResponse(json.dumps({"code": SECRET}), status=400),
        HttpResponse(json.dumps({"code": ["tie"]}), status=400),
        HttpResponse(json.dumps({"code": None, "errors": SECRET}), status=400),
        HttpResponse(json.dumps({"error": [SECRET]}), status=400),
        HttpResponse(json.dumps([SECRET]), status=400),
        HttpResponse(b"\xff\xfe not json", status=400),
        HttpResponse("[" * 60_000, status=400),
        HttpResponse(b"", status=405),
        HttpResponse(
            json.dumps({"code": "conflict", "message": "x" * 65_536}), status=409
        ),
        StreamingHttpResponse([b'{"code": "conflict"}'], status=409),
    ],
)
def test_an_answer_without_a_known_code_counts_as_other(
    rf: RequestFactory,
    counted: Callable[[], dict[str, int]],
    caplog: pytest.LogCaptureFixture,
    answer: Any,
) -> None:
    _partner(rf, answer)

    found = {n: c for n, c in counted().items() if n.startswith("partner")}

    assert found == {"partner:other": 1}
    assert not [r for r in caplog.records if r.name == LOGGER]


@pytest.mark.usefixtures("now", "took")
@pytest.mark.parametrize("path", ["/oauth/token/", "/oauth/revoke_token/"])
@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (HttpResponse(json.dumps({"error": "made_up"}), status=400), None),
        (HttpResponse(json.dumps({"error": "x" * 65_536}), status=400), None),
        (HttpResponse(b"\xff\xfe not json", status=400), None),
        (HttpResponse(b"", status=405), None),
        (StreamingHttpResponse([b'{"code": "conflict"}'], status=409), None),
        (HttpResponse(json.dumps({"code": "too_large"}), status=413), "too_large"),
        (HttpResponse(json.dumps({"code": SECRET}), status=400), "other"),
    ],
)
def test_od26_an_oauth_answer_counts_only_a_code_of_its_own(
    rf: RequestFactory,
    counted: Callable[[], dict[str, int]],
    path: str,
    answer: Any,
    expected: str | None,
) -> None:
    _middleware(lambda _: answer)(rf.post(path))

    found = {n: c for n, c in counted().items() if n.startswith("partner")}

    assert found == ({f"partner:{expected}": 1} if expected else {})


@pytest.mark.usefixtures("now", "took")
def test_codes_are_read_only_from_refused_partner_requests(
    rf: RequestFactory, counted: Callable[[], dict[str, int]]
) -> None:
    body = json.dumps({"code": "not_found"})
    _partner(rf, HttpResponse(body, status=200))
    _partner(rf, HttpResponse(body, status=500))
    _middleware(lambda _: HttpResponse(body, status=404))(rf.get("/api/v1/me/player"))

    assert not [name for name in counted() if name.startswith("partner")]


# Looking at the process


def _look(at: float) -> None:
    request_counters._look(request_counters._here(), at)


def test_a_quiet_process_is_looked_at_and_not_busy(
    counted: Callable[[], dict[str, int]],
) -> None:
    for second in range(300):
        _look(START + second)

    assert counted() == {"looks": 300, **{f"up:{n}": 1 for n in range(0, 300, 30)}}


def test_a_second_is_looked_at_only_once(
    counted: Callable[[], dict[str, int]],
) -> None:
    for at in (START + 1.0, START + 1.9, START + 2.0):
        _look(at)

    assert counted() == {"looks": 2}


def test_a_request_that_goes_on_is_busy(
    rf: RequestFactory, counted: Callable[[], dict[str, int]]
) -> None:
    def slow(request: HttpRequest) -> HttpResponse:
        _look(START + 1)
        _look(START + 2)
        return HttpResponse()

    # A probe holds the process too, though it is not counted.
    _middleware(slow)(rf.get("/api/v1/health/ready"))
    _look(START + 3)

    assert counted() == {"looks": 3, "busy": 2, "on:1": 1, "on:2": 1}


def test_requests_of_several_threads_are_all_at_once(
    rf: RequestFactory, counted: Callable[[], dict[str, int]]
) -> None:
    """``runserver`` handles each request on a thread of its own."""
    inside = threading.Barrier(4)
    leave = threading.Event()

    def wait(request: HttpRequest) -> HttpResponse:
        inside.wait(5)
        leave.wait(5)
        return HttpResponse()

    threads = [
        threading.Thread(target=_middleware(wait), args=[rf.get("/api/v1/health/live")])
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    inside.wait(5)
    _look(START + 1)
    leave.set()
    for thread in threads:
        thread.join(5)
    _look(START + 2)

    assert counted() == {"looks": 2, "busy": 1, "on:1": 3}


@pytest.mark.usefixtures("now")
def test_restarts_and_timeouts_are_counted(
    counted: Callable[[], dict[str, int]],
) -> None:
    request_counters.note("restarts")
    request_counters.note("timeouts")
    request_counters.note("timeouts")

    assert counted() == {"restarts": 1, "timeouts": 2}


# Nothing breaks or holds up a request (OD18)


@pytest.mark.usefixtures("now", "took")
@pytest.mark.parametrize("name", ["start", "_names", "_place"])
def test_od18_a_mistake_in_counting_changes_no_answer(
    rf: RequestFactory,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    name: str,
) -> None:
    def fail(*args: Any) -> None:
        raise ValueError(SECRET)

    monkeypatch.setattr(request_counters, name, fail)
    answer = HttpResponse()
    middleware = _middleware(lambda _: answer)

    for _ in range(3):
        path = f"/api/v1/status/ratings?q={SECRET}"
        assert middleware(rf.get(path)) is answer

    # One line, not one for each request.
    [message] = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert "ValueError" in message
    assert SECRET not in message
    assert request_counters._here().going == 0


@pytest.fixture
def real_valkey(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(counters, "_connect", REAL_CONNECT)
    monkeypatch.setattr(counters, "WAIT_SECONDS", WAIT)


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The thread runs, and writes at each look."""
    monkeypatch.setattr(request_counters, "start", REAL_START)
    monkeypatch.setattr(request_counters, "FLUSH_SECONDS", 0)
    yield
    request_counters.stop()


@pytest.mark.usefixtures("real_valkey", "running")
@pytest.mark.parametrize("hangs", [True, False])
def test_od18_no_request_waits_for_valkey(
    rf: RequestFactory,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    hangs: bool,
) -> None:
    writers: list[str] = []
    real_write = counters.write

    def write(commands: Any) -> None:
        writers.append(threading.current_thread().name)
        real_write(commands)

    monkeypatch.setattr(counters, "write", write)
    server = socket.create_server(("127.0.0.1", 0))
    port = server.getsockname()[1]
    if not hangs:
        server.close()
    settings.REDIS_URL = f"redis://:{SECRET}@127.0.0.1:{port}/0"
    middleware = _middleware(_ok)
    waits = []
    until = time.monotonic() + 2.5
    while time.monotonic() < until:
        began = time.monotonic()
        middleware(rf.get("/nowhere"))
        waits.append(time.monotonic() - began)
        time.sleep(0.001)
    server.close()

    # The write did fail meanwhile.
    assert [r for r in caplog.records if r.name == "config.counters"]
    assert SECRET not in caplog.text
    # Never the thread of a request, whatever else this computer does.
    assert set(writers) == {request_counters.WATCHER}
    assert median(waits) < 0.01


def _wait_until(holds: Callable[[], bool]) -> None:
    until = time.monotonic() + 10
    while not holds():
        assert time.monotonic() < until, "It did not happen in time."
        time.sleep(0.02)


@pytest.mark.usefixtures("running")
def test_the_thread_lives_through_an_error_and_writes_again(
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fails = [True]
    real = request_counters._look

    def look(*args: Any) -> None:
        if fails[0]:
            raise ValueError(SECRET)
        real(*args)

    monkeypatch.setattr(request_counters, "_look", look)
    request_counters.start()
    _wait_until(lambda: any(r.name == LOGGER for r in caplog.records))
    fails[0] = False

    _wait_until(lambda: any("looks" in fields for _, fields in _web(counter_store)))
    assert SECRET not in caplog.text


@pytest.mark.usefixtures("running")
def test_a_process_has_one_thread_and_stop_ends_it(
    rf: RequestFactory, counter_store: CounterStore, now: list[float]
) -> None:
    middleware = _middleware(_ok)
    for _ in range(5):
        request_counters.start()
        middleware(rf.get("/nowhere"))
    threads = [t for t in threading.enumerate() if t.name == request_counters.WATCHER]
    assert len(threads) == 1

    request_counters.stop()

    assert not threads[0].is_alive()
    # What was left is written.
    assert sum(int(f["result:other:2xx"]) for _, f in _web(counter_store)) == 5
    # A late request starts none again.
    request_counters.start()
    assert not [t for t in threading.enumerate() if t.name == request_counters.WATCHER]


def test_what_a_failed_write_held_is_dropped(
    rf: RequestFactory,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    counted: Callable[[], dict[str, int]],
) -> None:
    at = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: at[0])
    middleware = _middleware(_ok)
    counter_store.error = ConnectionError(SECRET)
    middleware(rf.get("/nowhere"))
    request_counters.flush()
    counter_store.error = None
    assert request_counters._here().windows == {}
    # The helper thread of the failed write ends long before the pause does.
    assert counters._writer is not None
    assert counters._writer.thread is not None
    counters._writer.thread.join(5)
    at[0] += 31
    middleware(rf.get("/nowhere"))

    assert counted()["result:other:2xx"] == 1


@pytest.mark.usefixtures("took")
def test_counts_that_nothing_writes_do_not_pile_up(
    rf: RequestFactory, now: list[float]
) -> None:
    """Without this, a process without its thread would keep every window."""
    middleware = _middleware(_ok)
    for window in range(20):
        now[0] = START + window * 300
        middleware(rf.get("/nowhere"))

    kept = sorted(request_counters._here().windows)
    assert len(kept) <= 4
    assert kept[-1] == START + 19 * 300


def test_a_flush_of_nothing_writes_nothing(counter_store: CounterStore) -> None:
    request_counters.flush()

    assert counter_store.calls == 0


def test_the_abort_handler_may_count_in_the_middle_of_a_count() -> None:
    """It runs on the thread that may hold the lock."""
    process = request_counters._here()
    done = threading.Event()

    def nested() -> None:
        with process.lock:
            request_counters.note("timeouts")
        done.set()

    threading.Thread(target=nested, daemon=True).start()
    assert done.wait(5)


def test_the_middleware_is_right_after_the_request_id() -> None:
    assert django_settings.MIDDLEWARE[1] == (
        "config.request_counters.RequestCountersMiddleware"
    )


@pytest.mark.django_db
def test_od3_nothing_that_a_request_sends_is_counted_sampled_or_logged(
    client: Client,
    now: list[float],
    took: list[float],
    counter_store: CounterStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Through the whole of OPEN, with made-up data in each part of a request."""
    caplog.set_level(logging.DEBUG)
    took[0] = 1.5
    code = str(PlayerFactory.create().public_code)
    email, token = f"{SECRET}@example.com", "zq0token0zq"
    sent: dict[str, Any] = {
        "query_params": {"email": email, "token": token, "code": code},
        "headers": {"Authorization": f"Bearer {token}", "X-Session-Token": token},
    }
    body = {"email": email, "password": token, "code": code}
    for path in (
        f"/api/v1/players/{code}",
        f"/api/v1/players/{email}",
        f"/nowhere/{code}/{email}/{token}",
        "/api/v1/status/ratings",
    ):
        client.get(path, **sent)
    for path in (
        "/_allauth/app/v1/auth/login",
        "/api/v1/partner/matches",
        "/oauth/token/",
        f"/api/v1/matches/{code}",
    ):
        client.post(path, body, content_type="application/json", **sent)
    client.delete("/api/v1/partner/matches", **sent)
    _look(START)
    request_counters.flush()
    take_samples(datetime.fromtimestamp(START + 3600, UTC))

    samples = Sample.objects.values_list("metric", "label", "at", "value")
    assert {"operation_slow", "partner_errors"} <= {row[0] for row in samples}
    # The line that OPEN writes for each 4xx names its path, as before (ADR
    # 0076). It comes from Django's own logger.
    logged = [r for r in caplog.records if r.name != "django.request"]
    for text in (
        "\n".join(counter_store.written),
        str(list(samples)),
        "\n".join(f"{r.getMessage()} {r.__dict__}" for r in logged),
    ):
        for secret in (SECRET, code, code[2:], token):
            assert secret not in text
    lines = "\n".join(JsonFormatter().format(r) for r in caplog.records)
    assert SECRET not in lines


def test_a_read_returns_numbers(counter_store: CounterStore) -> None:
    counter_store.hashes[f"open-counters:web:{START}"] = {"looks": "4"}

    assert request_counters.read_counts([START, START + 300]) == [{"looks": 4}, {}]
