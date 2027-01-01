"""What a Sentry log holds (#956, ADR 0183). Made-up data only.

With ``SENTRY_ENABLE_LOGS`` on, each runtime log line also goes to Sentry,
with the same text, and the request or task it was logged in. These tests
read the logs a real client sends, through a transport in memory
(``config/tests/sentry_client.py``).
"""

import json
import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import sentry_sdk
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path
from sentry_sdk.integrations.logging import LoggingIntegration

from config import sentry as open_sentry
from config.celery import ping
from config.logging import JsonFormatter
from config.tests.sentry_client import items

EMAIL = "ann.example@example.com"
TOKEN = "made-up-bearer-token-0123456789abcdef"
IP = "203.0.113.77"
NAME = "Quillon Marbury"
EXC_TEXT = f"made-up exception text about {NAME}"
ADMIN = "staff-x7k2"
LOGGER = "config.tests.made_up_sentry_logs"


def sent_logs() -> list[dict[str, Any]]:
    """Every log sent, as its body and plain attribute values."""
    sentry_sdk.get_client().flush()
    return [
        {
            "body": log["body"],
            **{name: value["value"] for name, value in log["attributes"].items()},
        }
        for payload in items("log")
        for log in payload["items"]
    ]


def assert_clean(logs: list[dict[str, Any]]) -> None:
    text = json.dumps(logs).lower()
    for secret in (EMAIL, TOKEN, IP, NAME, "made-up exception", ADMIN):
        assert secret.lower() not in text


# Requests


def _boom(request: HttpRequest) -> HttpResponse:
    raise RuntimeError(EXC_TEXT)


def _logs(request: HttpRequest) -> HttpResponse:
    log = logging.getLogger(LOGGER)
    log.warning(
        "Could not save for %s from %s with token=%s failed: %s",
        EMAIL,
        IP,
        TOKEN,
        ValueError(EXC_TEXT),
        extra={"player": NAME, "server.player": NAME, "status_code": NAME},
    )
    return HttpResponse("ok")


urlpatterns = [path("boom/", _boom), path("logs/", _logs)]


def _get(url: str) -> Any:
    return Client(raise_request_exception=False).get(
        f"{url}?q={NAME}",
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Do-Connecting-Ip": IP,
            "User-Agent": NAME,
        },
    )


@pytest.mark.django_db
def test_a_404_has_the_request_id_of_the_response(sentry_on: None) -> None:
    response = _get("/api/v1/no-such-path")

    assert response.status_code == 404
    (log,) = [entry for entry in sent_logs() if entry.get("status_code") == 404]
    assert log["body"] == "Not Found: /api/v1/no-such-path"
    assert log["request_id"] == response["X-Request-ID"]
    assert_clean([log])


@override_settings(ROOT_URLCONF=__name__)
def test_a_record_of_a_view_has_the_request_id_and_nothing_private(
    sentry_on: None,
) -> None:
    response = _get("/logs/")

    (log,) = [entry for entry in sent_logs() if entry["logger.name"] == LOGGER]
    assert log["request_id"] == response["X-Request-ID"]
    assert log["body"].endswith(": ValueError")
    assert "status_code" not in log
    assert_clean([log])
    assert not [name for name in log if name.startswith("sentry.message.")]


@override_settings(ROOT_URLCONF=__name__)
def test_a_500_names_the_exception_class_only(sentry_on: None) -> None:
    response = _get("/boom/")

    assert response.status_code == 500
    (log,) = [entry for entry in sent_logs() if entry.get("status_code") == 500]
    assert log["body"] == "Internal Server Error: /boom/"
    assert log["exc_type"] == "RuntimeError"
    assert log["request_id"] == response["X-Request-ID"]
    assert_clean([log])


@pytest.mark.django_db
@override_settings(ADMIN_URL=f"{ADMIN}/")
@pytest.mark.parametrize("prefix", [ADMIN, ADMIN.upper()])
def test_a_404_under_the_admin_names_no_admin_path(
    sentry_on: None, prefix: str
) -> None:
    response = _get(f"/{prefix}/nope/")

    assert response.status_code == 404
    logs = sent_logs()
    assert "Not Found: /[admin]/nope/" in [log["body"] for log in logs]
    assert_clean(logs)


# Tasks


def test_a_record_in_a_task_has_its_name_id_and_queue(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run() -> str:
        logging.getLogger(LOGGER).info("inside the task")
        return "pong"

    monkeypatch.setattr(ping, "run", run)

    ping.apply(task_id="made-up-task-id", routing_key="ratings")

    (log,) = [entry for entry in sent_logs() if entry["logger.name"] == LOGGER]
    assert log["body"] == "inside the task"
    assert log["task_name"] == "config.ping"
    assert log["task_id"] == "made-up-task-id"
    assert log["queue"] == "ratings"


def test_a_task_without_a_queue_sends_no_queue(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run() -> str:
        logging.getLogger(LOGGER).info("inside the task")
        return "pong"

    monkeypatch.setattr(ping, "run", run)

    ping.apply(task_id="made-up-task-id")

    (log,) = [entry for entry in sent_logs() if entry["logger.name"] == LOGGER]
    assert log["task_name"] == "config.ping"
    assert "queue" not in log


def test_the_line_of_a_failed_task_names_the_exception_class_only(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run() -> str:
        raise ValueError(EXC_TEXT)

    monkeypatch.setattr(ping, "run", run)

    assert ping.apply(task_id="made-up-task-id", throw=False).failed()

    logs = sent_logs()
    (log,) = [entry for entry in logs if entry["logger.name"] == "celery.app.trace"]
    assert log["body"].startswith("Task config.ping[made-up-task-id]")
    assert log["body"].endswith(": ValueError")
    assert log["exc_type"] == "ValueError"
    assert log["task_name"] == "config.ping"
    assert log["task_id"] == "made-up-task-id"
    assert_clean(logs)


# The body is the runtime line's message


class _Unprintable:
    def __str__(self) -> str:
        raise LookupError(NAME)


def _raised() -> Any:
    try:
        raise ValueError(EXC_TEXT)
    except ValueError:
        return sys.exc_info()


def _record(msg: object, *args: object, exc_info: Any = None) -> logging.LogRecord:
    return logging.LogRecord(LOGGER, logging.WARNING, "", 1, msg, args, exc_info)


@contextmanager
def _without_handlers() -> Iterator[logging.Logger]:
    """The test's logger, with no handler but Sentry's. pytest's own handlers
    raise on a record whose arguments do not fit, and pytest adds them when
    the test starts, so this is no fixture."""
    logger = logging.getLogger(LOGGER)
    handler = logging.NullHandler()
    logger.addHandler(handler)
    logger.propagate = False
    try:
        yield logger
    finally:
        logger.propagate = True
        logger.removeHandler(handler)


@pytest.mark.parametrize(
    ("make", "body"),
    [
        (
            lambda: _record("Not Found: %s", f"/{ADMIN.upper()}/x"),
            "Not Found: /[admin]/x",
        ),
        (lambda: _record("failed: %s", ValueError(EXC_TEXT)), "failed: ValueError"),
        (lambda: _record("failed: %r", ValueError(EXC_TEXT)), "failed: ValueError"),
        (lambda: _record(ValueError(EXC_TEXT)), "ValueError"),
        (lambda: _record(EXC_TEXT, exc_info=_raised()), "ValueError"),
        (
            lambda: _record(
                "Task %(name)s raised: %(exc)s",
                {"name": "made.up", "exc": f"ValueError({EXC_TEXT!r})"},
                exc_info=_raised(),
            ),
            "Task made.up raised: ValueError",
        ),
        (
            lambda: _record("one %s", NAME, EMAIL),
            "one %s [unformattable arguments]",
        ),
        (
            lambda: _record("value %s", _Unprintable()),
            "value %s [unformattable arguments]",
        ),
    ],
    ids=[
        "admin path",
        "exception argument",
        "exception argument repr",
        "exception message",
        "exception text message",
        "celery exc mapping",
        "arguments that do not fit",
        "unprintable argument",
    ],
)
@override_settings(ADMIN_URL=f"{ADMIN}/")
def test_the_body_is_the_message_of_the_runtime_line(
    sentry_on: None,
    make: Callable[[], logging.LogRecord],
    body: str,
) -> None:
    record = make()

    with _without_handlers() as logger:
        logger.handle(record)

    (log,) = sent_logs()
    assert log["body"] == body
    assert log["body"] == json.loads(JsonFormatter().format(record))["message"]
    assert_clean([log])


# The handler the scrubbing hangs on


def test_an_sdk_without_the_logs_handler_stops_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Renamed(LoggingIntegration):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            del self._logs_handler

    monkeypatch.setattr(open_sentry, "LoggingIntegration", Renamed)
    monkeypatch.setattr(sentry_sdk, "init", lambda **options: None)

    with pytest.raises(AttributeError, match="_logs_handler"):
        open_sentry.init_sentry(
            dsn="https://publickey7q@sentry.example.invalid/42",
            environment="test",
            release=None,
            traces_sample_rate=0.0,
            enable_logs=True,
        )
