"""The machinery of the Operations dashboard (#806, ADR 0165): who sees a
part, and that a failure stays inside its part. Made-up data only."""

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Marker, Status, Threshold
from apps.operations.dashboard import (
    Fact,
    Finding,
    HistoryChart,
    Section,
    Tab,
    Unavailable,
    Value,
    View,
    build_page,
    draw_charts,
    kept_check,
    may_see,
)
from apps.operations.models import DailySample, ReleaseKind, ReleaseMarker, Sample
from apps.operations.registry import ALL_STAFF, SUPERUSERS, Cadence
from apps.operations.services import TimeRange
from apps.operations.tests.registering import make_metric, register
from config import operations

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
VIEW_MATCH = "matches.view_match"
SECRET = "made-up secret text"


@pytest.fixture(autouse=True)
def _clean_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True)
    return account


def _granted(account: User, permission: str) -> User:
    app_label, codename = permission.split(".")
    account.user_permissions.add(
        Permission.objects.get(content_type__app_label=app_label, codename=codename)
    )
    return User.objects.get(pk=account.pk)


def _view(user: "_User", **changes: Any) -> View:
    values: dict[str, Any] = {"time_range": TimeRange.DAY, "now": NOW}
    return View(user, **(values | changes))


def _broken(*args: Any) -> Any:
    raise RuntimeError(SECRET)


def _tab(**changes: Any) -> Tab:
    values: dict[str, Any] = {
        "slug": "made-up",
        "title": "Made up",
        "judge": lambda view: Finding(Status.OK, "Fine."),
    }
    return Tab(**(values | changes))


def _fact(seen_by: str = ALL_STAFF, read: Callable[[View], Value | str] = str) -> Fact:
    return Fact("Made up", seen_by, read)


# Who sees a part


def test_od26_who_may_see(staff: User) -> None:
    superuser: User = UserFactory.create(is_staff=True, is_superuser=True)

    assert may_see(staff, ALL_STAFF)
    assert not may_see(staff, SUPERUSERS)
    assert not may_see(staff, VIEW_MATCH)
    assert may_see(_granted(staff, VIEW_MATCH), VIEW_MATCH)
    for seen_by in (ALL_STAFF, SUPERUSERS, VIEW_MATCH):
        assert may_see(superuser, seen_by)


@pytest.mark.parametrize(
    ("part", "make"),
    [
        ("facts", lambda seen_by: _fact(seen_by)),
        (
            "sections",
            lambda seen_by: Section("Made up", seen_by, "x.html", lambda v: {}),
        ),
    ],
)
def test_od26_a_tab_shows_only_the_parts_a_person_may_see(
    staff: User, part: str, make: Callable[[str], Any]
) -> None:
    hidden, shown = make(VIEW_MATCH), make(ALL_STAFF)

    assert not _tab(**{part: (hidden,)}).visible_to(_view(staff))
    both = _tab(**{part: (hidden, shown)}).for_viewer(_view(staff))
    assert getattr(both, part) == (shown,)
    moderator = _view(_granted(staff, VIEW_MATCH))
    assert _tab(**{part: (hidden,)}).visible_to(moderator)


def test_od26_a_chart_is_seen_by_who_may_see_its_metric(staff: User) -> None:
    register(make_metric("one", seen_by=VIEW_MATCH))
    tab = _tab(charts=(HistoryChart("one", "One", "one", "Things"),))

    assert not tab.visible_to(_view(staff))
    assert tab.visible_to(_view(_granted(staff, VIEW_MATCH)))


VIEW_CLUB = "clubs.view_club"


def _shared_chart(**changes: Any) -> HistoryChart:
    """One chart of two metrics, each with a permission of its own."""
    register(make_metric("one", seen_by=VIEW_MATCH, cadence=Cadence.HOUR))
    register(make_metric("two", seen_by=VIEW_CLUB, cadence=Cadence.HOUR))
    for metric, value in (("one", 3), ("two", 4)):
        at = NOW.replace(minute=0, second=0)
        Sample.objects.create(metric=metric, at=at, value=value)
    values: dict[str, Any] = {"series_label": "First", "also": (("two", "Second"),)}
    return HistoryChart("both", "Both", "one", "Things", **(values | changes))


@pytest.mark.parametrize(
    ("permissions", "lines"),
    [
        ((), None),
        ((VIEW_MATCH,), {"First": 3}),
        ((VIEW_CLUB,), {"Second": 4}),
        ((VIEW_MATCH, VIEW_CLUB), {"First": 3, "Second": 4}),
    ],
)
def test_od26_a_chart_shows_only_the_lines_a_person_may_see(
    staff: User, permissions: tuple[str, ...], lines: dict[str, float] | None
) -> None:
    tab = _tab(charts=(_shared_chart(),))
    for permission in permissions:
        staff = _granted(staff, permission)
    view = _view(staff)

    assert tab.visible_to(view) is (lines is not None)
    with CaptureQueriesContext(connection) as queries:
        drawn = draw_charts(tab.for_viewer(view).charts, view)

    if lines is None:
        assert drawn == []
        return
    [chart] = drawn
    assert {one.label: one.points[-1].value for one in chart.series} == lines
    # What a person may not see is not even read.
    [read] = [q["sql"] for q in queries if "FROM operations_sample" in q["sql"]]
    assert ("one" in read, "two" in read) == ("First" in lines, "Second" in lines)


def test_od26_no_chart_draws_a_line_that_was_not_filtered(staff: User) -> None:
    """Also for a caller that forgot ``for_viewer``."""
    chart = _shared_chart()

    assert draw_charts([chart], _view(staff)) == []


def _ranged(uses_range: bool) -> Section:
    return Section(
        "Made up", ALL_STAFF, "x.html", lambda view: {}, uses_range=uses_range
    )


@pytest.mark.parametrize("uses_range", [True, False])
def test_a_section_can_ask_for_the_time_ranges(staff: User, uses_range: bool) -> None:
    tab = _tab(sections=(_ranged(uses_range),))

    page = build_page(_view(staff), (tab,), "made-up")

    assert bool(page.ranges) is uses_range
    # The overview shows no section.
    assert not build_page(_view(staff), (tab,)).ranges


# A failure stays inside its part


def test_a_failing_fact_is_unavailable_and_logs_no_text(
    staff: User, caplog: pytest.LogCaptureFixture
) -> None:
    tab = _tab(facts=(_fact(read=_broken), Fact("Next", ALL_STAFF, lambda v: "5")))

    with caplog.at_level(logging.WARNING):
        rows = tab.read_facts(_view(staff))

    assert [(row.title, row.value.text) for row in rows] == [
        ("Made up", "unavailable"),
        ("Next", "5"),
    ]
    assert "RuntimeError" in caplog.text
    assert "made_up" in caplog.text
    assert SECRET not in caplog.text


def test_a_failing_section_is_unavailable(staff: User) -> None:
    section = Section("Made up", ALL_STAFF, "x.html", _broken)

    [shown] = _tab(sections=(section,)).read_sections(_view(staff))

    assert (shown.id, shown.available) == ("made-up", False)


def test_a_failing_judge_is_unavailable(
    staff: User, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        finding = _tab(judge=_broken).find(_view(staff))

    assert finding is not None
    assert finding.status is Status.UNAVAILABLE
    assert SECRET not in finding.reason + caplog.text


def test_a_check_runs_once_for_each_page_and_fails_for_every_part(
    staff: User, caplog: pytest.LogCaptureFixture
) -> None:
    calls = []

    def check() -> int:
        calls.append(1)
        raise RuntimeError(SECRET)

    view = _view(staff)
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            with pytest.raises(Unavailable):
                view.need("made_up", check)
        assert not view.check("made_up", check).ok

    assert len(calls) == 1
    # A part that waits on a failed check adds no second line to the log.
    assert len(caplog.records) == 1


def test_a_check_reads_under_the_statement_timeout(staff: User) -> None:
    def show() -> str:
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            [value] = cursor.fetchone() or [""]
        return str(value)

    assert _view(staff).need("made_up", show) == "2s"


def test_a_failing_query_does_not_break_the_next_one(staff: User) -> None:
    def bad() -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM no_such_table_x7")

    view = _view(staff)

    assert not view.check("bad", bad).ok
    assert view.need("good", User.objects.count) == 1


# Charts


def _charts(*names: str) -> tuple[HistoryChart, ...]:
    return tuple(
        HistoryChart(name, name.title(), name, "Things", series_label="all")
        for name in names
    )


def test_every_chart_of_a_page_is_read_in_one_query(staff: User) -> None:
    register(make_metric("one", labels=("a", "b")), make_metric("two"))
    Sample.objects.create(
        metric="one", label="a", at=NOW.replace(minute=0, second=0), value=3
    )

    with CaptureQueriesContext(connection) as queries:
        one, two = draw_charts(_charts("one", "two"), _view(staff))

    reads = [q for q in queries if "operations_sample" in q["sql"]]
    assert len(reads) == 1
    assert [series.label for series in one.series] == ["a", "b"]
    assert [series.label for series in two.series] == ["all"]
    assert one.has_plot
    assert two.message == "No data yet"


def test_a_failing_read_leaves_the_charts_unavailable(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    register(make_metric("one"))
    monkeypatch.setattr("apps.operations.services.read_series", _broken)

    [chart] = draw_charts(_charts("one"), _view(staff))

    assert chart.message == "unavailable"


def test_one_chart_that_cannot_be_drawn_leaves_the_others(staff: User) -> None:
    register(make_metric("many", labels=tuple("abcdefg")), make_metric("one"))
    Sample.objects.create(metric="one", at=NOW.replace(minute=0, second=0), value=3)

    many, one = draw_charts(_charts("many", "one"), _view(staff))

    assert many.message == "unavailable"
    assert one.has_plot


def test_a_chart_line_is_read_when_the_page_is(staff: User) -> None:
    register(make_metric("one"))
    chart = HistoryChart(
        "one", "One", "one", "Things", threshold=lambda: Threshold(5, "Limit")
    )

    [drawn] = draw_charts([chart], _view(staff))

    assert drawn.threshold == Threshold(5, "Limit")


def _release(at: datetime, value: str = "1.2.3") -> None:
    ReleaseMarker.objects.create(kind=ReleaseKind.WEB, value=value, at=at)


@pytest.mark.parametrize("time_range", TimeRange)
def test_od12_every_chart_shows_the_releases_of_its_range(
    staff: User, time_range: TimeRange
) -> None:
    register(make_metric("one"), make_metric("two"))
    inside = NOW - time_range.length + 2 * time_range.step
    _release(inside)
    _release(NOW - time_range.length - 2 * time_range.step, "1.0.0")
    view = _view(staff, time_range=time_range)

    with CaptureQueriesContext(connection) as queries:
        charts = draw_charts(_charts("one", "two"), view)

    for chart in charts:
        assert chart.markers == (Marker(inside, "Release 1.2.3"),)
    assert len([q for q in queries if "releasemarker" in q["sql"]]) == 1


def test_a_step_longer_than_the_range_shows_its_releases_too(staff: User) -> None:
    """A weekly metric has one step in 24 hours, from Monday on."""
    register(make_metric("weekly", cadence=Cadence.WEEK))
    DailySample.objects.create(
        metric="weekly",
        day=NOW.date(),
        minimum=1,
        average=1,
        maximum=1,
        last=1,
        samples=1,
    )
    wednesday = NOW + timedelta(days=2)
    _release(NOW)

    [chart] = draw_charts(_charts("weekly"), _view(staff, now=wednesday))

    assert [marker.at for marker in chart.markers] == [NOW]


def test_charts_are_drawn_without_markers_when_those_cannot_be_read(
    staff: User, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    register(make_metric("one"))
    Sample.objects.create(metric="one", at=NOW.replace(minute=0, second=0), value=3)
    monkeypatch.setattr("apps.operations.releases.release_markers", _broken)

    [chart] = draw_charts(_charts("one"), _view(staff))

    assert chart.has_plot
    assert chart.markers == ()
    assert SECRET not in caplog.text


# The time of the last sample (OD25)


@pytest.mark.parametrize(("minutes", "late"), [(8, False), (16, True)])
def test_od25_old_samples_are_late(staff: User, minutes: int, late: bool) -> None:
    register(make_metric("one"))
    at = NOW - timedelta(minutes=minutes)
    Sample.objects.create(metric="one", at=at, value=3)

    view = _view(staff)

    assert view.last_sample_at.value == at
    assert view.samples_are_late is late


def test_od25_no_sample_at_all_is_late(staff: User) -> None:
    assert _view(staff).samples_are_late


# The checks that a refresh does not repeat


def _counted() -> tuple[list[int], Callable[[], frozenset[str]]]:
    calls: list[int] = []

    def check() -> frozenset[str]:
        calls.append(1)
        return frozenset({"email"})

    return calls, check


def test_a_page_load_keeps_what_a_refresh_then_shows(staff: User) -> None:
    calls, check = _counted()

    loaded = kept_check(_view(staff), "made_up", check)
    later = _view(staff, background=True, now=NOW + timedelta(minutes=5))
    refreshed = kept_check(later, "made_up", check)

    assert loaded == refreshed
    assert (refreshed.value, refreshed.checked_at) == (frozenset({"email"}), NOW)
    assert len(calls) == 1


def test_a_refresh_with_nothing_kept_runs_nothing(staff: User) -> None:
    calls, check = _counted()

    kept = kept_check(_view(staff, background=True), "made_up", check)

    assert kept.checked_at is None
    assert not calls


def test_a_failed_check_is_kept_as_failed(staff: User) -> None:
    kept_check(_view(staff), "made_up", _broken)

    kept = kept_check(_view(staff, background=True), "made_up", _broken)

    assert (kept.ok, kept.value, kept.checked_at) == (False, None, NOW)


def test_with_the_cache_down_the_check_still_runs(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The heartbeat's read has shown the outage, so nothing waits again."""
    monkeypatch.setattr(operations, "_read_heartbeat", _broken)
    waits: list[str] = []
    monkeypatch.setattr(cache, "set", lambda *a, **k: waits.append("set"))
    monkeypatch.setattr(cache, "get", lambda *a, **k: waits.append("get"))
    calls, check = _counted()

    kept = kept_check(_view(staff), "made_up", check)
    refreshed = kept_check(_view(staff, background=True), "made_up", check)

    assert kept.value == frozenset({"email"})
    assert not refreshed.ok
    assert len(calls) == 1
    assert not waits
