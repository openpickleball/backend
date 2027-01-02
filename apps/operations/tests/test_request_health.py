"""The Requests tab: how much the web does, what fails, and what is slow (#808,
ADR 0165, OD5, OD21, OD23, OD30, OD32). Made-up data only."""

import json
import re
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import ChartKind, Status, TimeChart, Unit
from apps.operations import registry, request_health
from apps.operations.collectors import COUNTED_AREAS
from apps.operations.dashboard import Finding, Runbook, View, draw_charts
from apps.operations.models import Sample
from apps.operations.registry import ALL_STAFF
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import page_url
from config import operations
from config.celery import HEARTBEAT_CACHE_KEY
from config.request_labels import OPERATION_IDS
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
NOON = datetime(2026, 3, 9, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
WEB = Runbook.WEB_SERVER


@pytest.fixture(autouse=True)
def _world(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    monkeypatch.setattr(operations, "broker_queue_sizes", dict)
    cache.set(HEARTBEAT_CACHE_KEY, NOW - 3 * MINUTE)


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True, mfa=True)
    return account


def _count(store: CounterStore, ago: int = 0, **counts: int) -> None:
    """What the web counted in the 5 minutes that began this many minutes
    before noon."""
    at = int((NOON - ago * MINUTE).timestamp())
    store.hashes[f"open-counters:web:{at}"] = {
        name: str(count) for name, count in counts.items()
    }


def _view(staff: User, time_range: TimeRange = TimeRange.DAY) -> View:
    return View(staff, time_range)


def _find(staff: User) -> Finding:
    [tab] = [tab for tab in TABS if tab.slug == "requests"]
    found = tab.find(_view(staff))
    assert found is not None
    return found


def _requests(ok: int = 0, failed: int = 0, **more: int) -> dict[str, int]:
    return {
        "looks": 600,
        "up:0": 2,
        "result:app:2xx": ok,
        "result:partner:5xx": failed,
        **more,
    }


# The status of the tab


@pytest.mark.parametrize(
    ("ok", "failed", "status"),
    [
        (100, 0, Status.OK),
        (0, 2, Status.OK),
        (0, 3, Status.WARNING),
        (0, 4, Status.WARNING),
        (0, 5, Status.PROBLEM),
        (297, 3, Status.WARNING),
        (298, 3, Status.OK),
        (95, 5, Status.PROBLEM),
        (96, 5, Status.WARNING),
        (10_000, 99, Status.OK),
    ],
)
def test_the_share_of_server_errors(
    staff: User, counter_store: CounterStore, ok: int, failed: int, status: Status
) -> None:
    _count(counter_store, **_requests(ok, failed))

    found = _find(staff)

    assert found.status is status
    assert (found.runbook == WEB) is (status is not Status.OK)


@pytest.mark.parametrize(
    ("errors", "status"),
    [(2, Status.OK), (3, Status.WARNING), (9, Status.WARNING), (10, Status.PROBLEM)],
)
def test_od32_the_sign_in_area_is_judged_by_the_number_of_its_errors(
    staff: User, counter_store: CounterStore, errors: int, status: Status
) -> None:
    seen = set()
    for others in (0, 5000):
        more = {"result:sign_in:5xx": errors, "result:sign_in:2xx": others}
        _count(counter_store, **_requests(1000, **more))
        seen.add(_find(staff))

    [found] = seen
    assert found.status is status
    assert str(errors) in found.reason


@pytest.mark.parametrize(
    ("busy", "status"),
    [
        (0, Status.OK),
        (479, Status.OK),
        (480, Status.WARNING),
        (539, Status.WARNING),
        (540, Status.PROBLEM),
        (600, Status.PROBLEM),
    ],
)
def test_a_web_server_that_is_almost_full(
    staff: User, counter_store: CounterStore, busy: int, status: Status
) -> None:
    _count(counter_store, **_requests(10, busy=busy))

    assert _find(staff).status is status


def test_every_process_held_shows_as_full(
    staff: User, counter_store: CounterStore
) -> None:
    held = {f"on:{second}": 2 for second in range(300)}
    for ago in (0, 5, 10, 15):
        _count(counter_store, ago, **_requests(busy=600, **held))

    assert _find(staff) == Finding(
        Status.PROBLEM, "The web processes are 100% busy.", WEB
    )
    facts = _facts(staff)
    assert facts["How busy the web is"] == "100%"
    assert facts["Most requests at once"] == "2, with 2 web processes"


def test_a_timeout_is_a_warning(staff: User, counter_store: CounterStore) -> None:
    _count(counter_store, 15, **_requests(10, timeouts=1))
    assert _find(staff) == Finding(
        Status.WARNING, "Requests that ran over the time limit: 1.", WEB
    )

    _count(counter_store, 15)
    _count(counter_store, **_requests(10))
    _count(counter_store, 20, **_requests(10, timeouts=1))
    assert _find(staff).status is Status.OK


def test_the_worst_things_are_named_together(
    staff: User, counter_store: CounterStore
) -> None:
    _count(counter_store, **_requests(5, 5, busy=570, timeouts=3))

    assert _find(staff) == Finding(
        Status.PROBLEM,
        "5 of 10 requests outside sign-in ended in a server error. "
        "The web processes are 95% busy.",
        WEB,
    )


def test_a_web_that_counts_nothing_is_a_warning(
    staff: User, counter_store: CounterStore
) -> None:
    _count(counter_store, 20, **_requests(10))

    found = _find(staff)

    assert found.status is Status.WARNING
    assert found.runbook == WEB
    assert "counted nothing" in found.reason
    assert _facts(staff)["How busy the web is"] == "not known"


# The numbers of now


def _facts(staff: User) -> dict[str, str]:
    [tab] = [tab for tab in TABS if tab.slug == "requests"]
    return {row.title: row.value.text for row in tab.read_facts(_view(staff))}


def test_the_facts_are_those_of_the_past_15_minutes(
    staff: User, counter_store: CounterStore
) -> None:
    _count(
        counter_store,
        0,
        **_requests(98, 1, **{"busy": 60, "on:3": 1, "result:sign_in:5xx": 4}),
    )
    _count(counter_store, 15, **_requests(100, 1, **{"busy": 180, "on:9": 2}))
    _count(counter_store, 20, **_requests(5, 500, busy=600))

    assert _facts(staff) == {
        "Server errors": "2 of 200 requests outside sign-in (1%), "
        "and 4 in the sign-in area",
        "How busy the web is": "20%",
        "Most requests at once": "2, with 2 web processes",
    }


def test_a_page_asks_valkey_once(staff: User, counter_store: CounterStore) -> None:
    _count(counter_store, **_requests(10))
    [tab] = [tab for tab in TABS if tab.slug == "requests"]
    view = _view(staff)

    tab.find(view)
    tab.read_facts(view)
    tab.read_sections(view)

    assert counter_store.calls == 1


def test_a_cache_that_does_not_answer_is_not_waited_for_twice(
    staff: User, counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down() -> Any:
        raise ConnectionError("made up")

    monkeypatch.setattr(operations, "_read_heartbeat", down)

    assert _find(staff).status is Status.UNAVAILABLE
    assert set(_facts(staff).values()) == {"unavailable"}
    assert counter_store.calls == 0


# The charts


def _store(metric: str, label: str, value: float, at: datetime) -> None:
    Sample.objects.create(metric=metric, label=label, at=at, value=value)


def _store_all(metric: str, at: datetime, **values: float) -> None:
    """One sample for each label, as the task stores them."""
    for label in registry.get_metric(metric).labels:
        _store(metric, label, values.get(label, 0), at)


def _drawn(staff: User, chart_id: str, time_range: TimeRange) -> TimeChart:
    [chart] = [one for one in request_health.CHARTS if one.id == chart_id]
    [drawn] = draw_charts([chart], _view(staff, time_range))
    return drawn


def _last(chart: TimeChart, at: datetime) -> dict[str, float | None]:
    return {
        one.label: point.value
        for one in chart.series
        for point in one.points
        if point.at == at
    }


FIVE_AGO = NOON - 5 * MINUTE


@pytest.mark.parametrize("time_range", [TimeRange.DAY, TimeRange.WEEK, TimeRange.MONTH])
def test_requests_for_each_minute_also_in_a_step_that_is_not_over(
    staff: User, time_range: TimeRange
) -> None:
    """11:30 to 12:00 is a part of an hour and of 4 hours."""
    for n in range(6):
        at = FIVE_AGO - n * 5 * MINUTE
        for label, value in {"2xx": 45, "3xx": 0, "4xx": 0, "5xx": 5}.items():
            _store("requests_by_result", label, value, at)
    step = {
        TimeRange.DAY: FIVE_AGO,
        TimeRange.WEEK: NOON - HOUR,
        TimeRange.MONTH: NOON - 4 * HOUR,
    }[time_range]

    chart = _drawn(staff, "requests-per-minute", time_range)
    errors = _drawn(staff, "error-rate", time_range)

    assert chart.kind is ChartKind.STACKED_BARS
    assert _last(chart, step) == {
        "Success (2xx)": 9,
        "Redirect (3xx)": 0,
        "Refused (4xx)": 0,
        "Server error (5xx)": 1,
    }
    assert errors.unit is Unit.PERCENT
    assert _last(errors, step) == {"Server errors": 10}


def test_od21_no_requests_have_no_error_rate(staff: User) -> None:
    for label in ("2xx", "3xx", "4xx", "5xx"):
        _store("requests_by_result", label, 0, FIVE_AGO)

    chart = _drawn(staff, "error-rate", TimeRange.DAY)

    assert _last(chart, FIVE_AGO) == {"Server errors": None}
    assert not chart.has_plot


def test_od30_the_percentiles_of_each_area(staff: User) -> None:
    counts = {"app.to_50ms": 10, "app.to_800ms": 10, "admin.to_200ms": 10}
    _store_all("request_times", FIVE_AGO, **counts)

    half = _drawn(staff, "response-time-p50", TimeRange.DAY)
    most = _drawn(staff, "response-time-p95", TimeRange.DAY)

    assert half.title == "Response time by area: about p50"
    assert _last(half, FIVE_AGO) == {
        "App API": pytest.approx(0.05),
        "Partner API": None,
        "Public": None,
        "Admin": pytest.approx(0.15),
        "Other": None,
    }
    assert _last(most, FIVE_AGO)["App API"] == pytest.approx(0.76)


def test_od32_the_sign_in_times_are_the_ends_of_their_ranges(staff: User) -> None:
    """A value inside a range would tell how many requests are in it."""
    [chart] = [c for c in request_health.CHARTS if c.id == "sign-in-response-time"]
    assert chart.line_seen_by(chart.metric) == ALL_STAFF
    seen = set()
    for few in (1, 2, 3, 40):
        Sample.objects.all().delete()
        _store_all("sign_in_times", NOON - HOUR, to_200ms=10 * few, to_800ms=few)
        drawn = _drawn(staff, "sign-in-response-time", TimeRange.DAY)
        seen.add(json.dumps([drawn.payload(), drawn.summary]))
        assert _last(drawn, NOON - HOUR) == {"p50 at most": 0.2, "p95 at most": 0.8}

    assert len(seen) == 1


def test_each_other_chart_shows_its_metric(staff: User) -> None:
    hour = NOON - HOUR
    for area, value in {"app": 1, "sign_in": 2}.items():
        _store("server_errors", area, value, hour)
    _store("rate_limited_answers", "partner", 3, hour)
    _store("web_busy", "", 85, FIVE_AGO)
    _store("web_at_once", "requests", 2, FIVE_AGO)
    _store("web_restarts", "timeouts", 4, hour)

    errors = _last(_drawn(staff, "server-errors-by-area", TimeRange.DAY), hour)
    assert (errors["App API"], errors["Sign-in"]) == (1, 2)
    limited = _last(_drawn(staff, "rate-limited-by-area", TimeRange.DAY), hour)
    assert limited["Partner API"] == 3
    assert "Sign-in" not in limited
    busy = _drawn(staff, "web-busy", TimeRange.DAY)
    assert busy.threshold is not None
    assert busy.threshold.value == 80
    assert _last(busy, FIVE_AGO) == {"Web": 85}
    at_once = _last(_drawn(staff, "web-at-once", TimeRange.DAY), FIVE_AGO)
    assert at_once == {"requests": 2, "processes": None}
    restarts = _last(_drawn(staff, "web-restarts", TimeRange.DAY), hour)
    assert restarts == {"restarts": None, "timeouts": 4}


# The rankings


def _section(staff: User, title: str, time_range: TimeRange = TimeRange.DAY) -> Any:
    [tab] = [tab for tab in TABS if tab.slug == "requests"]
    [section] = [one for one in tab.sections if one.title == title]
    return section.build(_view(staff, time_range))


def _ranked(chart: Any) -> dict[str, float]:
    return {row.label: row.value for row in chart.ranked}


def test_the_operations_with_the_most_errors_and_slow_requests(
    staff: User, counter_store: CounterStore
) -> None:
    for number in range(12):
        name = ["get_player", "list_event_matches", "other"][number % 3]
        _store("operation_errors", name, 1, NOON - (number + 2) * HOUR)
    _store("operation_slow", "get_player", 7, NOON - 2 * HOUR)
    # The hours without a sample come from the counters, the newest too.
    _count(counter_store, 0, looks=1, **{"errors:get_player": 5, "slow:other": 1})
    _count(counter_store, 60, looks=1, **{"errors:list_event_matches": 3})

    found = _section(staff, "Failing and slow operations")

    assert _ranked(found["errors"]) == {
        "get_player": 9,
        "list_event_matches": 7,
        "other": 4,
    }
    assert _ranked(found["slow"]) == {"get_player": 7, "other": 1}
    assert not found["newest_missing"]


def test_an_hour_that_is_stored_is_not_added_twice(
    staff: User, counter_store: CounterStore
) -> None:
    _store("server_errors", "app", 3, NOON - HOUR)
    _store("operation_errors", "get_player", 3, NOON - HOUR)
    _count(counter_store, 30, looks=1, **{"errors:get_player": 3})

    found = _section(staff, "Failing and slow operations")

    assert _ranked(found["errors"]) == {"get_player": 3}


def test_a_ranking_shows_ten(staff: User) -> None:
    for number, name in enumerate(OPERATION_IDS[:15], start=1):
        _store("operation_slow", name, number, NOON - 2 * HOUR)

    found = _section(staff, "Failing and slow operations")

    assert sorted(_ranked(found["slow"]).values()) == list(range(6, 16))


def test_a_year_has_whole_days_only(staff: User, counter_store: CounterStore) -> None:
    _count(counter_store, 0, looks=1, **{"errors:get_player": 5})

    found = _section(staff, "Failing and slow operations", TimeRange.YEAR)

    assert _ranked(found["errors"]) == {}
    assert found["whole_days"]


def test_the_refused_partner_requests_by_code(
    staff: User, counter_store: CounterStore
) -> None:
    _store("partner_errors", "throttled", 1200, NOON - 2 * HOUR)
    _store("partner_field_errors", "tie", 2, NOON - 2 * HOUR)
    _count(counter_store, 0, looks=1, **{"partner:other": 4, "partner_field:tie": 1})

    found = _section(staff, "Refused partner requests")

    assert found["codes"] == [("throttled", "1,200"), ("other", "4")]
    assert found["field_codes"] == [("tie", "3")]


def test_counters_that_cannot_be_read_leave_the_stored_numbers(
    staff: User, counter_store: CounterStore
) -> None:
    _store("partner_errors", "throttled", 2, NOON - 2 * HOUR)
    counter_store.error = ConnectionError("made up")

    found = _section(staff, "Refused partner requests")

    assert found["codes"] == [("throttled", "2")]
    assert found["newest_missing"]


# The page


def test_the_page_says_what_it_leaves_out_and_estimates(
    client: Client, staff: User, counter_store: CounterStore
) -> None:
    _count(counter_store, **_requests(10))
    client.force_login(staff)

    html = client.get(page_url("requests")).content.decode()

    assert "leave out the sign-in area" in html
    assert "estimates" in html
    assert "Sign-in is not counted here" in html


def test_it_is_the_first_tab_and_its_requests_are_on_the_overview(
    client: Client, staff: User
) -> None:
    client.force_login(staff)

    html = client.get(page_url()).content.decode()

    assert TABS[0].slug == "requests"
    assert 'id="tile-requests"' in html
    assert 'id="requests-per-minute"' in html


# Numbers that are in no other text of the page.
SIGN_INS = {"2xx": 7411, "3xx": 7412, "4xx": 7413}
SIGN_IN_TIMES = {"to_100ms": 7421, "to_800ms": 1423}


@pytest.mark.parametrize("time_range", TimeRange)
def test_od32_no_page_tells_staff_how_many_sign_ins_there_were(
    client: Client, staff: User, counter_store: CounterStore, time_range: TimeRange
) -> None:
    """The page is the same with other numbers of sign-ins."""

    def html(factor: int) -> str:
        Sample.objects.all().delete()
        for ago in (0, 60, 120):
            _count(
                counter_store,
                ago,
                **_requests(10, 1, **{"result:sign_in:5xx": 2}),
                **{
                    f"result:sign_in:{result}": factor * count
                    for result, count in SIGN_INS.items()
                },
                **{
                    f"time:sign_in:{label}": factor * count
                    for label, count in SIGN_IN_TIMES.items()
                },
            )
        times = {name: factor * count for name, count in SIGN_IN_TIMES.items()}
        for hours in (2, 30):
            _store_all("sign_in_times", NOON - hours * HOUR, **times)
        client.force_login(staff)
        response = client.get(page_url("requests", time_range))
        assert response.status_code == 200
        page: str = unescape(response.content.decode())
        # The nonce and token of each page differ.
        return re.sub(r'(nonce|value|csrf[^=]*)="[^"]*"', "", page)

    once = html(1)

    assert 'id="sign-in-response-time"' in once
    assert "p95 at most" in once
    assert once == html(3)
    for number in (*SIGN_INS.values(), *SIGN_IN_TIMES.values()):
        for text in (str(number), f"{number:,}"):
            assert not re.search(rf"(?<![\d,]){text}(?!\d)", once)


def test_od32_only_the_sign_in_chart_opens_a_guarded_metric() -> None:
    opened = {
        chart.id
        for tab in TABS
        for chart in tab.charts
        for name in chart.metrics
        # A chart may also guard a metric that is open (#815), which opens nothing.
        if registry.get_metric(name).seen_by
        not in (chart.line_seen_by(name), ALL_STAFF)
    }

    assert opened == {"sign-in-response-time"}
    assert "sign_in" not in COUNTED_AREAS
