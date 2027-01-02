"""Sentry logs change nothing else (#956, ADR 0183). Made-up data only.

The runtime line, the error event, and the breadcrumbs of a record are the
same with ``SENTRY_ENABLE_LOGS`` on and off, and the code that logged never
notices. What a log itself holds is in ``test_sentry_logs.py``.
"""

import json
import logging
import sys
from typing import Any

import pytest
import sentry_sdk

from config import logging as open_logging
from config.logging import JsonFormatter, SafeRecordFilter, TaskContext
from config.tests.sentry_client import captured_sentry, items

LOGGER = "config.tests.made_up_sentry_logs"


def _emit() -> None:
    log = logging.getLogger(LOGGER)
    log.warning("first %s", "made-up value", extra={"made_up": 1})
    try:
        raise ValueError("made-up text")
    except ValueError as exc:
        log.exception("Could not save: %s", exc, extra={"status_code": 500})


def _output(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    enable_logs: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """The runtime lines, the events without the parts that name one run, and
    the number of log items."""
    capsys.readouterr()
    with captured_sentry(monkeypatch, enable_logs=enable_logs):
        with sentry_sdk.isolation_scope():
            _emit()
        sentry_sdk.get_client().flush()
        events = items("event")
        logs = len(items("log"))
    monkeypatch.undo()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    for line in lines:
        line.pop("time")
    for event in events:
        for name in ("event_id", "timestamp"):
            event.pop(name)
        event["contexts"].pop("trace")
        for crumb in event["breadcrumbs"]["values"]:
            crumb.pop("timestamp")
    return lines, events, logs


def test_lines_events_and_breadcrumbs_are_the_same_with_logs_on_and_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lines_off, events_off, logs_off = _output(monkeypatch, capsys, enable_logs=False)
    lines_on, events_on, logs_on = _output(monkeypatch, capsys, enable_logs=True)

    assert (logs_off, logs_on > 0) == (0, True)
    assert [line["message"] for line in lines_on] == [
        "first made-up value",
        "Could not save: ValueError",
    ]
    assert lines_on == lines_off
    assert len(events_on) == 1
    assert events_on[0]["breadcrumbs"]["values"]
    assert events_on == events_off


def test_the_runtime_line_keeps_its_fields_in_order() -> None:
    try:
        raise ValueError("made-up text")
    except ValueError:
        record = logging.LogRecord(
            LOGGER, logging.ERROR, "", 1, "hello", (), sys.exc_info()
        )
    record.status_code = 500
    request = open_logging.request_id.set("made-up-request")
    task = open_logging.task_context.set(
        TaskContext("made.up", "made-up-task-id", "ratings")
    )
    try:
        entry = json.loads(JsonFormatter().format(record))
    finally:
        open_logging.task_context.reset(task)
        open_logging.request_id.reset(request)

    assert list(entry) == [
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
    ]


def test_the_filter_returns_another_record_and_keeps_the_given_one() -> None:
    record = logging.LogRecord(
        LOGGER, logging.WARNING, "/made/up.py", 7, "to %s", ("x",), None, func="save"
    )
    record.player = "made-up"
    before = dict(vars(record))

    safe = SafeRecordFilter().filter(record)

    assert vars(record) == before
    assert safe is not record
    assert safe.getMessage() == "to x"
    assert not safe.args
    assert not hasattr(safe, "player")
    for name in ("name", "levelno", "levelname", "pathname", "lineno", "funcName"):
        assert getattr(safe, name) == getattr(record, name)
    for name in ("created", "msecs", "thread", "threadName", "process", "processName"):
        assert getattr(safe, name) == getattr(record, name)


class _Unreadable(dict[str, str]):
    def items(self) -> Any:
        raise LookupError("Quillon Marbury")


def test_a_record_the_filter_cannot_read_is_sent_without_its_text(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    logger = logging.getLogger(LOGGER)
    # No handler but Sentry's: pytest's own raise on a bad record.
    monkeypatch.setattr(logger, "handlers", [logging.NullHandler()])
    monkeypatch.setattr(logger, "propagate", False)

    logger.warning("hello %(name)s", _Unreadable(name="Quillon Marbury"))

    sentry_sdk.get_client().flush()
    (log,) = [log for payload in items("log") for log in payload["items"]]
    assert log["body"] == "[unreadable log record]"
    assert log["attributes"]["logger.name"]["value"] == LOGGER
    assert "Quillon" not in json.dumps(log)
