"""How long a match waits for its live rating update, as the worker counts it
(#812, ADR 0165: OD3, OD18, OD30). Made-up data only."""

import logging
from typing import Any

import pytest
from billiard.exceptions import SoftTimeLimitExceeded
from kombu import Connection

from apps.ratings import services
from apps.ratings.services import LiveUpdateOutcome
from apps.ratings.tasks import update_ratings_for_match
from config import celery_app, counters, task_counters
from config.celery import ping
from config.task_counters import QUEUED_AT, UPDATE_RATINGS, WAIT_LABELS
from config.tests.counted_tasks import (  # noqa: F401 - child is a fixture
    child,
    run,
)
from config.tests.counter_store import CounterStore

NOW = 1_773_057_750.0
WINDOW = counters.window_key("worker", NOW)
SECRET = "robin.quillfeather@example.org"


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(task_counters, "_time", lambda: NOW)


def _update(
    monkeypatch: pytest.MonkeyPatch,
    outcome: LiveUpdateOutcome | Exception = LiveUpdateOutcome.UPDATED,
    headers: dict[str, Any] | None = None,
) -> None:
    """One run of the live update that ends as ``outcome`` says."""

    def update(match_id: object) -> LiveUpdateOutcome:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(services, "update_ratings_for_match", update)
    run("1", task=update_ratings_for_match, headers=headers)


def _waits(store: CounterStore) -> dict[str, str]:
    return {
        field: value
        for field, value in store.hashes.get(WINDOW, {}).items()
        if field.startswith("rating_wait:")
    }


# When the match counted


def _headers_of(task: Any, *args: Any) -> dict[str, Any]:
    """The headers of the message that ``delay`` leaves in the queue."""
    with (
        Connection("memory://") as conn,
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setitem(celery_app.conf, "task_always_eager", False)
        name = "ratings" if task is update_ratings_for_match else "default"
        queue = conn.SimpleQueue(name)
        queue.clear()
        task.apply_async(args, connection=conn)
        message = queue.get(block=False)
        message.ack()
        headers: dict[str, Any] = message.headers
        return headers


def test_a_queued_live_update_carries_the_time_it_was_queued() -> None:
    assert _headers_of(update_ratings_for_match, 1)[QUEUED_AT] == NOW


def test_no_other_task_carries_it() -> None:
    assert QUEUED_AT not in _headers_of(ping)


def test_a_broken_clock_still_queues_the_live_update(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> float:
        raise OSError(SECRET)

    monkeypatch.setattr(task_counters, "_time", broken)

    headers = _headers_of(update_ratings_for_match, 1)

    assert headers["task"] == UPDATE_RATINGS
    assert QUEUED_AT not in headers
    assert SECRET not in caplog.text


def test_headers_that_cannot_be_written_do_not_raise() -> None:
    task_counters.mark_queued(None)


def test_a_time_limit_that_comes_while_queuing_passes_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stopped() -> float:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(task_counters, "_time", stopped)

    with pytest.raises(SoftTimeLimitExceeded):
        task_counters.mark_queued({})


# What the worker counts


def test_od30_the_ranges_of_a_wait_are_fixed() -> None:
    assert WAIT_LABELS == (
        "to_5000ms",
        "to_15000ms",
        "to_30000ms",
        "to_60000ms",
        "to_120000ms",
        "to_300000ms",
        "to_600000ms",
        "to_1800000ms",
        "to_3600000ms",
        "to_21600000ms",
        "over_21600000ms",
    )


@pytest.mark.usefixtures("child")
@pytest.mark.parametrize(
    ("waited", "label"),
    [
        (0, "to_5000ms"),
        (5, "to_5000ms"),
        (31, "to_60000ms"),
        (7200, "to_21600000ms"),
        (86_400, "over_21600000ms"),
        # The clocks of two machines differ a little.
        (-3, "to_5000ms"),
    ],
)
def test_an_update_counts_its_wait_in_one_range(
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    waited: float,
    label: str,
) -> None:
    before = counter_store.calls

    _update(monkeypatch, headers={QUEUED_AT: NOW - waited})

    assert _waits(counter_store) == {f"rating_wait:{label}": "1"}
    # In the write that ends the run, not in one of its own.
    assert counter_store.calls - before == 2
    assert counter_store.hashes[WINDOW][f"succeeded:{UPDATE_RATINGS}"] == "1"


@pytest.mark.usefixtures("child")
@pytest.mark.parametrize(
    "outcome",
    [
        *(one for one in LiveUpdateOutcome if one is not LiveUpdateOutcome.UPDATED),
        RuntimeError(SECRET),
    ],
)
def test_any_other_outcome_counts_no_wait(
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    outcome: LiveUpdateOutcome | Exception,
) -> None:
    monkeypatch.setattr(
        "apps.ratings.tasks._request_replay_after_failure", lambda match_id: None
    )

    _update(monkeypatch, outcome, headers={QUEUED_AT: NOW - 10})

    assert _waits(counter_store) == {}
    assert counter_store.hashes[WINDOW][f"started:{UPDATE_RATINGS}"] == "1"


@pytest.mark.usefixtures("child")
@pytest.mark.parametrize(
    "headers", [{}, *({QUEUED_AT: bad} for bad in (None, SECRET, float("nan")))]
)
def test_a_message_without_a_usable_time_counts_no_wait(
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, Any],
) -> None:
    """Such as one that the release before queued."""
    _update(monkeypatch, headers=headers)

    assert _waits(counter_store) == {}
    assert counter_store.hashes[WINDOW][f"succeeded:{UPDATE_RATINGS}"] == "1"


@pytest.mark.usefixtures("child")
def test_another_task_with_that_result_counts_no_wait(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ping, "run", lambda: "updated")

    run("", task=ping, headers={QUEUED_AT: NOW - 10})

    assert _waits(counter_store) == {}


@pytest.mark.usefixtures("child")
def test_an_eager_run_counts_no_wait(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        services, "update_ratings_for_match", lambda match_id: "updated"
    )

    headers: Any = {QUEUED_AT: NOW - 10}

    update_ratings_for_match.apply(args=(1,), headers=headers)

    assert counter_store.hashes == {}


@pytest.mark.usefixtures("child")
def test_od3_only_the_range_is_stored_and_nothing_is_logged(
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="config")

    _update(monkeypatch, headers={QUEUED_AT: NOW - 12.345})

    assert "12.345" not in "\n".join(counter_store.written)
    assert "config.task_counters" not in {record.name for record in caplog.records}


def test_the_name_and_the_outcome_are_those_of_the_task() -> None:
    assert update_ratings_for_match.name == UPDATE_RATINGS
    assert LiveUpdateOutcome.UPDATED.value == task_counters.UPDATED
