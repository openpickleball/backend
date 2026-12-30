"""How the calls OPEN makes to outside services went (#820, ADR 0165).

Five places in OPEN call a service they do not run: email, pictures, the
breached password check, push, and the check of the status page's runs. Each
one tells ``record()`` how its call went. Nothing is ever called only to test
a service.

Stored is the fixed name of the service, one of six results, and the range
that the time taken falls in. Never an address, a file name, a hash or a
part of one, a push endpoint, a status text, or an error (OD3). All push
services count as one, because the maker of a browser describes the player's
device.

Two kinds of keys in Valkey, written through ``config.counters``:

- **The counts of each 5 minutes,** for the charts.
- **The state of each service,** one hash: when it was last called, when it
  last worked, how often it failed since, and the last result.

Web processes and the worker add to the same keys, because the counts are
those of the service, not of a kind of process.

**The breached password check keeps less** (OD32). Its last call is when
somebody set a password. So it has no counts and no result, and only the day
of its last call. It has a state hash of its own, which expires at a time
counted from that day: in a shared hash, or with a time to live that starts
again at each call, Valkey itself would show the time.
"""

import contextlib
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings

from config import counters, response_times
from config.counters import Command

logger = logging.getLogger(__name__)


class Service(StrEnum):
    EMAIL = "email"
    PICTURES = "pictures"
    PASSWORDS = "passwords"
    PUSH = "push"
    STATUS_CHECKS = "status_checks"


class Result(StrEnum):
    """How a call went."""

    SUCCESS = "success"
    REFUSED = "refused"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    TIMEOUT = "timeout"
    NO_CONNECTION = "no_connection"


# The service answered, so the time taken is its response time.
_ANSWERED: Final = frozenset(
    {Result.SUCCESS, Result.REFUSED, Result.RATE_LIMITED, Result.SERVER_ERROR}
)

# "<service>:last", ":success", ":failures", and ":result"
STATE: Final = "open-counters:service-state"
# ":last" and ":failures" of the breached password check
PASSWORDS_STATE: Final = "open-counters:password-check-state"
STATE_SECONDS: Final = 30 * 24 * 60 * 60
_DAY: Final = 24 * 60 * 60

clock = time.monotonic
_time = time.time


def is_on(service: Service) -> bool:
    """Whether the settings let OPEN call ``service``."""
    match service:
        case Service.EMAIL:
            return settings.EMAIL_BACKEND == "anymail.backends.resend.EmailBackend"
        case Service.PICTURES:
            backend = settings.STORAGES["profile_pictures"]["BACKEND"]
            return bool(backend == "storages.backends.s3.S3Storage")
        case Service.PUSH:
            from apps.notifications.vapid import push_enabled

            return push_enabled()
        case Service.STATUS_CHECKS:
            return bool(settings.STATUS_CHECKS_ALERT_ENABLED)
        case Service.PASSWORDS:
            return True


# What a call came to


def result_of_status(status: int, *, failed: bool = False) -> Result:
    """The result of an answer with this HTTP status.

    ``failed`` says that OPEN could not use the answer, so a 2xx is no
    success either.
    """
    if 200 <= status < 300 and not failed:
        return Result.SUCCESS
    if status == 429:
        return Result.RATE_LIMITED
    if 400 <= status < 500:
        return Result.REFUSED
    return Result.SERVER_ERROR


def result_of_outbound_error(error: Exception) -> Result | None:
    """The result of an error of ``apps.outbound_http``. None when OPEN
    itself refused to send."""
    from apps.outbound_http import client

    match error:
        case client.OutboundRequestFailed(reason=client.FailureReason.TIMEOUT):
            return Result.TIMEOUT
        case client.OutboundRequestFailed(reason=client.FailureReason.PROTOCOL):
            return Result.SERVER_ERROR
        case client.OutboundRequestFailed():
            return Result.NO_CONNECTION
        case client.DestinationRefused(reason=client.RefusalReason.DNS):
            return Result.NO_CONNECTION
        case client.ResponseTooLarge():
            return Result.SERVER_ERROR
    return None


# Writing


def record(service: Service, result: Result | None, took: float | None = None) -> None:
    """Count one call that took ``took`` seconds.

    None as the result counts nothing: the mistake was OPEN's own, or
    nothing was sent. This raises no error of its own and holds the caller up
    for at most ``counters.WAIT_SECONDS`` (OD18). In a web process it may wait
    for the write of the request counters first, about 0.35 seconds in all. An
    exception that a signal
    raises, such as Celery's soft time limit, passes through. So when the
    call must not be repeated, first store what it led to.
    """
    try:
        if result is not None and is_on(service):
            counters.write(_commands(service, result, took))
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning("A service call was not counted: %s", type(exc).__name__)


def record_at_end(
    service: Service, result: Result | None, took: float | None = None
) -> None:
    """``record()`` for a task with only short work left.

    A soft time limit that comes while counting is dropped, so the task
    still does the rest, such as asking for a retry.
    """
    with contextlib.suppress(SoftTimeLimitExceeded):
        record(service, result, took)


def _state_key(service: Service) -> str:
    return PASSWORDS_STATE if service is Service.PASSWORDS else STATE


def _commands(service: Service, result: Result, took: float | None) -> list[Command]:
    now = int(_time())
    state = _state_key(service)
    works = result is Result.SUCCESS
    failures: Command = (
        ("HSET", state, f"{service}:failures", 0)
        if works
        else ("HINCRBY", state, f"{service}:failures", 1)
    )
    if service is Service.PASSWORDS:
        day = now // _DAY * _DAY
        return [
            ("HSET", state, f"{service}:last", day),
            failures,
            ("EXPIREAT", state, day + STATE_SECONDS),
        ]
    window = counters.window_key("services", now)
    commands: list[Command] = [("HINCRBY", window, f"{service}:{result}", 1)]
    if took is not None and result in _ANSWERED:
        label = response_times.label_for(took)
        commands.append(("HINCRBY", window, f"{service}:{label}", 1))
    commands += [
        ("EXPIRE", window, counters.KEEP_SECONDS),
        ("HSET", state, f"{service}:last", now),
        ("HSET", state, f"{service}:result", result.value),
        failures,
    ]
    if works:
        commands.append(("HSET", state, f"{service}:success", now))
    return [*commands, ("EXPIRE", state, STATE_SECONDS)]


# Reading. Both raise when Valkey fails.


@dataclass(frozen=True, slots=True)
class State:
    """What is known about a service. Times are in epoch seconds."""

    # For the breached password check, the start of the UTC day.
    last: int | None = None
    success: int | None = None
    # Since the last success.
    failures: int = 0
    result: Result | None = None


def read_state() -> dict[Service, State]:
    """The state of every service."""
    keys = (STATE, PASSWORDS_STATE)
    found = counters.read([("HGETALL", key) for key in keys])
    stored = dict(zip(keys, found, strict=True))

    def number(service: Service, name: str) -> int | None:
        text = stored[_state_key(service)].get(f"{service}:{name}", "")
        return int(text) if text.isdecimal() else None

    def result(service: Service) -> Result | None:
        text = stored[_state_key(service)].get(f"{service}:result")
        return Result(text) if text in set(Result) else None

    return {
        service: State(
            last=number(service, "last"),
            success=number(service, "success"),
            failures=number(service, "failures") or 0,
            result=result(service),
        )
        for service in Service
    }


def read_counts(starts: Iterable[float]) -> tuple[list[dict[str, int]], bool]:
    """What each 5 minutes from ``starts`` counted, and whether anything was
    being counted in them.

    The worker's main process marks every 5 minutes in its own key, so its
    key says so too when no service was called.
    """
    starts = list(starts)
    found = counters.read(
        [
            ("HGETALL", counters.window_key(kind, at))
            for kind in ("services", "worker")
            for at in starts
        ]
    )
    windows = found[: len(starts)]
    return [{name: int(n) for name, n in window.items()} for window in windows], any(
        found
    )
