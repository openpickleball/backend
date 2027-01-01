"""gunicorn settings, read from the repo root by `uv run gunicorn`.

PORT (default 8000) and WEB_CONCURRENCY (default 2, the number of worker
processes) come from the process environment only, never from .env.
DigitalOcean App Platform sets PORT. A bad PORT stops startup with an
error that names the variable and never echoes the value; a blank PORT
means the default.

gunicorn itself parses WEB_CONCURRENCY with int() before it reads this
file, so a blank or non-integer value stops startup with gunicorn's own
error. This file refuses the integers gunicorn accepts that are not a
plain number of at least 1. Run `manage.py collectstatic --noinput`
first, so WhiteNoise has the static files to serve.

The request line limit is gunicorn's non-zero maximum, 8190 bytes, so a
partner can re-check a full bulk request (100 external IDs of up to 68
characters that need no percent encoding) with one GET of the match list
(#72, ADR 0091); longer IDs fit fewer. gunicorn answers a longer request
line with its own 414, and headers past the field limits with its own
431, before Django runs. The header limits are gunicorn's defaults, set
here so they are explicit.

gunicorn's own records (boot, worker starts and exits, errors) are JSON
lines on stdout, with the formatter the app uses (config/gunicorn_logging.py,
#66, ADR 0076). There is no access log: its lines would carry query
strings, and the app logs every 4xx and 5xx response itself.
"""

import os
from typing import Any


def _whole_number(
    name: str, default: int, low: int, high: int | None, *, blank_is_unset: bool
) -> int:
    """Read a whole number from the environment, failing without echoing it."""
    raw = os.environ.get(name, "").strip()
    if name not in os.environ or (blank_is_unset and not raw):
        return default
    # isdigit() alone accepts non-ASCII digits, which int() would read.
    if raw.isascii() and raw.isdigit():
        value = int(raw)
        if value >= low and (high is None or value <= high):
            return value
    limit = f"from {low} to {high}" if high is not None else f"of at least {low}"
    raise ValueError(f"Set {name} to a whole number {limit}, or leave it unset.")


wsgi_app = "config.wsgi:application"
bind = f"0.0.0.0:{_whole_number('PORT', 8000, 1, 65535, blank_is_unset=True)}"
workers = _whole_number("WEB_CONCURRENCY", 2, 1, None, blank_is_unset=False)
# Seconds a request may take before gunicorn kills its worker. gunicorn's
# default, set here because other limits must stay under it: a picture's
# decode (MAX_DECODE_SECONDS in apps/players/pictures.py) and a storage call.
timeout = 30
# gunicorn 27 opens a Unix control socket by default that accepts reload,
# shutdown, and worker commands. Nothing uses it, so it stays off.
control_socket_disable = True

# The request line (method, path, query, and version), at gunicorn's
# non-zero maximum, and the header limits at its defaults (ADR 0091).
limit_request_line = 8190
limit_request_fields = 100
limit_request_field_size = 8190

# gunicorn's own records as JSON lines on stdout.
logger_class = "config.gunicorn_logging.JsonErrorLogger"


# What the Requests tab of the staff dashboard counts (#808, ADR 0165). Each
# hook imports inside itself and only in a worker: the process that forks the
# workers must load no settings and start no thread.


def _is_loaded(worker: Any) -> bool:
    """Whether this process is that worker, with the app loaded. gunicorn also
    calls ``worker_exit`` in the process that forks."""
    return bool(worker.booted) and worker.pid == os.getpid()


def post_worker_init(worker: Any) -> None:
    from config import request_counters

    try:
        # The first workers have the ages 1 to ``workers``. A later one
        # replaces one that ended. Before the start, which may fail.
        if worker.age > worker.cfg.workers:
            request_counters.note("restarts")
        request_counters.start()
    except Exception as exc:  # Counting must never keep a worker from working.
        worker.log.warning("Counting did not start: %s", type(exc).__name__)


def worker_abort(worker: Any) -> None:
    """gunicorn ends a worker whose request ran over ``timeout``. It kills the
    worker a second later, so this must be short."""
    if not _is_loaded(worker):
        return
    from config import request_counters

    try:
        request_counters.note("timeouts")
    except Exception as exc:
        worker.log.warning("A timeout was not counted: %s", type(exc).__name__)


def worker_exit(server: Any, worker: Any) -> None:
    if _is_loaded(worker):
        from config import request_counters

        request_counters.stop()
