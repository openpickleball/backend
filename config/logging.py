"""Structured logs on stdout for web, worker, and beat (#66, ADR 0076).

Every log record becomes one JSON object on one line of stdout, with an
allowlist of fields: ``time`` (UTC, ISO 8601), ``level``, ``logger``,
``message``, and, when present, ``request_id``, ``task_name``,
``task_id``, ``queue``, ``status_code``, ``exc_type``, and ``stack``.

Logs must never hold personal data or secrets (ADR 0009):

- no ``extra`` attribute is written (Django passes the request as one);
- the message goes through ``config.sentry.scrub_text``, which replaces
  emails, bearer tokens, named secrets, and IP addresses;
- an exception gives only its class name and its frames
  (``file:line in function``), never its message, locals, or source text;
- ``QueryStringFilter`` drops query strings from ``django.server`` lines.

The request ID comes from ``config.request_id.RequestIdMiddleware`` and
the task context from the Celery signal receivers in ``config/celery.py``.
Nothing here reads Django settings: gunicorn's master imports this module
through ``gunicorn.conf.py``.
"""

import json
import logging
import re
import sys
import traceback
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TextIO

from config.sentry import scrub_text


@dataclass(frozen=True)
class TaskContext:
    """The Celery task a record was logged in."""

    task_name: str
    task_id: str
    queue: str | None


# The request being handled, set by RequestIdMiddleware.
request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
# The task being run, set by the task_prerun receiver.
task_context: ContextVar[TaskContext | None] = ContextVar("task_context", default=None)

_QUERY = re.compile(r"\?\S*")


class JsonFormatter(logging.Formatter):
    """One JSON object per record, with the allowlisted fields only."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_text(_message(record)),
        }
        current_request = request_id.get()
        if current_request:
            entry["request_id"] = current_request
        task = task_context.get()
        if task is not None:
            entry["task_name"] = task.task_name
            entry["task_id"] = task.task_id
            if task.queue:
                entry["queue"] = task.queue
        status_code = getattr(record, "status_code", None)
        if isinstance(status_code, int) and not isinstance(status_code, bool):
            entry["status_code"] = status_code
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, _, tb = record.exc_info
            entry["exc_type"] = exc_type.__name__
            entry["stack"] = [
                f"{frame.filename}:{frame.lineno} in {frame.name}"
                for frame in traceback.extract_tb(tb)
            ]
        return json.dumps(entry)


def _message(record: logging.LogRecord) -> str:
    """The formatted message, or its template when the arguments do not
    fit (logging's own error report would print the arguments)."""
    try:
        return record.getMessage()
    except (TypeError, ValueError, KeyError):
        return f"{record.msg} [unformattable arguments]"


class StdoutHandler(logging.StreamHandler[TextIO]):
    """A stream handler that writes to whatever ``sys.stdout`` is now.

    A handler bound to the stream at configuration time breaks when the
    stream is swapped (pytest's capture) or closed. This one looks it up
    on each record.
    """

    def __init__(self) -> None:
        super().__init__(sys.stdout)

    @property
    def stream(self) -> TextIO:
        return sys.stdout

    @stream.setter
    def stream(self, value: TextIO) -> None:
        """Ignored: the stream is always the current stdout."""


class QueryStringFilter(logging.Filter):
    """Drop query strings from a record's message (``django.server``)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _QUERY.sub("", _message(record))
        record.args = ()
        return True
