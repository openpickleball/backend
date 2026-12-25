"""What an application did in a local partner sandbox (#74, ADR 0114).

The activity middleware writes one record per Partner Application, keyed
by its ``client_id``, in the cache: how many 409 ``duplicate_match`` and
429 answers the partner API gave it, and, for the latest wait only, the
time a 429 allowed the next request, how many requests came before that
time (``early``), and whether one came at or after it (``waited``, 0 or
1). A 429 during a wait (an early request) continues that wait; a 429
with no wait pending starts a new one, so one early request does not
count against a later 429.

It also holds the earliest expiry of the client credentials tokens the
application used (``first_expiry``), and whether it then used one created
at or after that time (``refreshed``, 0 or 1). The daily
``clear_expired_tokens`` deletes expired tokens, so the database alone
forgets this (#88). A player's token counts for neither.

The record holds counts, flags, and two times only, never a request, a
body, a token, or anything about a player. ``sandbox_check`` reads it. The
record is advisory: the partner holds the whole stack.
"""

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime

from django.core.cache import cache

# A week: long enough to run the check after a day's work.
TIMEOUT_SECONDS = 7 * 24 * 60 * 60


def cache_key(client_id: str) -> str:
    return f"sandbox:activity:{client_id}"


@dataclass(frozen=True)
class Activity:
    """One application's sandbox activity record."""

    duplicates: int = 0
    throttled: int = 0
    # The latest wait only: requests before Retry-After allowed them, and
    # 1 once a request came at or after it.
    early: int = 0
    waited: int = 0
    # When the latest 429 allowed the next request (a POSIX timestamp),
    # until a request comes at or after it.
    retry_at: float | None = None
    # The earliest expiry of the client credentials tokens used (a POSIX
    # timestamp), and 1 once one created at or after it was used.
    first_expiry: float | None = None
    refreshed: int = 0

    @property
    def handled_latest_429(self) -> bool:
        """Whether the latest 429's wait ended with a request at or after
        Retry-After, and no request came early during it."""
        return (
            self.throttled > 0
            and self.retry_at is None
            and self.waited > 0
            and self.early == 0
        )

    def with_retry_at(self, when: datetime | None) -> "Activity":
        return replace(self, retry_at=None if when is None else when.timestamp())


def read(client_id: str) -> Activity:
    stored = cache.get(cache_key(client_id))
    if not isinstance(stored, dict):
        return Activity()
    return Activity(**stored)


def write(client_id: str, record: Activity) -> None:
    cache.set(cache_key(client_id), asdict(record), TIMEOUT_SECONDS)


@dataclass(frozen=True)
class TokenTimes:
    """When a client credentials token was created and when it expires."""

    created: datetime
    expires: datetime


def _with_token(record: Activity, token: TokenTimes) -> Activity:
    expires = token.expires.timestamp()
    if record.first_expiry is None:
        return replace(record, first_expiry=expires)
    if token.created.timestamp() >= record.first_expiry:
        return replace(record, refreshed=1)
    return replace(record, first_expiry=min(record.first_expiry, expires))


def record_request(
    client_id: str,
    *,
    status: int,
    duplicate: bool,
    retry_after_seconds: int | None,
    token: TokenTimes | None = None,
    now: datetime | None = None,
) -> None:
    """Count one partner API answer for ``client_id``.

    A request while a wait is pending counts as early before its time, and
    at or after it ends the wait as waited. Then a 409 ``duplicate_match``
    is counted, and a 429 is counted and sets the time of
    ``retry_after_seconds`` from now: during a pending wait (an early
    request) it continues that wait, otherwise it starts a new one with
    nothing early and nothing waited. ``token`` is the request's client
    credentials token, or None for a player's.
    """
    moment = (now or datetime.now(tz=UTC)).timestamp()
    record = read(client_id)
    pending = record.retry_at is not None and moment < record.retry_at
    if pending:
        record = replace(record, early=record.early + 1)
    elif record.retry_at is not None:
        record = replace(record, waited=1, retry_at=None)
    if status == 409 and duplicate:
        record = replace(record, duplicates=record.duplicates + 1)
    if status == 429:
        wait = max(retry_after_seconds or 0, 0)
        if not pending:
            record = replace(record, early=0, waited=0)
        record = replace(record, throttled=record.throttled + 1, retry_at=moment + wait)
    if token is not None:
        record = _with_token(record, token)
    write(client_id, record)
