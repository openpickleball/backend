"""The samples of what the web counts about its requests (#808, ADR 0165,
OD5, OD21, OD23, OD32). Made-up data only."""

from datetime import UTC, datetime, timedelta

import pytest

from apps.operations import registry
from apps.operations.models import Sample
from apps.operations.registry import ALL_STAFF, Reading
from apps.operations.services import take_samples
from config.request_labels import OPERATION_IDS
from config.tests.counter_store import CounterStore

ELEVEN = datetime(2026, 3, 9, 11, tzinfo=UTC)
FIVE_MINUTE_METRICS = {"requests_by_result", "request_times", "web_busy", "web_at_once"}


def _window(store: CounterStore, minutes: int, **counts: int) -> None:
    """What the web counted in the 5 minutes from this long after eleven."""
    at = int((ELEVEN + timedelta(minutes=minutes)).timestamp())
    store.hashes[f"open-counters:web:{at}"] = {
        name.replace("__", ":"): str(count) for name, count in counts.items()
    }


def _read(name: str) -> list[Reading]:
    [found] = [
        one
        for one in registry.collectors()
        if name in {metric.name for metric in one.metrics}
    ]
    return list(found.read(ELEVEN))


def _values(readings: list[Reading], metric: str) -> dict[str, float]:
    return {r.label: r.value for r in readings if r.metric == metric and r.value}


# Every 5 minutes


def test_five_minutes_of_requests(counter_store: CounterStore) -> None:
    _window(
        counter_store,
        0,
        looks=600,
        busy=150,
        on__7=1,
        on__8=2,
        on__9=1,
        up__0=2,
        up__30=3,
        **{
            "result:app:2xx": 10,
            "result:partner:2xx": 5,
            "result:app:5xx": 1,
            "result:sign_in:2xx": 400,
            "result:sign_in:5xx": 40,
            "time:app:to_50ms": 11,
            "time:other:over_25000ms": 2,
            "time:sign_in:to_50ms": 440,
        },
    )

    readings = _read("request_times")

    assert _values(readings, "requests_by_result") == {"2xx": 15, "5xx": 1}
    assert _values(readings, "request_times") == {
        "app.to_50ms": 11,
        "other.over_25000ms": 2,
    }
    assert _values(readings, "web_busy") == {"": 25}
    assert _values(readings, "web_at_once") == {"requests": 2, "processes": 3}
    # A zero is stored as a zero.
    assert Reading("requests_by_result", 0, "4xx") in readings


def test_a_quiet_web_is_zero(counter_store: CounterStore) -> None:
    _window(counter_store, 0, looks=600)

    readings = _read("web_busy")

    assert Reading("web_busy", 0) in readings
    assert Reading("web_at_once", 0, "requests") in readings
    # The process did not say that it was there, so this is not known.
    assert not [r for r in readings if r.label == "processes"]


def test_od23_five_minutes_that_nothing_looked_at_are_a_gap(
    counter_store: CounterStore,
) -> None:
    assert _read("web_busy") == []
    _window(counter_store, 0, restarts=1)
    assert _read("web_busy") == []


# Every hour


def test_an_hour_adds_up_its_windows(counter_store: CounterStore) -> None:
    _window(
        counter_store,
        0,
        **{
            "result:app:5xx": 1,
            "result:sign_in:5xx": 2,
            "result:sign_in:2xx": 30,
            "time:sign_in:to_400ms": 32,
            "limited:partner": 4,
            "errors:get_my_player": 1,
            "slow:submit_partner_match": 3,
            "slow:made_up": 9,
            "partner:throttled": 4,
            "partner_field:tie": 2,
            "restarts": 1,
        },
    )
    _window(
        counter_store,
        55,
        **{"result:app:5xx": 5, "errors:other": 5, "restarts": 1, "timeouts": 1},
    )

    readings = _read("server_errors")

    assert _values(readings, "server_errors") == {"app": 6, "sign_in": 2}
    assert _values(readings, "sign_in_times") == {"to_400ms": 32}
    assert _values(readings, "rate_limited_answers") == {"partner": 4}
    assert _values(readings, "operation_errors") == {"get_my_player": 1, "other": 5}
    assert _values(readings, "operation_slow") == {"submit_partner_match": 3}
    assert _values(readings, "partner_errors") == {"throttled": 4}
    assert _values(readings, "partner_field_errors") == {"tie": 2}
    assert _values(readings, "web_restarts") == {"restarts": 2, "timeouts": 1}


def test_an_hour_without_a_key_is_a_gap_and_a_quiet_one_is_zero(
    counter_store: CounterStore,
) -> None:
    assert _read("server_errors") == []
    _window(counter_store, 20, looks=600)
    assert Reading("server_errors", 0, "app") in _read("server_errors")


# Who may see what (OD32)


def test_od32_all_staff_see_only_the_errors_of_the_sign_in_area(
    counter_store: CounterStore,
) -> None:
    """Every number that all staff may see is the same with and without
    sign-ins, but for the server errors of that area."""

    def readings() -> set[Reading]:
        return {
            reading
            for name in ("request_times", "server_errors")
            for reading in _read(name)
            if registry.get_metric(reading.metric).seen_by == ALL_STAFF
        }

    _window(counter_store, 0, looks=600, up__0=2, **{"result:app:2xx": 7})
    without = readings()
    sign_ins = {
        f"{word}:sign_in:{name}": 13
        for word, names in {
            "result": ("2xx", "3xx", "4xx", "5xx"),
            "time": ("to_50ms", "to_400ms", "over_25000ms"),
        }.items()
        for name in names
    }
    _window(counter_store, 0, looks=600, up__0=2, **{"result:app:2xx": 7, **sign_ins})

    assert readings() - without == {Reading("server_errors", 13, "sign_in")}
    assert registry.get_metric("sign_in_times").seen_by == "accounts.view_user"
    # A limit's name (#976), not the area.
    limit = "change_sign_in_method"
    for metric in registry.metrics():
        named = [
            label for label in metric.labels if "sign_in" in label and label != limit
        ]
        assert not named or metric.name == "server_errors"


def test_od5_an_operation_is_a_label_of_the_two_rankings_only() -> None:
    names = set(OPERATION_IDS)
    # Its labels are the names of limits, and a few limits are named after the
    # one operation they are for. It counts refusals, not requests (#816).
    limits = "security_rate_limited_by_reason"

    assert {
        m.name for m in registry.metrics() if names & set(m.labels) and m.name != limits
    } == {
        "operation_errors",
        "operation_slow",
    }


@pytest.mark.django_db
def test_the_task_stores_each_finished_step(counter_store: CounterStore) -> None:
    for minutes in range(0, 60, 5):
        _window(counter_store, minutes, looks=600, **{"result:app:2xx": 7})

    take_samples(ELEVEN + timedelta(hours=1, minutes=3))

    for name in FIVE_MINUTE_METRICS:
        stored = Sample.objects.filter(metric=name).values_list("at", flat=True)
        assert stored.distinct().count() == 12, name
    errors = Sample.objects.filter(metric="server_errors")
    assert {row.at for row in errors} == {ELEVEN}
