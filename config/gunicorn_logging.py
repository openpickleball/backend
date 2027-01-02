"""gunicorn's error log as JSON lines on stdout (#66, ADR 0076).

``gunicorn.conf.py`` names ``JsonErrorLogger`` as gunicorn's logger
class. gunicorn's own records (boot, worker starts and exits, errors) go
through ``config.logging.JsonFormatter`` to stdout instead of plain text
to stderr. The access log is left as gunicorn has it: off unless asked
for, and then in its own format (the client IP check in
docs/deployment.md reads it).
The error log also drops query strings, since gunicorn logs
raw request URIs ("Error handling request <uri>"). Its "Invalid request"
line quotes what the client sent, so it keeps only the exception's class.
gunicorn's logger does not propagate, so a worker's Django root handler
never prints these records a second time.
"""

import logging
import sys
from typing import Any

from gunicorn import glogging  # type: ignore[import-untyped]

from config.logging import JsonFormatter, QueryStringFilter


class InvalidRequestFilter(logging.Filter):
    """Keep only the exception's class of gunicorn's line about a request it
    cannot parse.

    gunicorn puts the client's IP and the exception's text in one finished
    string (``Worker.handle_error``), and that text quotes the request. The
    exception is not on the record, but it is still being handled here.
    """

    _START = "Invalid request from ip="

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and record.msg.startswith(self._START):
            exc_type = sys.exc_info()[0]
            name = f": {exc_type.__name__}" if exc_type is not None else ""
            record.msg = f"Invalid request{name}"
            record.args = ()
        return True


class JsonErrorLogger(glogging.Logger):  # type: ignore[misc]
    def _set_handler(
        self,
        log: logging.Logger,
        output: str | None,
        fmt: logging.Formatter,
        stream: Any = None,
    ) -> None:
        if log is self.error_log:
            fmt = JsonFormatter()
            if output == "-":
                stream = sys.stdout
        super()._set_handler(log, output, fmt, stream)
        # On the logger, not the handler, so the record is stripped before
        # any handler (Sentry's logging integration included) sees it.
        if log is self.error_log:
            for filter_class in (InvalidRequestFilter, QueryStringFilter):
                if not any(isinstance(f, filter_class) for f in log.filters):
                    log.addFilter(filter_class())
