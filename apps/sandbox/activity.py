"""What an application did in a local partner sandbox (#74, ADR 0114).

The activity middleware writes one record per Partner Application, keyed
by its ``client_id``, in the cache: how many 409 ``duplicate_match`` and
429 answers the partner API gave it, the time a 429 allowed the next
request, and how many later requests came before that time (``early``)
or at or after it (``waited``). It holds counts and one time only, never
a request, a body, a token, or anything about a player. ``sandbox_check``
reads it. The record is advisory: the partner holds the whole stack.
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
    early: int = 0
    waited: int = 0
    # When the latest 429 allowed the next request (a POSIX timestamp),
    # until a request comes at or after it.
    retry_at: float | None = None

    def with_retry_at(self, when: datetime | None) -> "Activity":
        return replace(self, retry_at=None if when is None else when.timestamp())


def read(client_id: str) -> Activity:
    stored = cache.get(cache_key(client_id))
    if not isinstance(stored, dict):
        return Activity()
    return Activity(**stored)


def write(client_id: str, record: Activity) -> None:
    cache.set(cache_key(client_id), asdict(record), TIMEOUT_SECONDS)


def record_request(
    client_id: str,
    *,
    status: int,
    duplicate: bool,
    retry_after_seconds: int | None,
    now: datetime | None = None,
) -> None:
    """Count one partner API answer for ``client_id``.

    A request while a 429's wait is pending counts as early before the
    time and as waiting at or after it, which ends the wait. Then a 409
    ``duplicate_match`` and a 429 are counted, and a 429 starts a new wait
    of ``retry_after_seconds``.
    """
    moment = (now or datetime.now(tz=UTC)).timestamp()
    record = read(client_id)
    if record.retry_at is not None:
        if moment < record.retry_at:
            record = replace(record, early=record.early + 1)
        else:
            record = replace(record, waited=record.waited + 1, retry_at=None)
    if status == 409 and duplicate:
        record = replace(record, duplicates=record.duplicates + 1)
    if status == 429:
        wait = max(retry_after_seconds or 0, 0)
        record = replace(record, throttled=record.throttled + 1, retry_at=moment + wait)
    write(client_id, record)
