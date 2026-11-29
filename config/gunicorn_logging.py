"""gunicorn's error log as JSON lines on stdout (#66, ADR 0076).

``gunicorn.conf.py`` names ``JsonErrorLogger`` as gunicorn's logger
class. gunicorn's own records (boot, worker starts and exits, errors) go
through ``config.logging.JsonFormatter`` to stdout instead of plain text
to stderr. The access log is left as gunicorn has it: off unless asked
for, and then in its own format (the README's client IP check reads it).
The error log also drops query strings, since gunicorn logs
raw request URIs ("Error handling request <uri>", "Invalid request").
gunicorn's logger does not propagate, so a worker's Django root handler
never prints these records a second time.
"""

import logging
import sys
from typing import Any

from gunicorn import glogging  # type: ignore[import-untyped]

from config.logging import JsonFormatter, QueryStringFilter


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
        if log is self.error_log and not any(
            isinstance(f, QueryStringFilter) for f in log.filters
        ):
            log.addFilter(QueryStringFilter())
