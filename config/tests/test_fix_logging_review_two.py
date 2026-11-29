"""Second review fixes for the structured logs (#66, ADR 0076). Made-up data
only."""

import json
import logging
from typing import Any

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path

from config.logging import JsonFormatter


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]


# 1. A short exception text never corrupts the rest of the line.


def _raise_key_error(request: HttpRequest, code: str) -> HttpResponse:
    raise KeyError(1)


def _raise_space(request: HttpRequest) -> HttpResponse:
    raise ValueError(" ")


def _raise_error_word(request: HttpRequest) -> HttpResponse:
    raise ValueError("Error")


urlpatterns = [
    path("api/v1/matches/<str:code>", _raise_key_error),
    path("space/", _raise_space),
    path("error-word/", _raise_error_word),
]


def _error_line(capsys: pytest.CaptureFixture[str], url: str) -> dict[str, Any]:
    capsys.readouterr()
    response = Client(raise_request_exception=False).get(url)
    assert response.status_code == 500
    (entry,) = [e for e in _lines(capsys) if e.get("exc_type")]
    return entry


@override_settings(ROOT_URLCONF=__name__)
def test_a_key_error_keeps_the_path_intact(
    capsys: pytest.CaptureFixture[str],
) -> None:
    entry = _error_line(capsys, "/api/v1/matches/OPM-1A2B")

    assert entry["message"] == "Internal Server Error: /api/v1/matches/OPM-1A2B"
    assert entry["exc_type"] == "KeyError"


@pytest.mark.parametrize("url", ["/space/", "/error-word/"])
@override_settings(ROOT_URLCONF=__name__)
def test_a_short_exception_text_leaves_the_message_intact(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    entry = _error_line(capsys, url)

    assert entry["message"] == f"Internal Server Error: {url}"
    assert entry["exc_type"] == "ValueError"


def test_a_task_failing_with_a_key_error_keeps_its_id_intact(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from config.celery import ping

    def run() -> str:
        raise KeyError(1)

    monkeypatch.setattr(ping, "run", run)
    capsys.readouterr()

    ping.apply(task_id="made-up-1-task-1", throw=False)

    (entry,) = [e for e in _lines(capsys) if e["logger"] == "celery.app.trace"]
    assert entry["message"] == (
        "Task config.ping[made-up-1-task-1] raised unexpected: KeyError"
    )


def _format(record: logging.LogRecord) -> str:
    message: str = json.loads(JsonFormatter().format(record))["message"]
    return message


def _with_exception(
    msg: object, args: tuple[object, ...], exc: BaseException
) -> logging.LogRecord:
    return logging.LogRecord(
        "config.made_up", logging.ERROR, "", 1, msg, args, (type(exc), exc, None)
    )


def test_a_message_that_is_the_exception_gives_its_class() -> None:
    exc = ValueError("player Ann Placeholder")

    assert _format(_with_exception(exc, (), exc)) == "ValueError"


def test_a_message_that_is_the_exception_text_gives_its_class() -> None:
    exc = ValueError("player Ann Placeholder")

    assert _format(_with_exception(str(exc), (), exc)) == "ValueError"


def test_any_exception_argument_gives_its_class() -> None:
    exc = ValueError("player Ann Placeholder")
    other = KeyError("Ann Other")
    record = _with_exception("failed %s after %r", (exc, other), exc)

    assert _format(record) == "failed ValueError after KeyError"


# 2. The admin path is matched in any letter case.


def test_the_admin_path_in_another_case_is_replaced() -> None:
    record = logging.LogRecord(
        "django.request",
        logging.WARNING,
        "",
        1,
        "Not Found: %s",
        ("/TEAM/STAFF-X7K2/made-up/",),
        None,
    )
    with override_settings(ADMIN_URL="team/staff-x7k2/"):
        message = _format(record)

    assert "staff-x7k2" not in message.lower()
    assert message == "Not Found: /[admin]/made-up/"
