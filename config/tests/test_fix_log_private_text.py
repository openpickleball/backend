"""Private text in log lines, found in review (#956). Made-up data only.

gunicorn and Django put text a client sent into their own messages, and a
Sentry log was scrubbed twice, so its text was not the runtime line's.
"""

import json
import logging
import socket
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.test import Client
from gunicorn.config import Config  # type: ignore[import-untyped]
from gunicorn.workers.sync import SyncWorker  # type: ignore[import-untyped]

from config.gunicorn_logging import JsonErrorLogger
from config.logging import JsonFormatter
from config.tests.test_sentry_logs import sent_logs

NAME = "Quillon"
IP = "203.0.113.9"


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


# gunicorn's line about a request it cannot parse


@pytest.fixture
def send_raw() -> Iterator[Callable[[bytes], bytes]]:
    """Hands raw bytes to a real gunicorn worker, which answers them."""

    def send(raw: bytes) -> bytes:
        cfg = Config()
        worker = SyncWorker(1, 1, [], None, 30, cfg, JsonErrorLogger(cfg))
        ours, theirs = socket.socketpair()
        listener = socket.socket()
        with ours, theirs, listener:
            ours.sendall(raw)
            ours.shutdown(socket.SHUT_WR)
            worker.handle(listener, theirs, (IP, 50000))
            return ours.recv(4096)

    yield send
    error_log = logging.getLogger("gunicorn.error")
    for handler in error_log.handlers[:]:
        if getattr(handler, "_gunicorn", False):
            error_log.removeHandler(handler)


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        (
            f"GET / HTTP/1.1\r\nBad Header {NAME} made-up: x\r\n\r\n",
            "InvalidHeaderName",
        ),
        (f"GET / {NAME} HTTP/1.1\r\n\r\n", "InvalidHTTPVersion"),
    ],
)
def test_an_invalid_request_names_the_exception_class_only(
    sentry_on: None,
    send_raw: Callable[[bytes], bytes],
    capsys: pytest.CaptureFixture[str],
    raw: str,
    name: str,
) -> None:
    capsys.readouterr()

    assert send_raw(raw.encode()).startswith(b"HTTP/1.1 400")

    line = f"Invalid request: {name}"
    assert [entry["message"] for entry in _lines(capsys)] == [line]
    assert [log["body"] for log in sent_logs()] == [line]


def test_an_invalid_request_line_without_an_exception_names_none(
    send_raw: Callable[[bytes], bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    logger = JsonErrorLogger(Config())
    capsys.readouterr()

    logger.warning(f"Invalid request from ip={IP}: {NAME}")

    assert [entry["message"] for entry in _lines(capsys)] == ["Invalid request"]


# Django's line about a Referer it does not trust


@pytest.mark.django_db
def test_a_refused_referer_loses_its_query_string(
    sentry_on: None, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    response = Client(enforce_csrf_checks=True).post(
        "/_allauth/browser/v1/auth/login",
        secure=True,
        headers={"Referer": f"https://elsewhere.example.org/page?name={NAME}"},
    )

    assert response.status_code == 403
    lines = [e for e in _lines(capsys) if e["logger"] == "django.security.csrf"]
    logs = [e for e in sent_logs() if e["logger.name"] == "django.security.csrf"]
    assert len(lines) == len(logs) == 1
    assert "Referer checking failed" in lines[0]["message"]
    assert NAME not in json.dumps(lines)
    assert NAME not in json.dumps(logs)


# The text of a Sentry log is scrubbed once, as the runtime line is


@pytest.mark.parametrize(
    "text",
    ['{"token": "abc", "count": 3}', "a@b.co " * 3000],
    ids=["token before another value", "long text full of emails"],
)
def test_a_sentry_log_is_scrubbed_once(sentry_on: None, text: str) -> None:
    record = logging.LogRecord(
        "config.tests.made_up", logging.WARNING, "", 1, text, (), None
    )

    logging.getLogger("config.tests.made_up").handle(record)

    (log,) = sent_logs()
    assert log["body"] == json.loads(JsonFormatter().format(record))["message"]


def test_a_record_without_every_attribute_never_raises(sentry_on: None) -> None:
    record = logging.LogRecord(
        "config.tests.made_up", logging.WARNING, "", 1, "hello", (), None
    )
    del record.threadName

    logging.getLogger("config.tests.made_up").handle(record)

    (log,) = sent_logs()
    assert log["body"] == "hello"
