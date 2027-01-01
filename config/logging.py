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
- an exception passed as a message argument, a message that is the
  record's own exception or its text, and the ``exc`` argument of
  Celery's task lines become the exception's class name; any other text
  a library puts in a message is only scrubbed;
- ``QueryStringFilter`` drops query strings from ``django.server`` lines,
  from Django's CSRF lines (a refused Referer), and from gunicorn's error
  log (``config/gunicorn_logging.py``);
- the private admin path (``ADMIN_URL``, ADR 0045) becomes ``/[admin]``,
  and a Log in with OPEN consent handle (#75) or a rating card's token
  (#717) in a path is filtered.

The request ID comes from ``config.request_id.RequestIdMiddleware`` and
the task context from the Celery signal receivers in ``config/celery.py``.
A Sentry log holds the same message and the same fields, except ``time``
and ``stack`` (#956, ADR 0183): ``SafeRecordFilter`` and the formatter
share the code that makes them.
Nothing here loads Django settings: gunicorn's master imports this module
through ``gunicorn.conf.py``. The admin path is read only from settings
Django has already loaded.
"""

import json
import logging
import re
import sys
import traceback
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, TextIO

from config.sentry import FILTERED, scrub_text, without_path_tokens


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
# The text of a Sentry log whose record could not be read.
UNREADABLE: Final = "[unreadable log record]"


class JsonFormatter(logging.Formatter):
    """One JSON object per record, with the allowlisted fields only."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": safe_message(record),
            **context_fields(record),
        }
        if record.exc_info and record.exc_info[0] is not None:
            entry["stack"] = [
                f"{frame.filename}:{frame.lineno} in {frame.name}"
                for frame in traceback.extract_tb(record.exc_info[2])
            ]
        return json.dumps(entry)


def safe_message(record: logging.LogRecord) -> str:
    """The record's message without exception text, the private admin path,
    path tokens, emails, tokens, secrets, and IP addresses. The runtime line
    of a record has it, and so does its Sentry log: ``SafeRecordFilter`` and
    ``config.sentry.before_send_log`` each do one half of it."""
    return scrub_text(_unscrubbed_message(record))


def _unscrubbed_message(record: logging.LogRecord) -> str:
    """Everything ``safe_message`` does before the last step,
    ``scrub_text``. That step must run once: on its own output it can remove
    more."""
    return without_path_tokens(_without_admin_path(_message(record)))


def context_fields(record: logging.LogRecord) -> dict[str, str | int]:
    """The request or task a record was logged in, its status code, and its
    exception's class, each only when there is one. The runtime line and the
    Sentry log of a record both hold them. ``config.sentry`` names the same
    fields in ``_KEPT_LOG_ATTRIBUTES``, so a new one goes in both."""
    fields: dict[str, str | int] = {}
    current_request = request_id.get()
    if current_request:
        fields["request_id"] = current_request
    task = task_context.get()
    if task is not None:
        fields["task_name"] = task.task_name
        fields["task_id"] = task.task_id
        if task.queue:
            fields["queue"] = task.queue
    status_code = getattr(record, "status_code", None)
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        fields["status_code"] = status_code
    if record.exc_info and record.exc_info[0] is not None:
        fields["exc_type"] = record.exc_info[0].__name__
    return fields


class SafeRecordFilter(logging.Filter):
    """Gives its handler a new record with only what a runtime line may hold
    (#956, ADR 0183): the message, the context fields, and where and when the
    record was made.

    The message is not finished here. Emails, tokens, secrets, and IP
    addresses are still in it, and ``config.sentry.before_send_log`` removes
    them with ``scrub_text``. So never use this filter without that hook.

    It is for Sentry's logs handler (``config.sentry.init_sentry``), which
    reads a record's arguments, extras, and exception. A handler's filter may
    return another record, which only that handler gets. The given record
    never changes, since Sentry's events and breadcrumbs read it next.
    """

    _KEPT = frozenset(
        {
            "name",
            "levelno",
            "levelname",
            "pathname",
            "filename",
            "module",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "relativeCreated",
            "thread",
            "threadName",
            "process",
            "processName",
        }
    )

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        fields: dict[str, str | int]
        try:
            message, fields = _unscrubbed_message(record), context_fields(record)
        except Exception:
            # Sentry calls its handler outside its own error capture, so an
            # error here would reach the code that logged. Nothing of such a
            # record can be trusted to be safe, so a fixed text stands in.
            message, fields = UNREADABLE, {}
        kept = {
            name: value for name, value in vars(record).items() if name in self._KEPT
        }
        # An attribute the record lacks keeps makeLogRecord's own default.
        return logging.makeLogRecord({**kept, "msg": message, **fields})


class _ClassName(str):
    """An exception's class name, the same under ``%s`` and ``%r``."""

    def __repr__(self) -> str:
        return str(self)


def _message(record: logging.LogRecord) -> str:
    """The formatted message, built as ``LogRecord.getMessage`` builds it
    but without changing the record: other handlers, such as Sentry's for
    events and breadcrumbs, still see it whole.

    Exceptions are replaced before formatting, so no exception text gets
    in and the rest of the message stays as written: an argument that is
    an exception becomes its class name, and so does a message that is
    the record's own exception (``logger.exception(exc)``) or its text
    (Django's security loggers log ``str(exc)``). A mapping argument named
    ``exc`` (Celery's task failure, retry, and rejection lines, which pass
    the exception's ``repr``) becomes the class name too. When the
    arguments do not fit, the template alone is returned: logging's own
    error report would print the arguments.
    """
    args: tuple[object, ...] | Mapping[str, object] | None = record.args
    if isinstance(args, Mapping):
        replaced = {key: _without_exception(value) for key, value in args.items()}
        if "exc" in args:
            replaced["exc"] = _ClassName(_exception_name(args["exc"], record))
        args = replaced
    elif isinstance(args, tuple):
        args = tuple(_without_exception(value) for value in args)
    try:
        msg = _own_exception_message(record)
        message = msg if msg is not None else str(record.msg)
        if args:
            message = message % args
    except Exception:  # Any failure, a model's __str__ raising included.
        template = record.msg if isinstance(record.msg, str) else FILTERED
        return f"{template} [unformattable arguments]"
    return message


def _without_exception(value: object) -> object:
    if isinstance(value, BaseException):
        return _ClassName(type(value).__name__)
    return value


def _own_exception_message(record: logging.LogRecord) -> str | None:
    """The class name when the message is an exception, or is the text of
    the record's own exception; otherwise None."""
    if isinstance(record.msg, BaseException):
        return type(record.msg).__name__
    exc = _record_exception(record)
    if exc is None or record.args:
        return None
    try:
        text = str(exc)
    except Exception:  # A broken __str__ names nothing.
        return None
    if str(record.msg) == text:
        return type(exc).__name__
    return None


def _record_exception(record: logging.LogRecord) -> BaseException | None:
    if record.exc_info and record.exc_info[1] is not None:
        return record.exc_info[1]
    return None


def _exception_name(value: object, record: logging.LogRecord) -> str:
    """The class name standing in for an ``exc`` argument's text."""
    exc = _record_exception(record)
    if exc is not None:
        return type(exc).__name__
    if isinstance(value, BaseException):
        return type(value).__name__
    return FILTERED


def _without_admin_path(message: str) -> str:
    """The message with the private admin path (``ADMIN_URL``, ADR 0045)
    replaced by ``/[admin]``.

    Settings are read only once Django has loaded them: gunicorn's master
    imports this module and formats its own lines before any settings
    exist, and reading them here must never load them.
    """
    from django.conf import settings
    from django.core.exceptions import ImproperlyConfigured

    try:
        if not settings.configured:
            return message
        admin_url = str(getattr(settings, "ADMIN_URL", "") or "")
    except (ImproperlyConfigured, AttributeError):
        return message
    stem = admin_url.strip("/")
    if not stem:
        return message
    # Django routes paths case-sensitively, but a 404 can still spell the
    # admin path in another case.
    return re.sub(
        rf"/{re.escape(stem)}(?![\w-])", "/[admin]", message, flags=re.IGNORECASE
    )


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
    """Drop query strings from a record's message.

    ``_message`` never raises, so neither does this filter.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _QUERY.sub("", _message(record))
        record.args = ()
        return True
