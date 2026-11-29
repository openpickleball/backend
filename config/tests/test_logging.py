"""Structured logs on stdout (#66, ADR 0076). Made-up data only.

Every log record is one JSON object per line with an allowlist of fields.
The message goes through ``config.sentry.scrub_text``, an exception keeps
only its class name and its frames, and ``django.server`` request lines
lose their query string. Each request gets a fresh request ID, on every
record logged while it is handled and in the ``X-Request-ID`` header.
"""

import io
import json
import logging
import re
import sys
from typing import Any

import pytest
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path

from config import logging as open_logging

EMAIL = "ann.example@example.com"
TOKEN = "made-up-bearer-token-0123456789abcdef"
PASSWORD = "made-up-password-Zq81"
NAME = "Quillon Marbury"
QUERY_VALUE = "made-up-query-value-77"
EXCEPTION_TEXT = "made-up exception text naming ann.example@example.com"
FRAME = re.compile(r"^.+:\d+ in \S+$")
FIELDS = {
    "time",
    "level",
    "logger",
    "message",
    "request_id",
    "task_name",
    "task_id",
    "queue",
    "status_code",
    "exc_type",
    "stack",
}


def _record(
    msg: str = "hello",
    args: tuple[object, ...] = (),
    *,
    name: str = "made.up",
    level: int = logging.INFO,
    exc_info: Any = None,
    **extra: object,
) -> logging.LogRecord:
    record = logging.LogRecord(name, level, __file__, 1, msg, args, exc_info)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def _format(record: logging.LogRecord) -> dict[str, Any]:
    line = open_logging.JsonFormatter().format(record)
    assert "\n" not in line
    entry: dict[str, Any] = json.loads(line)
    return entry


def _raise() -> None:
    raise ValueError(EXCEPTION_TEXT)


def _exc_info() -> Any:
    try:
        _raise()
    except ValueError:
        return sys.exc_info()
    raise AssertionError("unreachable")


# The formatter


def test_a_record_has_time_level_logger_and_message() -> None:
    entry = _format(_record("count %s", (3,)))

    assert entry["level"] == "INFO"
    assert entry["logger"] == "made.up"
    assert entry["message"] == "count 3"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00", entry["time"])
    assert set(entry) == {"time", "level", "logger", "message"}


def test_the_message_is_scrubbed() -> None:
    entry = _format(_record("Not Found: /api/v1/nope/%s", (EMAIL,)))

    assert EMAIL not in entry["message"]
    # scrub_text's email pattern takes the path with it; over-filtering
    # is acceptable.
    assert entry["message"].startswith("Not Found: ")
    assert entry["message"].endswith("[Filtered]")


def test_a_bearer_token_in_the_message_is_scrubbed() -> None:
    entry = _format(_record(f"header Bearer {TOKEN}"))

    assert TOKEN not in json.dumps(entry)


def test_extra_attributes_are_never_written() -> None:
    entry = _format(
        _record("hi", request=object(), email=EMAIL, body=PASSWORD, name_=NAME)
    )

    assert set(entry) == {"time", "level", "logger", "message"}


def test_an_integer_status_code_is_kept() -> None:
    assert _format(_record("x", status_code=404))["status_code"] == 404


@pytest.mark.parametrize("value", ["404", True, None, 4.5])
def test_a_status_code_that_is_not_an_integer_is_dropped(value: object) -> None:
    assert "status_code" not in _format(_record("x", status_code=value))


def test_an_exception_keeps_its_class_and_frames_only() -> None:
    entry = _format(_record("failed", exc_info=_exc_info(), level=logging.ERROR))

    assert entry["exc_type"] == "ValueError"
    assert entry["stack"]
    assert all(FRAME.match(frame) for frame in entry["stack"])
    assert any(frame.endswith(" in _raise") for frame in entry["stack"])
    text = json.dumps(entry)
    assert "made-up exception text" not in text
    assert EMAIL not in text
    # No source text from the frame.
    assert "raise ValueError" not in text


def test_stack_info_is_not_written() -> None:
    record = _record("x")
    record.stack_info = f"Stack (most recent call last):\n  {EMAIL}"

    assert EMAIL not in json.dumps(_format(record))


def test_a_message_that_cannot_be_formatted_keeps_its_template_only() -> None:
    entry = _format(_record("value %s and %s", (EMAIL,)))

    assert EMAIL not in json.dumps(entry)
    assert "value %s and %s" in entry["message"]


def test_the_request_id_is_written_while_set() -> None:
    token = open_logging.request_id.set("ab" * 16)
    try:
        assert _format(_record())["request_id"] == "ab" * 16
    finally:
        open_logging.request_id.reset(token)
    assert "request_id" not in _format(_record())


def test_the_task_context_is_written_while_set() -> None:
    context = open_logging.TaskContext(
        task_name="config.ping", task_id="made-up-id", queue="default"
    )
    token = open_logging.task_context.set(context)
    try:
        entry = _format(_record())
    finally:
        open_logging.task_context.reset(token)

    assert entry["task_name"] == "config.ping"
    assert entry["task_id"] == "made-up-id"
    assert entry["queue"] == "default"


def test_a_task_without_a_queue_writes_no_queue() -> None:
    context = open_logging.TaskContext(
        task_name="config.ping", task_id="made-up-id", queue=None
    )
    token = open_logging.task_context.set(context)
    try:
        entry = _format(_record())
    finally:
        open_logging.task_context.reset(token)

    assert "queue" not in entry


# The handler


def test_the_handler_writes_to_the_current_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = open_logging.StdoutHandler()
    handler.setFormatter(open_logging.JsonFormatter())
    first, second = io.StringIO(), io.StringIO()

    monkeypatch.setattr(sys, "stdout", first)
    handler.emit(_record("one"))
    monkeypatch.setattr(sys, "stdout", second)
    handler.emit(_record("two"))

    assert json.loads(first.getvalue())["message"] == "one"
    assert json.loads(second.getvalue())["message"] == "two"


# django.server request lines


def test_the_query_string_filter_strips_query_strings() -> None:
    record = _record(
        '"%s" %s %s',
        (f"GET /api/v1/nope/?email={EMAIL}&q={QUERY_VALUE} HTTP/1.1", "404", "10"),
        name="django.server",
    )

    assert open_logging.QueryStringFilter().filter(record) is True
    message = record.getMessage()
    assert message == '"GET /api/v1/nope/ HTTP/1.1" 404 10'


def test_the_query_string_filter_is_on_the_django_server_logger() -> None:
    server = settings.LOGGING["loggers"]["django.server"]
    assert "query_strings" in server["filters"]
    assert settings.LOGGING["filters"]["query_strings"]["()"] == (
        "config.logging.QueryStringFilter"
    )


# The LOGGING setting


def test_the_root_logger_writes_json_to_stdout() -> None:
    root = logging.getLogger()
    handlers = [h for h in root.handlers if isinstance(h, open_logging.StdoutHandler)]

    assert len(handlers) == 1
    assert isinstance(handlers[0].formatter, open_logging.JsonFormatter)
    assert root.level == logging.WARNING


@pytest.mark.parametrize("name", ["django", "django.server", "django.request"])
def test_django_loggers_have_no_handler_of_their_own(name: str) -> None:
    logger = logging.getLogger(name)

    assert logger.handlers == []
    assert logger.propagate is True


def test_oauthlib_stays_at_info() -> None:
    assert logging.getLogger("oauthlib").level == logging.INFO


def test_the_outbound_client_filter_survives_the_logging_config() -> None:
    # LOGGING leaves urllib3 alone, so applying it again (as the Celery
    # receiver does) keeps the filter apps.outbound_http installs.
    from django.utils.log import configure_logging

    from apps.outbound_http.client import _LOG_FILTER, URLLIB3_LOGGERS

    configure_logging(settings.LOGGING_CONFIG, settings.LOGGING)

    for name in URLLIB3_LOGGERS:
        assert _LOG_FILTER in logging.getLogger(name).filters


# Requests


def _boom(request: HttpRequest, value: str) -> HttpResponse:
    raise RuntimeError(EXCEPTION_TEXT)


def _logs(request: HttpRequest) -> HttpResponse:
    logging.getLogger("config.tests.made_up_view").info("inside the view")
    return HttpResponse("ok")


def _not_found(request: HttpRequest, value: str) -> HttpResponse:
    return HttpResponse("gone", status=404)


urlpatterns = [
    path("boom/<str:value>", _boom),
    path("logs/", _logs),
    path("returns-404/<str:value>", _not_found),
]


@pytest.fixture
def lines(capsys: pytest.CaptureFixture[str]) -> Any:
    def read() -> list[dict[str, Any]]:
        out = capsys.readouterr().out
        entries = []
        for line in out.splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            assert set(entry) <= FIELDS
            entries.append(entry)
        return entries

    capsys.readouterr()
    return read


def _send(client: Client, url: str) -> Any:
    return client.post(
        f"{url}?email={EMAIL}&q={QUERY_VALUE}",
        data=json.dumps({"password": PASSWORD, "name": NAME, "email": EMAIL}),
        content_type="application/json",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


def _assert_clean(entries: list[dict[str, Any]]) -> None:
    text = json.dumps(entries)
    for secret in (EMAIL, TOKEN, PASSWORD, NAME, QUERY_VALUE, "made-up exception"):
        assert secret not in text


@pytest.mark.django_db
def test_a_404_logs_json_without_personal_data(lines: Any) -> None:
    response = _send(Client(), f"/api/v1/nope/{EMAIL}")

    assert response.status_code == 404
    entries = lines()
    assert entries
    _assert_clean(entries)
    logged = [e for e in entries if e.get("status_code") == 404]
    assert logged
    assert all(e["request_id"] == response["X-Request-ID"] for e in logged)


@pytest.mark.django_db
@override_settings(ROOT_URLCONF=__name__)
def test_a_404_a_view_returns_logs_with_the_request_id(lines: Any) -> None:
    response = _send(Client(), f"/returns-404/{EMAIL}")

    assert response.status_code == 404
    entries = lines()
    _assert_clean(entries)
    logged = [e for e in entries if e.get("status_code") == 404]
    assert len(logged) == 1
    assert logged[0]["request_id"] == response["X-Request-ID"]


@pytest.mark.django_db
@override_settings(ROOT_URLCONF=__name__)
def test_a_500_logs_the_exception_class_and_frames_only(lines: Any) -> None:
    response = _send(Client(raise_request_exception=False), f"/boom/{EMAIL}")

    assert response.status_code == 500
    entries = lines()
    _assert_clean(entries)
    errors = [e for e in entries if e.get("exc_type")]
    assert len(errors) == 1
    error = errors[0]
    assert error["exc_type"] == "RuntimeError"
    assert error["status_code"] == 500
    assert error["request_id"] == response["X-Request-ID"]
    assert all(FRAME.match(frame) for frame in error["stack"])
    assert any(frame.endswith(" in _boom") for frame in error["stack"])


# Request IDs


@override_settings(ROOT_URLCONF=__name__)
def test_every_response_carries_a_new_request_id() -> None:
    client = Client()
    first = client.get("/logs/")["X-Request-ID"]
    second = client.get("/logs/")["X-Request-ID"]

    assert re.fullmatch(r"[0-9a-f]{32}", first)
    assert re.fullmatch(r"[0-9a-f]{32}", second)
    assert first != second


@override_settings(ROOT_URLCONF=__name__)
def test_a_record_logged_in_the_view_carries_the_request_id(lines: Any) -> None:
    response = Client().get("/logs/")

    entries = [e for e in lines() if e["logger"] == "config.tests.made_up_view"]
    assert len(entries) == 1
    assert entries[0]["request_id"] == response["X-Request-ID"]


@override_settings(ROOT_URLCONF=__name__)
def test_the_client_cannot_choose_the_request_id() -> None:
    response = Client().get("/logs/", headers={"X-Request-ID": "chosen-by-client"})

    assert response["X-Request-ID"] != "chosen-by-client"


@override_settings(ROOT_URLCONF=__name__)
def test_the_request_id_is_reset_after_the_response() -> None:
    Client().get("/logs/")

    assert open_logging.request_id.get() is None


def test_the_request_id_middleware_comes_first() -> None:
    assert settings.MIDDLEWARE[0] == "config.request_id.RequestIdMiddleware"


def test_a_health_probe_answer_carries_a_request_id() -> None:
    response = Client().get("/api/v1/health/live")

    assert response.status_code == 200
    assert re.fullmatch(r"[0-9a-f]{32}", response["X-Request-ID"])
