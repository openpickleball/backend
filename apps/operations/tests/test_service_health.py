"""The Services tab: whether the outside services OPEN uses are working (#820,
ADR 0165, OD21, OD23, OD30 to OD32). Made-up data only."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts import breached
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import ChartKind, Status, Unit
from apps.operations import collectors, registry, service_health
from apps.operations.dashboard import Finding, Runbook, View, draw_charts
from apps.operations.models import Sample
from apps.operations.registry import Cadence
from apps.operations.services import TimeRange, take_samples
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import FRAGMENT, REFRESH, page_url
from apps.outbound_http import client as outbound
from config import counters, operations, response_times, service_calls
from config.celery import HEARTBEAT_CACHE_KEY
from config.service_calls import Result, Service
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
ELEVEN = datetime(2026, 3, 9, 11, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
RUNBOOK_URL = "https://code.example.org/runbook.md"
CHARTED = ["email", "pictures", "push", "status_checks"]
TITLES = {
    Service.EMAIL: "Email (Resend)",
    Service.PICTURES: "Pictures (DigitalOcean Spaces)",
    Service.PASSWORDS: "Breached password check (Have I Been Pwned)",
    Service.PUSH: "Push notifications",
    Service.STATUS_CHECKS: "Status checks (GitHub)",
}


class _World:
    """Which services are on, and calls at made-up times."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.on = set(Service)
        self.now = NOW.timestamp()
        monkeypatch.setattr(service_calls, "is_on", lambda service: service in self.on)
        monkeypatch.setattr(service_calls, "_time", lambda: self.now)

    def call(
        self,
        service: Service,
        result: Result = Result.SUCCESS,
        *,
        ago: timedelta = MINUTE,
        times: int = 1,
        took: float = 0.3,
    ) -> None:
        self.now = (NOW - ago).timestamp()
        for _ in range(times):
            service_calls.record(service, result, took)


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    monkeypatch.setattr(operations, "broker_queue_sizes", dict)
    cache.set(HEARTBEAT_CACHE_KEY, NOW - 3 * MINUTE)
    return _World(monkeypatch)


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True, mfa=True)
    return account


def _tiles(staff: User) -> dict[Service, service_health.ServiceTile]:
    tiles = service_health.services_now(View(staff, TimeRange.DAY))["tiles"]
    assert [tile.title for tile in tiles] == list(TITLES.values())
    return dict(zip(Service, tiles, strict=True))


def _find(staff: User) -> Finding:
    [tab] = [tab for tab in TABS if tab.slug == "services"]
    found = tab.find(View(staff, TimeRange.DAY))
    assert found is not None
    return found


# The status of one service


@pytest.mark.parametrize("service", [Service.EMAIL, Service.PICTURES, Service.PUSH])
@pytest.mark.parametrize(
    ("failures", "status"),
    [
        (0, Status.OK),
        (1, Status.WARNING),
        (2, Status.WARNING),
        (3, Status.PROBLEM),
        (40, Status.PROBLEM),
    ],
)
def test_a_service_that_players_notice_becomes_a_problem(
    world: _World, staff: User, service: Service, failures: int, status: Status
) -> None:
    world.call(service, ago=2 * HOUR)
    world.call(service, Result.TIMEOUT, times=failures)

    tile = _tiles(staff)[service]

    assert (tile.status, tile.word) == (status, status.word)
    assert tile.last_success == "2026-03-09 10:02 UTC (2\xa0hours ago)"
    assert tile.last_result == ("No answer in time" if failures else "")


def test_a_failure_of_the_status_checks_is_never_a_problem(
    world: _World, staff: User
) -> None:
    world.call(Service.STATUS_CHECKS, Result.RATE_LIMITED, times=9)

    tile = _tiles(staff)[Service.STATUS_CHECKS]

    assert tile.status is Status.WARNING
    assert tile.last_success == "none in the last 30 days"
    assert tile.last_result == "Rate limited"


@pytest.mark.parametrize("failed", [False, True])
def test_a_service_without_recent_calls_is_neither_ok_nor_failing(
    world: _World, staff: User, failed: bool
) -> None:
    result = Result.TIMEOUT if failed else Result.SUCCESS
    world.call(Service.EMAIL, result, ago=DAY + MINUTE, times=5)
    world.call(Service.PUSH, ago=DAY - MINUTE)

    tiles = _tiles(staff)

    for service in (Service.EMAIL, Service.PICTURES):
        assert tiles[service].status is Status.QUIET
        assert tiles[service].word == "No recent calls"
        assert tiles[service].last_result == ""
    assert tiles[Service.PUSH].status is Status.OK


def test_a_service_that_is_off_says_so(world: _World, staff: User) -> None:
    world.call(Service.PUSH, Result.TIMEOUT, times=5)
    world.on.remove(Service.PUSH)

    tile = _tiles(staff)[Service.PUSH]

    assert (tile.status, tile.word) == (Status.OFF, "Off")
    assert tile.last_result == ""


@pytest.mark.parametrize("blocked", Service)
def test_a_blocked_service_changes_only_its_own_tile(
    world: _World, staff: User, blocked: Service
) -> None:
    for service in Service:
        world.call(service, ago=HOUR)
    before = _tiles(staff)

    world.call(blocked, Result.NO_CONNECTION)
    after = _tiles(staff)

    assert [one for one in Service if after[one] != before[one]] == [blocked]


# The breached password check (OD32)


@pytest.mark.parametrize(
    ("ago", "failures", "word", "status"),
    [
        (MINUTE, 0, "Working", Status.OK),
        (MINUTE, 1, "Failing", Status.WARNING),
        (MINUTE, 30, "Failing", Status.WARNING),
        (7 * DAY, 0, "Working", Status.OK),
        (9 * DAY, 0, "No calls in the past 7 days", Status.QUIET),
        (9 * DAY, 3, "No calls in the past 7 days", Status.QUIET),
    ],
)
def test_od32_the_password_check_shows_one_of_three_states(
    world: _World,
    staff: User,
    ago: timedelta,
    failures: int,
    word: str,
    status: Status,
) -> None:
    world.call(Service.PASSWORDS, ago=ago)
    world.call(Service.PASSWORDS, Result.TIMEOUT, ago=ago, times=failures)

    tile = _tiles(staff)[Service.PASSWORDS]

    assert (tile.word, tile.status) == (word, status)
    assert (tile.last_success, tile.last_result) == ("", "")


def test_od32_the_page_is_the_same_after_one_failure_as_after_three(
    world: _World, staff: User
) -> None:
    world.call(Service.PASSWORDS, Result.TIMEOUT)
    once = (_tiles(staff)[Service.PASSWORDS], _find(staff))
    world.call(Service.PASSWORDS, Result.REFUSED, times=2)

    assert (_tiles(staff)[Service.PASSWORDS], _find(staff)) == once


def test_od32_the_password_check_has_no_metric_and_no_chart() -> None:
    [tab] = [tab for tab in TABS if tab.slug == "services"]
    names = [
        *(metric.name for metric in registry.metrics()),
        *(chart.metric for chart in tab.charts),
        *(chart.id for chart in tab.charts),
    ]
    assert not [name for name in names if "password" in name or "breach" in name]


# The tab's status


def _all_work(world: _World) -> None:
    for service in Service:
        world.call(service)


def test_the_tab_names_each_failing_service_the_worst_first(
    world: _World, staff: User
) -> None:
    _all_work(world)
    world.call(Service.EMAIL, Result.TIMEOUT)
    world.call(Service.PUSH, Result.TIMEOUT, times=3)

    assert _find(staff) == Finding(
        Status.PROBLEM,
        "Failing: Push notifications, Email (Resend).",
        Runbook.OUTSIDE_SERVICE,
    )


def test_one_failure_is_a_warning(world: _World, staff: User) -> None:
    _all_work(world)
    world.call(Service.PASSWORDS, Result.TIMEOUT)

    found = _find(staff)

    assert found.status is Status.WARNING
    assert found.reason == f"Failing: {TITLES[Service.PASSWORDS]}."
    assert found.runbook == Runbook.OUTSIDE_SERVICE


def test_the_tab_counts_the_services_when_none_fails(
    world: _World, staff: User
) -> None:
    _all_work(world)
    assert _find(staff) == Finding(Status.OK, "5 working.")

    world.on.remove(Service.PICTURES)
    world.call(Service.EMAIL, ago=2 * DAY)

    assert _find(staff) == Finding(
        Status.OK, "3 working, 1 off, 1 with no recent calls."
    )


def test_nothing_called_is_not_ok(world: _World, staff: User) -> None:
    world.on.remove(Service.PUSH)

    assert _find(staff) == Finding(Status.QUIET, "1 off, 4 with no recent calls.")


def test_all_off_is_off(world: _World, staff: User) -> None:
    world.on.clear()

    assert _find(staff) == Finding(Status.OFF, "5 off.")


# When Valkey does not answer


def test_the_tab_is_unavailable_when_the_state_cannot_be_read(
    world: _World, staff: User, counter_store: CounterStore
) -> None:
    counter_store.error = ConnectionError("made up")
    [tab] = [tab for tab in TABS if tab.slug == "services"]
    view = View(staff, TimeRange.DAY)

    found = tab.find(view)
    [section] = tab.read_sections(view)

    assert found is not None
    assert found.status is Status.UNAVAILABLE
    assert not section.available
    assert counter_store.calls == 1


def test_a_cache_that_does_not_answer_is_not_waited_for_twice(
    staff: User, counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down() -> Any:
        raise ConnectionError("made up")

    monkeypatch.setattr(operations, "_read_heartbeat", down)

    assert _find(staff).status is Status.UNAVAILABLE
    assert counter_store.calls == 0


# The page


def _html(client: Client, staff: User, settings: Any) -> str:
    settings.OPERATIONS_RUNBOOK_URL = RUNBOOK_URL
    client.force_login(staff)
    return client.get(page_url("services")).content.decode()


def test_the_page_says_what_people_notice_and_links_to_each_status_page(
    client: Client, staff: User, settings: Any, world: _World
) -> None:
    _all_work(world)

    html = _html(client, staff, settings)

    for service in Service:
        found = re.search(
            rf'<div class="[^"]*" id="service-{service.replace("_", "-")}".*?</div>',
            html,
            re.DOTALL,
        )
        assert found
        tile = found.group(0)
        assert TITLES[service] in tile
        assert "When it is down:" in tile
        [link] = re.findall(r"<a [^>]*>", tile)
        assert 'target="_blank" rel="noopener noreferrer"' in link
        assert {
            Service.EMAIL: "https://resend-status.com/",
            Service.PICTURES: "https://status.digitalocean.com/",
            Service.PASSWORDS: "https://status.haveibeenpwned.com/",
            Service.PUSH: f"{RUNBOOK_URL}#an-outside-service-is-failing",
            Service.STATUS_CHECKS: "https://www.githubstatus.com/",
        }[service] in link


def test_push_has_no_link_without_a_runbook(
    client: Client, staff: User, settings: Any
) -> None:
    client.force_login(staff)
    settings.OPERATIONS_RUNBOOK_URL = ""

    html = client.get(page_url("services")).content.decode()

    assert "Status of Resend" in html
    assert "Status of the push services" not in html


def test_the_page_names_no_maker_of_a_browser(
    client: Client, staff: User, settings: Any, world: _World
) -> None:
    for result in Result:
        world.call(Service.PUSH, result)

    html = _html(client, staff, settings).lower()

    for name in ("google", "firebase", "mozilla", "firefox", "apple", "microsoft"):
        assert name not in html
    assert "windows" not in html


@pytest.mark.parametrize("time_range", TimeRange)
def test_od31_opening_the_tab_calls_no_service(
    client: Client,
    staff: User,
    monkeypatch: pytest.MonkeyPatch,
    time_range: TimeRange,
) -> None:
    called: list[str] = []

    def seam(name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> None:
            called.append(name)
            raise AssertionError(name)

        return call

    monkeypatch.setattr("requests.Session.request", seam("email"))
    monkeypatch.setattr("apps.players.pictures.picture_storage", seam("pictures"))
    monkeypatch.setattr(breached, "fetch_range", seam("passwords"))
    monkeypatch.setattr("apps.notifications.push._post", seam("push"))
    monkeypatch.setattr("config.status_page_alert._get", seam("status checks"))
    monkeypatch.setattr(outbound, "request", seam("outbound"))
    client.force_login(staff)

    for headers in ({}, FRAGMENT, REFRESH):
        response = client.get(page_url("services", time_range), headers=headers)
        assert response.status_code == 200
    assert client.get(reverse("admin:operations")).status_code == 200

    assert called == []


# The stored counts


def _read(start: datetime) -> dict[tuple[str, str], float]:
    return {
        (one.metric, one.label): one.value
        for one in collectors.read_service_calls(start)
    }


def test_an_hour_adds_up_the_calls_of_each_service(world: _World) -> None:
    world.call(Service.EMAIL, ago=NOW - ELEVEN, took=0.03)
    world.call(Service.EMAIL, ago=NOW - ELEVEN - 50 * MINUTE, took=0.04)
    world.call(Service.EMAIL, Result.TIMEOUT, ago=NOW - ELEVEN - 50 * MINUTE)
    world.call(Service.PUSH, Result.REFUSED, ago=NOW - ELEVEN, took=30)
    # The next hour, and the one before.
    world.call(Service.EMAIL, ago=MINUTE)
    world.call(Service.EMAIL, ago=NOW - ELEVEN + MINUTE)

    found = _read(ELEVEN)

    assert {series: value for series, value in found.items() if value} == {
        ("email_calls", "success"): 2,
        ("email_calls", "timeout"): 1,
        ("email_call_times", "to_50ms"): 2,
        ("push_calls", "refused"): 1,
        ("push_call_times", "over_25000ms"): 1,
    }
    assert len(found) == 4 * (len(Result) + len(response_times.LABELS)) == 68


@pytest.mark.parametrize("kind", ["worker", "services"])
def test_od23_an_hour_is_known_when_anything_was_counted_in_it(
    counter_store: CounterStore, kind: Any
) -> None:
    assert _read(ELEVEN) == {}

    key = counters.window_key(kind, (ELEVEN + 20 * MINUTE).timestamp())
    counter_store.hashes[key] = {"ticks": "1"}

    found = _read(ELEVEN)
    assert len(found) == 68
    assert set(found.values()) == {0}


def test_one_read_serves_every_service(counter_store: CounterStore) -> None:
    _read(ELEVEN)

    assert counter_store.calls == 1


def test_the_counts_are_stored_each_hour_and_all_staff_see_them() -> None:
    metrics = [
        metric
        for metric in registry.metrics()
        if metric.name.endswith(("_calls", "_call_times"))
    ]
    assert [metric.name for metric in metrics] == [
        name for one in CHARTED for name in (f"{one}_calls", f"{one}_call_times")
    ]
    assert {(m.cadence, m.seen_by, m.finished, m.ranking) for m in metrics} == {
        (Cadence.HOUR, registry.ALL_STAFF, True, False)
    }


# The charts


def _charts(staff: User) -> dict[str, Any]:
    [tab] = [tab for tab in TABS if tab.slug == "services"]
    return {
        chart.id: chart for chart in draw_charts(tab.charts, View(staff, TimeRange.DAY))
    }


def test_the_charts_show_results_and_response_times(world: _World, staff: User) -> None:
    world.call(Service.EMAIL, ago=NOW - ELEVEN, times=10, took=0.15)
    world.call(Service.EMAIL, Result.RATE_LIMITED, ago=NOW - ELEVEN, took=0.15)
    take_samples(NOW)

    charts = _charts(staff)

    assert list(charts) == [
        f"{one.replace('_', '-')}-{kind}"
        for one in CHARTED
        for kind in ("results", "times")
    ]
    results = charts["email-results"]
    assert (results.kind, results.unit) == (ChartKind.STACKED_BARS, Unit.COUNT)
    assert [series.label for series in results.series] == [
        "Success",
        "Refused by the service",
        "Rate limited",
        "Server error",
        "No answer in time",
        "Could not connect",
    ]
    last = {s.label: s.points[-1].value for s in results.series}
    assert (last["Success"], last["Rate limited"], last["Server error"]) == (10, 1, 0)

    times = charts["email-times"]
    assert (times.kind, times.unit) == (ChartKind.LINE, Unit.SECONDS)
    assert times.y_label == "Response time"
    assert [series.label for series in times.series] == ["about p50", "about p95"]
    assert [s.points[-1].value for s in times.series] == pytest.approx([0.15, 0.195])
    # Hours without a call have no response time.
    assert not charts["push-times"].has_plot
    assert charts["push-results"].has_plot


def test_od30_the_percentiles_come_from_the_ranges_of_the_whole_step(
    staff: User,
) -> None:
    """Four hours make one step of 30 days, and their percentiles would not
    add up to this."""
    [tab] = [tab for tab in TABS if tab.slug == "services"]
    [chart] = [chart for chart in tab.charts if chart.id == "push-times"]
    for hours, label, count in ((3, "to_50ms", 99), (2, "to_3000ms", 1)):
        for one in response_times.LABELS:
            Sample.objects.create(
                metric="push_call_times",
                label=one,
                at=datetime(2026, 3, 9, 11, tzinfo=UTC) - hours * HOUR,
                value=count if one == label else 0,
            )

    [drawn] = draw_charts([chart], View(staff, TimeRange.MONTH))

    values = [
        [point.value for point in series.points if point.value is not None]
        for series in drawn.series
    ]
    assert values == [[pytest.approx(0.05 * 50 / 99)], [pytest.approx(0.05 * 95 / 99)]]


def test_a_chart_that_cannot_be_read_keeps_its_unit(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any) -> Any:
        raise RuntimeError

    monkeypatch.setattr("apps.operations.services.read_series", fail)

    charts = _charts(staff)

    assert charts["email-times"].unit == Unit.SECONDS
    assert charts["email-results"].unit == Unit.COUNT
    assert not charts["email-times"].available
