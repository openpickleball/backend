"""The Matches tab (#813, ADR 0165: OD3, OD7, OD8, OD21, OD26). Made-up data
only."""

import re
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import ChartSeries, Status, TimeChart
from apps.operations import match_records, registry
from apps.operations.dashboard import (
    Finding,
    Page,
    Runbook,
    Value,
    View,
    build_page,
    draw_charts,
)
from apps.operations.models import DailySample, Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import FRAGMENT, REFRESH, page_url
from apps.operations.tests.match_samples import store_no_matches

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 4, tzinfo=UTC)
SLOT = datetime(2026, 12, 27, 12, tzinfo=UTC)
TODAY = date(2026, 12, 27)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
MATCHES = "matches.view_match"
AUDIT = "audit.view_auditevent"
AUDIT_PART = "How matches ended"
FACTS = {
    *("Open disputes", "Held matches", "Open void disputes", "Bulk voids"),
    "Time to confirm",
}
SECTIONS = {
    "Matches by state",
    "Matches recorded by day and hour",
    "Results files",
}
CHARTS = {
    "matches-recorded-by-source",
    "matches-recorded-by-format",
    "counted-matches-by-source",
    "counted-matches-by-format",
    "open-match-cases",
    "oldest-match-case",
    "match-confirm-times",
    "unusual-flags",
    "results-files",
    "results-file-rows",
    "results-file-times",
    "bulk-voids-open",
    "bulk-voids-finished",
}


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    cache.clear()
    yield
    cache.clear()


def _staff(*permissions: str, **fields: str) -> User:
    account: User = UserFactory.create(is_staff=True, **fields)
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return User.objects.get(pk=account.pk)


def _page(user: User, time_range: TimeRange = TimeRange.DAY) -> Page:
    return build_page(View(user, time_range, now=NOW), TABS, "matches")


def _hourly(
    values: Mapping[tuple[str, str], float] | None = None, at: datetime = SLOT
) -> None:
    """A sample of each hourly number: zero, or one of ``values``."""
    store_no_matches(at, values)


def _daily(metric: str, day: date, values: Mapping[str, float] | None = None) -> None:
    """A row of each label of a metric: zero, or one of ``values``."""
    counts = dict.fromkeys(registry.get_metric(metric).labels, 0.0) | dict(values or {})
    DailySample.objects.bulk_create(
        DailySample(
            metric=metric,
            label=label,
            day=day,
            minimum=value,
            average=value,
            maximum=value,
            last=value,
            total=value,
            samples=1,
        )
        for label, value in counts.items()
        if value or not registry.get_metric(metric).ranking
    )


def _facts(user: User | None = None) -> dict[str, Value]:
    return {row.title: row.value for row in _page(user or _staff(MATCHES)).facts}


def _judge(user: User | None = None) -> Finding:
    found = _page(user or _staff(MATCHES)).finding
    assert found is not None
    return found


def _section(
    title: str, time_range: TimeRange = TimeRange.DAY, *permissions: str
) -> Any:
    user = _staff(*(permissions or (MATCHES,)))
    [found] = [one for one in _page(user, time_range).sections if one.title == title]
    return found


def _chart(chart_id: str, time_range: TimeRange = TimeRange.WEEK) -> TimeChart:
    [tab] = [tab for tab in TABS if tab.slug == "matches"]
    [chart] = [one for one in tab.charts if one.id == chart_id]
    view = View(_staff(MATCHES), time_range, now=NOW)
    [drawn] = draw_charts([chart], view)
    assert drawn.available
    return drawn


def _newest(series: ChartSeries) -> float | None:
    return series.points[-1].value


def _lines(chart: TimeChart) -> dict[str, float | None]:
    return {one.label: _newest(one) for one in chart.series}


def _down(*args: Any, **options: Any) -> Any:
    raise ConnectionError


# Who sees what (OD26)


def _parts(page: Page) -> tuple[set[str], set[str], set[str]]:
    return (
        {row.title for row in page.facts},
        {section.title for section in page.sections},
        {chart.id for chart in page.charts},
    )


def test_od26_each_permission_shows_its_own_parts() -> None:
    assert _parts(_page(_staff(MATCHES))) == (FACTS, SECTIONS, CHARTS)
    assert _parts(_page(_staff(AUDIT))) == (set(), {AUDIT_PART}, set())
    both = _page(_staff(MATCHES, AUDIT))
    assert _parts(both) == (FACTS, SECTIONS | {AUDIT_PART}, CHARTS)


def test_od26_nobody_else_gets_the_tab_or_its_tile(client: Client) -> None:
    client.force_login(_staff())

    for headers in ({}, FRAGMENT, REFRESH):
        assert client.get(page_url("matches"), headers=headers).status_code == 403
    overview = client.get(page_url()).content.decode()
    assert "tile-matches" not in overview
    assert "matches-recorded-by-source" not in overview


def test_od26_the_audit_permission_alone_tells_no_number_of_matches(
    client: Client,
) -> None:
    _hourly({("open_disputes", ""): 4711, ("bulk_voids_open", "late"): 4712})
    # The page shows the address. The factory's holds a number that can match
    # the one looked for by chance (#953).
    user = _staff(AUDIT, email="staff@example.org")
    client.force_login(user)

    assert _judge(user) == Finding(Status.OK, "Nothing is checked here.")
    for slug in ("", "matches"):
        for time_range in TimeRange:
            html = client.get(page_url(slug, time_range)).content.decode()
            assert "tile-matches" in html or slug
            assert "4,71" not in html
            assert "471" not in html
            assert "matches-recorded-by-source" not in html


def test_the_overview_shows_the_matches_recorded(client: Client) -> None:
    client.force_login(_staff(MATCHES))

    overview = client.get(page_url()).content.decode()

    assert 'id="matches-recorded-by-source"' in overview
    assert 'id="matches-recorded-by-format"' not in overview


@pytest.mark.parametrize("slug", ["", "matches"])
def test_no_match_is_read_while_a_page_opens(
    client: Client, monkeypatch: pytest.MonkeyPatch, slug: str
) -> None:
    # The Ratings tile looks for matches without a rating itself (#812).
    monkeypatch.setattr("apps.operations.tabs.rating_freshness", _down)
    _hourly()
    client.force_login(_staff(MATCHES, AUDIT))

    for time_range in TimeRange:
        for headers in ({}, REFRESH):
            with CaptureQueriesContext(connection) as queries:
                response = client.get(page_url(slug, time_range), headers=headers)
            assert response.status_code == 200
            sql = "\n".join(query["sql"] for query in queries)
            assert "operations_" in sql
            assert "matches_" not in re.sub(r"'[^']*'", "", sql)
            assert "audit_auditevent" not in sql


# The status


def test_the_status_of_a_quiet_hour() -> None:
    _hourly()
    assert _judge() == Finding(Status.OK, "Open disputes: 0. Held matches: 0.")


def test_disputes_and_holds_are_never_a_problem() -> None:
    """Moderators do not review single matches (ADR 0034)."""
    _hourly({("open_disputes", ""): 1234, ("held_matches", ""): 5000})
    assert _judge() == Finding(Status.OK, "Open disputes: 1,234. Held matches: 5,000.")


def test_a_late_bulk_void_is_a_warning() -> None:
    _hourly({("bulk_voids_open", "late"): 1, ("bulk_voids_open", "running"): 9})
    late = Finding(
        Status.WARNING, "Bulk voids unfinished after an hour: 1.", Runbook.BULK_VOID
    )
    assert _judge() == late

    # Also when another number is not known.
    Sample.objects.filter(metric="held_matches").delete()
    assert _judge() == late


@pytest.mark.parametrize("old", [False, True])
def test_od21_without_a_recent_sample_the_status_is_not_known(old: bool) -> None:
    if old:
        _hourly({("bulk_voids_open", "late"): 1}, at=SLOT - 2 * HOUR)
    assert _judge() == Finding(
        Status.UNAVAILABLE,
        "The matches have no recent count.",
        Runbook.OPERATIONS_PAGE,
    )


def test_a_sample_of_the_hour_before_still_tells() -> None:
    _hourly(at=SLOT - HOUR)
    assert _judge().status is Status.OK


def test_the_status_names_what_is_not_known() -> None:
    _hourly()
    Sample.objects.filter(metric__in=["held_matches", "bulk_voids_open"]).delete()

    assert _judge() == Finding(
        Status.UNAVAILABLE,
        "No recent count of: held matches, bulk voids.",
        Runbook.OPERATIONS_PAGE,
    )


# The facts


def test_od21_a_missing_sample_is_unavailable_and_never_zero() -> None:
    assert {value.text for value in _facts().values()} == {"unavailable"}


def test_what_the_facts_say() -> None:
    _hourly()
    facts = _facts()
    for title in ("Open disputes", "Held matches", "Open void disputes"):
        assert facts[title].text == "None"
    assert facts["Bulk voids"].text == "0 running, 0 unfinished after an hour"

    Sample.objects.all().delete()
    _hourly(
        {
            ("open_disputes", ""): 1234,
            ("oldest_dispute_age", ""): 2 * 86400 + 60,
            ("held_matches", ""): 1,
            ("oldest_hold_age", ""): 30,
            ("open_void_disputes", ""): 2,
            ("oldest_void_dispute_age", ""): 7200,
            ("bulk_voids_open", "running"): 2,
            ("bulk_voids_open", "late"): 1,
        }
    )
    facts = _facts()
    assert facts["Open disputes"].text == "1,234, the oldest for 2\xa0days"
    assert facts["Held matches"].text == "1, the oldest for less than a minute"
    assert facts["Open void disputes"].text == "2, the oldest for 2\xa0hours"
    assert facts["Bulk voids"].text == "2 running, 1 unfinished after an hour"


def test_an_age_of_another_hour_is_not_that_of_the_newest_count() -> None:
    _hourly({("open_disputes", ""): 5, ("oldest_dispute_age", ""): 600}, SLOT - HOUR)
    Sample.objects.create(metric="open_disputes", at=SLOT, value=1)

    text = _facts()["Open disputes"].text

    assert text == "1, for how long is not known"


def test_the_links_open_the_list_of_disputed_and_held_matches(client: Client) -> None:
    _hourly()
    facts = _facts()
    href = f"{reverse('admin:matches_match_changelist')}?held=yes"

    linked = {title for title, value in facts.items() if value.href}
    assert linked == {"Open disputes", "Held matches"}
    assert {facts[title].href for title in linked} == {href}
    client.force_login(_staff(MATCHES))
    assert client.get(href).status_code == 200


def test_the_time_to_confirm_covers_30_whole_days() -> None:
    for ago in range(1, 32):
        _daily("match_confirm_times", TODAY - ago * DAY)
    assert _facts()["Time to confirm"].text == (
        "Too few in the past 30 days to say (fewer than 5)"
    )

    def confirm(ago: int, label: str, count: float) -> None:
        DailySample.objects.filter(
            metric="match_confirm_times", day=TODAY - ago * DAY, label=label
        ).update(total=count)

    confirm(1, "to_3600000ms", 4)
    # One day too old.
    confirm(31, "to_3600000ms", 100)
    assert _facts()["Time to confirm"].text.startswith("Too few")

    confirm(30, "to_86400000ms", 4)
    assert _facts()["Time to confirm"].text == (
        "In the past 30 days, p50 about 60 min and p95 about 22.8 h"
    )


# The sections


def test_the_matches_in_each_state() -> None:
    _hourly(
        {
            ("matches_by_state", "pending"): 3,
            ("matches_by_state", "confirmed"): 40,
            ("matches_by_state", "voided"): 2,
            ("open_disputes", ""): 1,
        }
    )

    context = _section("Matches by state").context

    assert [(row.label, row.value) for row in context["chart"].ranked] == [
        ("Confirmed", 40),
        ("Pending", 3),
        ("Voided", 2),
        ("Disputed", 1),
    ]
    assert context["hour"] == "2026-12-27 12:00 UTC"


def test_od21_the_states_are_unavailable_when_one_is_missing() -> None:
    _hourly()
    Sample.objects.filter(metric="open_disputes").delete()

    assert not _section("Matches by state").available


def _by_hour(at: datetime, value: float) -> None:
    Sample.objects.create(metric="matches_recorded_by_hour", at=at, value=value)


@pytest.mark.parametrize("time_range", [TimeRange.DAY, TimeRange.YEAR])
def test_the_hours_of_30_days_with_their_gaps(time_range: TimeRange) -> None:
    _by_hour(SLOT - 2 * HOUR, 7)
    first = datetime(2026, 11, 28, tzinfo=UTC)
    _by_hour(first, 0)
    # A day too old.
    _by_hour(first - HOUR, 99)

    points = (
        _section("Matches recorded by day and hour", time_range).context["chart"].points
    )

    assert (points[0].at, points[0].value) == (first, 0)
    # The hour that ended 4 minutes ago may not be stored yet, so it is no gap.
    assert (points[-1].at, points[-1].value) == (SLOT - 2 * HOUR, 7)
    assert points[-2].value is None
    assert len(points) == 29 * 24 + 11


def test_the_hour_that_ended_shows_once_it_is_stored_or_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def newest() -> tuple[datetime, float | None]:
        chart = _section("Matches recorded by day and hour").context["chart"]
        return chart.points[-1].at, chart.points[-1].value

    _by_hour(SLOT - HOUR, 3)
    assert newest() == (SLOT - HOUR, 3)

    Sample.objects.all().delete()
    monkeypatch.setitem(globals(), "NOW", SLOT + timedelta(minutes=10))
    assert newest() == (SLOT - HOUR, None)


def test_what_the_results_files_section_adds_up() -> None:
    for ago in range(1, 9):
        day = TODAY - ago * DAY
        if ago == 3:
            # A day that is not counted.
            continue
        _daily("results_files", day, {"received": 4, "processed": 2, "failed": 1})
        _daily("results_file_errors", day, {"voided": 1, "other": 2 * (ago == 1)})
        _daily("results_file_rows", day, {"recorded": 200, "duplicate": 5})

    context = _section("Results files", TimeRange.WEEK).context

    assert context["files"] == [
        ("Received", "24"),
        ("Processed", "12"),
        ("Failed", "6"),
    ]
    assert context["errors"] == [
        ("Voided while it was read", "6"),
        ("Another error", "2"),
    ]
    assert context["rows"] == [
        ("Recorded", "1,200"),
        ("Duplicate", "30"),
        ("Failed", "0"),
    ]
    assert context["period"] == "2026-12-20 to 2026-12-26"
    assert context["missing"] == 1


def test_every_error_of_a_file_has_a_name() -> None:
    _daily(
        "results_file_errors",
        TODAY - DAY,
        dict.fromkeys(match_records.FILE_ERRORS, 1),
    )

    errors = _section("Results files").context["errors"]

    assert len({name for name, _ in errors}) == len(match_records.FILE_ERRORS)
    assert not [name for name, _ in errors if "_" in name]


def test_od21_no_counted_day_shows_no_zeros(client: Client) -> None:
    client.force_login(_staff(MATCHES))

    context = _section("Results files").context

    assert context["missing"] == 1
    assert context["files"] == []
    html = client.get(page_url("matches")).content.decode()
    assert "No day of this time range is counted yet." in html


def test_od7_how_matches_ended_comes_from_the_stored_audit_events() -> None:
    title = AUDIT_PART
    for ago in (1, 2, 4):
        _daily("audit_events", TODAY - ago * DAY)
    _daily(
        "audit_actions",
        TODAY - DAY,
        {"match.confirm": 5, "match.dispute": 2, "match.void": 1, "match.edit": 9},
    )
    _daily("audit_actions", TODAY - 4 * DAY, {"match.expire": 3})

    section = _section(title, TimeRange.WEEK, AUDIT)

    chart = section.context["chart"]
    assert {one.label: _newest(one) for one in chart.series} == {
        "Confirmed": 5,
        "Disputed": 2,
        "Voided": 1,
        "Expired": 0,
    }
    [expired] = [one for one in chart.series if one.label == "Expired"]
    # A day is zero once it is counted, and a gap until then.
    assert [point.value for point in expired.points] == [
        None,
        None,
        None,
        3,
        None,
        0,
        0,
    ]


# The charts


def test_the_matches_recorded_by_source_and_by_format() -> None:
    _daily(
        "matches_recorded",
        TODAY - DAY,
        {
            "player.singles": 1,
            "player.doubles": 2,
            "results_file.doubles": 30,
            "partner_app.singles": 4,
        },
    )

    assert _lines(_chart("matches-recorded-by-source")) == {
        "Players": 3,
        "Organizers": 0,
        "Results files": 30,
        "Partner apps": 4,
    }
    by_format = _chart("matches-recorded-by-format")
    assert _lines(by_format) == {"Singles": 5, "Doubles": 32}
    # The days before are gaps, never zero.
    assert {p.value for one in by_format.series for p in one.points[:-1]} == {None}


def test_the_counted_matches_by_source_and_by_format() -> None:
    _daily("counted_matches_by_source", TODAY, {"organizer.doubles": 7})

    assert _lines(_chart("counted-matches-by-source"))["Organizers"] == 7
    assert _lines(_chart("counted-matches-by-format")) == {"Singles": 0, "Doubles": 7}


def test_the_open_cases_share_a_chart() -> None:
    _hourly(
        {
            ("open_disputes", ""): 1,
            ("held_matches", ""): 2,
            ("open_void_disputes", ""): 3,
            ("oldest_hold_age", ""): 600,
        }
    )

    lines = {"Disputes", "Held matches", "Disputes of a void"}
    assert _lines(_chart("open-match-cases")) == {
        "Disputes": 1,
        "Held matches": 2,
        "Disputes of a void": 3,
    }
    ages = _lines(_chart("oldest-match-case"))
    assert set(ages) == lines
    assert ages["Held matches"] == 600


def test_a_day_with_few_confirmed_matches_has_no_percentile() -> None:
    _daily("match_confirm_times", TODAY - DAY, {"to_3600000ms": 5})
    _daily("match_confirm_times", TODAY - 2 * DAY, {"to_3600000ms": 4})

    chart = _chart("match-confirm-times")

    values = {
        one.label: [point.value for point in one.points[-2:]] for one in chart.series
    }
    assert values == {"about p50": [None, 1800], "about p95": [None, 3420]}


def test_the_charts_of_the_results_files() -> None:
    day = TODAY - DAY
    _daily("results_files", day, {"received": 3, "processed": 2, "failed": 1})
    _daily("results_file_rows", day, {"duplicate": 9})
    _daily("results_file_times", day, {"to_5000ms": 2})

    assert _lines(_chart("results-files")) == {
        "Received": 3,
        "Processed": 2,
        "Failed": 1,
    }
    assert _lines(_chart("results-file-rows")) == {
        "Recorded": 0,
        "Duplicate": 9,
        "Failed": 0,
    }
    assert _lines(_chart("results-file-times"))["about p50"] == 2.5


def test_the_charts_of_the_flags_and_bulk_voids() -> None:
    _hourly({("bulk_voids_open", "late"): 1})
    _daily("unusual_flags", TODAY - DAY, {"player_daily_matches": 6})
    _daily("bulk_voids_finished", TODAY - DAY, {"": 2})

    flags = _lines(_chart("unusual-flags"))
    assert flags["Player daily matches"] == 6
    assert len(flags) == 5
    assert _lines(_chart("bulk-voids-open")) == {
        "Under an hour": 0,
        "Unfinished after an hour": 1,
    }
    assert _lines(_chart("bulk-voids-finished")) == {"Finished": 2}
