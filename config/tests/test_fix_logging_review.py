"""Review fixes for the structured logs (#66, ADR 0076). Made-up data only."""

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]


# A. Only loggers OPEN trusts log at INFO; every other logger logs
# warnings and above. fido2 logs passkey credential IDs at INFO.


@pytest.mark.parametrize("name", ["fido2.server", "made_up_library.module"])
def test_an_untrusted_logger_writes_no_info_record(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    logging.getLogger(name).info("New credential registered: %s", "ab12cd34ef56")

    assert capsys.readouterr().out == ""


def test_an_untrusted_logger_still_writes_warnings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()

    logging.getLogger("made_up_library.module").warning("made-up warning")

    assert [e["message"] for e in _lines(capsys)] == ["made-up warning"]


@pytest.mark.parametrize(
    "name",
    [
        "apps.made_up",
        "config.made_up",
        "celery.app.trace",
        "celery.worker.strategy",
        "celery.beat",
        "django.request",
    ],
)
def test_a_trusted_logger_writes_info_records(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    logging.getLogger(name).info("made-up info")

    assert [e["logger"] for e in _lines(capsys)] == [name]


def test_the_root_logger_is_at_warning() -> None:
    assert logging.getLogger().level == logging.WARNING
    assert logging.getLogger("oauthlib").level == logging.INFO


# B. A message that quotes the record's own exception gets its class
# name, and Celery's task lines name the exception's class only.

EXC_TEXT = "player Ann Placeholder born 1990-04"


def _assert_no_exception_text(entries: list[dict[str, Any]]) -> None:
    text = json.dumps(entries)
    assert "Ann Placeholder" not in text
    assert "1990-04" not in text


def test_a_task_failure_line_names_the_exception_class_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from config.celery import ping

    def run() -> str:
        raise ValueError(EXC_TEXT)

    monkeypatch.setattr(ping, "run", run)
    capsys.readouterr()

    result = ping.apply(task_id="made-up-task-id", throw=False)

    assert result.failed()
    entries = [e for e in _lines(capsys) if e["logger"] == "celery.app.trace"]
    assert len(entries) == 1
    _assert_no_exception_text(entries)
    assert entries[0]["exc_type"] == "ValueError"
    assert entries[0]["message"].endswith(": ValueError")


def test_a_task_retry_line_names_no_exception_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from celery.exceptions import Retry

    from config.celery import ping

    def run() -> str:
        raise Retry(exc=ValueError(EXC_TEXT), when=5)  # type: ignore[arg-type]

    monkeypatch.setattr(ping, "run", run)
    capsys.readouterr()

    ping.apply(task_id="made-up-task-id", throw=False)

    entries = [e for e in _lines(capsys) if e["logger"] == "celery.app.trace"]
    assert len(entries) == 1
    assert "retry:" in entries[0]["message"]
    _assert_no_exception_text(entries)


def test_logger_exception_quoting_its_exception_names_the_class(
    capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()
    exc = ValueError(EXC_TEXT)
    try:
        raise exc
    except ValueError:
        logging.getLogger("config.made_up").exception("failed: %s", exc)
        logging.getLogger("config.made_up").exception("failed: %r", exc)

    entries = _lines(capsys)
    _assert_no_exception_text(entries)
    assert [e["message"] for e in entries] == [
        "failed: ValueError",
        "failed: ValueError",
    ]


def test_a_mapping_exc_that_is_an_exception_gives_its_class(
    capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()

    logging.getLogger("celery.app.trace").warning(
        "Task %(name)s rejected: %(exc)s",
        {"name": "config.ping", "exc": KeyError(EXC_TEXT)},
    )

    (entry,) = _lines(capsys)
    assert entry["message"] == "Task config.ping rejected: KeyError"


def test_the_record_other_handlers_see_is_unchanged() -> None:
    from config.logging import JsonFormatter

    args = {"name": "config.ping", "exc": "ValueError('x')"}
    record = logging.LogRecord(
        "celery.app.trace", logging.INFO, "", 1, "Task %(name)s: %(exc)s", (args,), None
    )

    JsonFormatter().format(record)

    assert record.args == args
    assert record.getMessage() == "Task config.ping: ValueError('x')"


# C. An argument whose __str__ raises any exception still gives one JSON
# line with the template, and nothing on stderr.


class _Unprintable:
    def __str__(self) -> str:
        raise LookupError("Ann Example")


def test_an_argument_that_cannot_be_printed_gives_the_template(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from config.logging import StdoutHandler

    # OPEN's own handler, as LOGGING configures it on the root logger.
    # (pytest's capture handler raises on such a record by design.)
    (handler,) = [
        h for h in logging.getLogger().handlers if isinstance(h, StdoutHandler)
    ]
    record = logging.LogRecord(
        "config.made_up", logging.WARNING, "", 1, "value %s", (_Unprintable(),), None
    )
    capsys.readouterr()

    handler.handle(record)

    captured = capsys.readouterr()
    (line,) = captured.out.splitlines()
    entry = json.loads(line)
    assert entry["message"] == "value %s [unformattable arguments]"
    assert captured.err == ""
    assert "Ann Example" not in captured.out


def test_the_query_string_filter_survives_an_unprintable_argument() -> None:
    from config.logging import QueryStringFilter

    record = logging.LogRecord(
        "django.server", logging.INFO, "", 1, '"%s" %s', (_Unprintable(), 200), None
    )

    assert QueryStringFilter().filter(record) is True
    assert "Ann Example" not in record.getMessage()


# D. gunicorn's error log drops query strings from request URIs.


@pytest.fixture
def json_error_logger() -> Any:
    """Makes gunicorn's logger; call it in the test, so its handler binds
    the stdout pytest captures for the test itself."""
    from gunicorn.config import Config  # type: ignore[import-untyped]

    from config.gunicorn_logging import JsonErrorLogger

    yield lambda: JsonErrorLogger(Config())
    error_log = logging.getLogger("gunicorn.error")
    for handler in error_log.handlers[:]:
        if getattr(handler, "_gunicorn", False):
            error_log.removeHandler(handler)


def test_gunicorn_request_errors_lose_their_query_string(
    json_error_logger: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    logger = json_error_logger()
    capsys.readouterr()
    try:
        raise RuntimeError("made-up worker failure")
    except RuntimeError:
        logger.exception("Error handling request %s %s", "GET", "/x?q=Ann+Madeup")
    logger.warning(
        "Invalid request from ip=203.0.113.9: Invalid HTTP request line: "
        "'GET /x?q=Ann+Madeup HTTP/1.1'"
    )

    entries = _lines(capsys)
    assert entries[0]["message"] == "Error handling request GET /x"
    assert "Ann" not in json.dumps(entries)


# E. The private admin path (ADR 0045) never reaches the logs.


@pytest.fixture
def admin_at_private_path() -> Iterator[None]:
    """The admin really mounted at ``staff-x7k2/`` for the test.

    ``config/urls.py`` reads ``ADMIN_URL`` when it is imported, so the
    URLconf is reloaded under the override, and again after it, so no
    later test sees the moved admin.
    """
    import importlib

    from django.test import override_settings
    from django.urls import clear_url_caches

    import config.urls

    try:
        with override_settings(ADMIN_URL="staff-x7k2/"):
            importlib.reload(config.urls)
            clear_url_caches()
            yield
    finally:
        importlib.reload(config.urls)
        clear_url_caches()


@pytest.mark.django_db
@pytest.mark.usefixtures("admin_at_private_path")
def test_a_4xx_under_the_admin_path_logs_no_admin_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from django.test import Client

    capsys.readouterr()
    # The admin's login page takes GET only (it signs in through
    # allauth), so a POST is a 405 that RequestIdMiddleware logs.
    response = Client().post("/staff-x7k2/login/")

    assert response.status_code == 405
    entries = _lines(capsys)
    assert entries
    assert "staff-x7k2" not in json.dumps(entries)
    assert any(e["message"].endswith(": /[admin]/login/") for e in entries)


def test_a_formatted_line_under_the_admin_path_names_no_admin_path() -> None:
    from django.test import override_settings

    from config.logging import JsonFormatter

    record = logging.LogRecord(
        "django.security.csrf",
        logging.WARNING,
        "",
        1,
        "Forbidden (%s): %s",
        ("CSRF token missing.", "/staff-x7k2/login/"),
        None,
    )
    with override_settings(ADMIN_URL="staff-x7k2/"):
        entry = json.loads(JsonFormatter().format(record))

    # scrub_text also filters the words after "token"; that is accepted.
    assert entry["message"].endswith("): /[admin]/login/")
    assert "staff-x7k2" not in entry["message"]


def test_the_formatter_works_and_loads_no_settings_before_django_does() -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = (
        "import json, logging\n"
        "from config.logging import JsonFormatter\n"
        "from django.conf import settings\n"
        "r = logging.LogRecord('gunicorn.error', 20, '', 1, 'GET /staff/', (), None)\n"
        "print(json.loads(JsonFormatter().format(r))['message'])\n"
        "print(settings.configured)\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=Path(__file__).resolve().parent.parent.parent,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["GET /staff/", "False"]
