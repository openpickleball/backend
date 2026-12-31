"""What became of emails and pushes, counted in Valkey (#811, ADR 0165).
Made-up data only."""

import logging
from collections.abc import Callable
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from config import counters, delivery_counts, task_counters
from config.delivery_counts import EmailEnd, EmailGroup, PushEnd
from config.tests.counter_store import CounterStore

DAY = 24 * 60 * 60
# 2026-03-09 00:00 UTC
MIDNIGHT = 1_773_014_400
NOW = MIDNIGHT + 11 * 60 * 60 + 1234.5
WINDOW = f"open-counters:delivery:{counters.window_start(NOW)}"
DAY_KEY = f"open-counters:email-groups:{MIDNIGHT}"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    now = {"at": NOW}
    monkeypatch.setattr(delivery_counts, "_time", lambda: now["at"])
    return now


def test_a_sent_email_is_counted_with_its_wait_and_its_group(
    counter_store: CounterStore,
) -> None:
    delivery_counts.count_email(EmailEnd.SENT, EmailGroup.ACCOUNT, waited=7)

    assert "to_15000ms" in task_counters.WAIT_LABELS
    assert counter_store.hashes == {
        WINDOW: {"email:sent": "1", "email_wait:to_15000ms": "1"},
        DAY_KEY: {"account:sent": "1"},
    }
    assert counter_store.calls == 1


@pytest.mark.parametrize("end", [EmailEnd.RETRIED, EmailEnd.FAILED])
def test_only_a_sent_email_has_a_wait(
    counter_store: CounterStore, end: EmailEnd
) -> None:
    delivery_counts.count_email(end, EmailGroup.MATCH, waited=7, number=3)

    assert counter_store.hashes == {
        WINDOW: {f"email:{end}": "3"},
        DAY_KEY: {f"match:{end}": "3"},
    }


def test_od32_the_five_minutes_hold_no_group(counter_store: CounterStore) -> None:
    for group in EmailGroup:
        for end in EmailEnd:
            delivery_counts.count_email(end, group, waited=1)

    fields = " ".join(counter_store.hashes[WINDOW])
    assert not any(group in fields for group in EmailGroup)


@pytest.mark.parametrize("end", list(PushEnd))
def test_a_push_is_counted_as_a_total(
    counter_store: CounterStore, end: PushEnd
) -> None:
    delivery_counts.count_push(end)

    assert counter_store.hashes == {WINDOW: {f"push:{end}": "1"}}
    assert counter_store.expires == {WINDOW: counters.KEEP_SECONDS}


def test_od32_the_day_never_shows_when_the_last_email_went(
    counter_store: CounterStore, clock: dict[str, float]
) -> None:
    expires = set()
    for second in (0, 1, DAY / 2, DAY - 1):
        clock["at"] = MIDNIGHT + second
        delivery_counts.count_email(EmailEnd.SENT, EmailGroup.ACCOUNT)
        expires.add(counter_store.expires[DAY_KEY])

    assert expires == {MIDNIGHT + DAY + 3 * DAY}


def test_od23_a_mark_makes_a_time_without_an_email_zero(
    counter_store: CounterStore,
) -> None:
    delivery_counts.mark()

    assert counter_store.hashes == {WINDOW: {"ticks": "1"}, DAY_KEY: {"ticks": "1"}}
    assert counter_store.expires == {
        WINDOW: counters.KEEP_SECONDS,
        DAY_KEY: MIDNIGHT + 4 * DAY,
    }
    assert counter_store.calls == 1
    assert delivery_counts.read_day(MIDNIGHT) == {"ticks": 1}
    assert delivery_counts.read_day(MIDNIGHT - DAY) == {}


def test_the_counts_of_five_minutes_are_read_with_whether_counting_worked(
    counter_store: CounterStore,
) -> None:
    assert delivery_counts.read_counts([NOW]) == ([{}], False)

    # The mark of the worker says nothing of emails and pushes.
    counter_store.hashes[counters.window_key("worker", NOW)] = {"ticks": "1"}
    assert delivery_counts.read_counts([NOW]) == ([{}], False)

    delivery_counts.mark()
    delivery_counts.count_push(PushEnd.SENT)
    assert delivery_counts.read_counts([NOW, NOW + 300]) == (
        [{"ticks": 1, "push:sent": 1}, {}],
        True,
    )


def test_a_read_raises_when_valkey_fails(counter_store: CounterStore) -> None:
    counter_store.error = ConnectionError("made up")

    with pytest.raises(ConnectionError):
        delivery_counts.read_counts([NOW])
    with pytest.raises(ConnectionError):
        delivery_counts.read_day(MIDNIGHT)


COUNTS: list[Any] = [
    lambda: delivery_counts.count_email(EmailEnd.SENT, EmailGroup.OTHER, waited=1),
    lambda: delivery_counts.count_push(PushEnd.FAILED),
    delivery_counts.mark,
]


@pytest.mark.parametrize("count", COUNTS, ids=["email", "push", "mark"])
@pytest.mark.parametrize("error", [SoftTimeLimitExceeded, RuntimeError, OSError])
def test_od18_nothing_that_goes_wrong_reaches_the_caller(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    count: Callable[[], None],
    error: type[Exception],
) -> None:
    def write(*args: Any, **kwargs: Any) -> None:
        raise error("robin.quillfeather@example.org")

    monkeypatch.setattr(counters, "write", write)

    with caplog.at_level(logging.DEBUG):
        count()

    assert "quillfeather" not in caplog.text
    logged = [] if error is SoftTimeLimitExceeded else [error.__name__]
    assert [r.getMessage().split()[-1] for r in caplog.records] == logged
