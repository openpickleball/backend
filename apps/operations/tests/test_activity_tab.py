"""The Activity tab (#814, ADR 0165: OD3, OD7, OD8, OD21, OD26). Made-up data
only."""

import logging
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.charts.components import Status
from apps.operations import activity
from apps.operations.audit_groups import GROUP_TITLES, LEFT_OUT, AuditGroup
from apps.operations.collectors import (
    AUDIT_ACTIONS,
    AUDIT_EVENTS,
    QUESTIONS_OVERDUE,
    QUEUE_CLOSE_TIME,
    QUEUE_CLOSED,
    QUEUE_OLDEST,
    QUEUE_WAITING,
)
from apps.operations.dashboard import Finding, Page, Runbook, View, build_page
from apps.operations.models import DailySample, ReleaseKind, ReleaseMarker, Sample
from apps.operations.review_queues import MODERATOR_QUESTIONS, QUEUES
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import FRAGMENT, REFRESH, page_url
from apps.ratings.models import RatingReplay

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 4, tzinfo=UTC)
HOUR = datetime(2026, 12, 27, 12, tzinfo=UTC)
TODAY = date(2026, 12, 27)
DAY = timedelta(days=1)
AUDIT = "audit.view_auditevent"
QUESTIONS = "clubs.view_organizerverificationrequest"
SECRET = "made-up secret detail"
TITLES = {queue.slug: queue.title for queue in QUEUES}
PERMISSIONS = sorted({queue.seen_by for queue in QUEUES})


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    cache.clear()
    yield
    cache.clear()


def _staff(*permissions: str) -> User:
    account: User = UserFactory.create(is_staff=True)
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return User.objects.get(pk=account.pk)


def _superuser() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True, mfa=True)
    return account


def _page(user: User, time_range: TimeRange = TimeRange.DAY, **options: Any) -> Page:
    return build_page(View(user, time_range, now=NOW, **options), TABS, "activity")


def _judge(user: User) -> Finding:
    found = _page(user).finding
    assert found is not None
    return found


def _hourly(metric: str, value: float, at: datetime = HOUR) -> None:
    Sample.objects.create(metric=metric, at=at, value=value)


def _daily(metric: str, value: float, day: date = TODAY, label: str = "") -> None:
    DailySample.objects.create(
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


def _count_queues(
    waiting: float = 0, at: datetime = HOUR, slugs: tuple[str, ...] = tuple(TITLES)
) -> None:
    """A sample of each queue, with one more waiting in each next one."""
    for number, slug in enumerate(slugs):
        _hourly(QUEUE_WAITING[slug].name, waiting and waiting + number, at)
        _hourly(QUEUE_OLDEST[slug].name, 3 * 86400 if waiting else 0, at)
        if slug == "moderator_questions":
            _hourly(QUESTIONS_OVERDUE.name, 0, at)


def _count_days(days: int, counts: dict[str, float] | None = None) -> None:
    """The finished days before today are counted: zero, or ``counts`` by
    group."""
    for ago in range(1, days + 1):
        for group in AuditGroup:
            value = (counts or {}).get(group, 0)
            _daily(AUDIT_EVENTS.name, value, TODAY - ago * DAY, group)


def _facts(user: User) -> dict[str, str]:
    return {row.title: row.value.text for row in _page(user).facts}


def _section(user: User, title: str, time_range: TimeRange = TimeRange.DAY) -> Any:
    [found] = [one for one in _page(user, time_range).sections if one.title == title]
    assert found.available
    return found.context


def _titles(page: Page) -> set[str]:
    return {
        *(row.title for row in page.facts),
        *(section.title for section in page.sections),
        *(chart.title for chart in page.charts),
    }


# Who sees what (OD26)

AUDIT_PARTS = {
    "Audit Events by group",
    "Audit Events by group and day",
    "Audit Events by action",
}


@pytest.mark.parametrize("permission", PERMISSIONS)
def test_od26_each_permission_shows_its_own_queues_alone(
    client: Client, permission: str
) -> None:
    _count_queues(waiting=11)
    for slug in TITLES:
        _daily(QUEUE_CLOSED[slug].name, 7)
        _daily(QUEUE_CLOSE_TIME[slug].name, 86400)
    mine = {queue.title for queue in QUEUES if queue.seen_by == permission}
    others = set(TITLES.values()) - mine
    # The numbers waiting are 11 to 18, one for each queue. A question is not in
    # the sum, because its request is.
    my_numbers = [
        11 + n
        for n, one in enumerate(QUEUES)
        if one.title in mine and one is not MODERATOR_QUESTIONS
    ]
    user = _staff(permission)

    page = _page(user)

    overdue = {"Overdue Moderator Questions"} if permission == QUESTIONS else set()
    assert set(_facts(user)) == mine | overdue
    lines = {line.label for chart in page.charts for line in chart.series}
    assert lines == mine
    assert {section.title for section in page.sections} == {"System events"}
    assert page.finding == Finding(Status.OK, f"Waiting for review: {sum(my_numbers)}.")
    client.force_login(user)
    for slug in ("activity", ""):
        for time_range in TimeRange:
            for headers in ({}, FRAGMENT, REFRESH):
                html = client.get(
                    page_url(slug, time_range), headers=headers
                ).content.decode()
                assert not [title for title in others if title in html]
                assert not [title for title in AUDIT_PARTS if title in html]


def test_od26_the_audit_permission_shows_no_queue() -> None:
    _count_queues(waiting=11)
    user = _staff(AUDIT)

    page = _page(user)

    assert _titles(page) == {*AUDIT_PARTS, "System events"}
    assert page.finding == Finding(Status.OK, "Nothing is checked here.")


def test_od26_other_staff_see_only_the_system_events(client: Client) -> None:
    _count_queues(waiting=11)
    user = _staff()

    page = _page(user)

    assert _titles(page) == {"System events"}
    assert page.finding == Finding(Status.OK, "Nothing is checked here.")
    # Its section follows the range, so they can choose one.
    assert len(page.ranges) == 4
    client.force_login(user)
    assert client.get(page_url("activity")).status_code == 200


def test_a_superuser_sees_every_part() -> None:
    assert _titles(_page(_superuser())) == {
        *TITLES.values(),
        "Overdue Moderator Questions",
        *AUDIT_PARTS,
        "System events",
        "Reviews waiting",
        "Reports waiting",
        "Age of the oldest review",
        "Age of the oldest report",
    }


# The review queues


def test_what_a_queue_says() -> None:
    slug = "club_reports"
    user = _staff("clubs.view_clubreport")

    def text() -> str:
        return _facts(user)[TITLES[slug]]

    assert text() == "unavailable"

    _hourly(QUEUE_WAITING[slug].name, 0)
    _hourly(QUEUE_OLDEST[slug].name, 0)
    assert text() == "None waiting. How many were closed is unavailable"

    Sample.objects.all().delete()
    _daily(QUEUE_CLOSED[slug].name, 0)
    assert text() == ("How many wait is unavailable. None closed in the past 30 days")

    _hourly(QUEUE_WAITING[slug].name, 1234)
    _hourly(QUEUE_OLDEST[slug].name, 2 * 86400 + 7200)
    DailySample.objects.all().delete()
    _daily(QUEUE_CLOSED[slug].name, 4)
    assert text() == (
        "1,234 waiting, the oldest for 2\xa0days. "
        "Closed in the past 30 days: 4, too few for a median"
    )

    DailySample.objects.all().delete()
    _daily(QUEUE_CLOSED[slug].name, 5)
    _daily(QUEUE_CLOSE_TIME[slug].name, 86400)
    assert text().endswith(
        "Closed in the past 30 days: 5, median time to close 1\xa0day"
    )


def test_a_median_of_another_day_is_not_shown() -> None:
    """Yesterday 5 were closed, and today 4. The older median describes others."""
    slug = "club_reports"
    _daily(QUEUE_CLOSED[slug].name, 5, TODAY - DAY)
    _daily(QUEUE_CLOSE_TIME[slug].name, 86400, TODAY - DAY)
    _daily(QUEUE_CLOSED[slug].name, 4)

    assert "too few for a median" in _facts(_superuser())[TITLES[slug]]


@pytest.mark.parametrize(("hours", "known"), [(0, True), (1, True), (2, False)])
def test_od25_an_old_sample_is_not_shown_as_now(hours: int, known: bool) -> None:
    _count_queues(waiting=11, at=HOUR - hours * timedelta(hours=1))
    # At 12:04 the sample of 10:00 is over 2 hours old.
    user = _staff("clubs.view_clubreport")

    assert ("waiting, the oldest" in _facts(user)["Club reports"]) is known
    assert (_judge(user).status is Status.OK) is known


@pytest.mark.parametrize(("days", "known"), [(0, True), (1, True), (2, False)])
def test_od25_an_old_daily_row_is_not_shown(days: int, known: bool) -> None:
    _daily(QUEUE_CLOSED["club_reports"].name, 3, TODAY - days * DAY)

    text = _facts(_superuser())["Club reports"]

    assert ("Closed in the past 30 days: 3" in text) is known


def test_each_queue_links_to_its_list_of_open_items() -> None:
    values = {row.title: row.value for row in _page(_superuser()).facts}

    assert values["Club reports"].href == "/admin/clubs/clubreport/?open=yes"
    # A question has no list of its own.
    for title in ("Moderator Questions", "Overdue Moderator Questions"):
        assert values[title].href == (
            "/admin/clubs/organizerverificationrequest/?open=yes"
        )
    assert all(value.link == "Review" for value in values.values())


def test_the_lines_of_the_queue_charts() -> None:
    _count_queues(waiting=11)

    charts = {chart.title: chart for chart in _page(_superuser()).charts}

    reviews = ["Verification requests", "Moderator Questions", "Re-reviews"]
    assert {
        title: [line.label for line in chart.series]
        for title, chart in charts.items()
        if title != "Audit Events by group"
    } == {
        "Reviews waiting": [*reviews, "App reviews"],
        "Age of the oldest review": [*reviews, "App reviews"],
        "Reports waiting": [
            "Organizer reports",
            "Picture reports",
            "Club reports",
            "Club picture reports",
        ],
        "Age of the oldest report": [
            "Organizer reports",
            "Picture reports",
            "Club reports",
            "Club picture reports",
        ],
    }
    waiting = [line.points[-1].value for line in charts["Reviews waiting"].series]
    assert waiting == [11, 12, 13, 14]


def test_od8_the_page_counts_no_queue_itself() -> None:
    _count_queues(waiting=11)

    with CaptureQueriesContext(connection) as queries:
        _page(_superuser())

    tables = {queue.model.replace(".", "_").lower() for queue in QUEUES}
    tables |= {"audit_auditevent"}
    assert not [
        name for name in tables for query in queries if f'"{name}"' in query["sql"]
    ]


# The status


def test_overdue_questions_are_a_warning_also_when_a_queue_is_unknown() -> None:
    _hourly(QUEUE_WAITING["moderator_questions"].name, 4)
    _hourly(QUESTIONS_OVERDUE.name, 1)

    assert _judge(_superuser()) == Finding(
        Status.WARNING, "Overdue Moderator Questions: 1.", Runbook.OPERATIONS_PAGE
    )


def test_a_queue_without_a_recent_sample_is_unavailable() -> None:
    assert _judge(_superuser()) == Finding(
        Status.UNAVAILABLE,
        "The review queues have no recent count.",
        Runbook.OPERATIONS_PAGE,
    )

    _count_queues(waiting=11, slugs=tuple(set(TITLES) - {"rereviews"}))
    assert _judge(_superuser()) == Finding(
        Status.UNAVAILABLE,
        "No recent count of: Re-reviews.",
        Runbook.OPERATIONS_PAGE,
    )


def test_od26_a_hidden_count_that_is_missing_shows_nowhere(client: Client) -> None:
    _count_queues(waiting=11, slugs=("club_reports",))
    user = _staff("clubs.view_clubreport")

    assert _judge(user) == Finding(Status.OK, "Waiting for review: 11.")
    client.force_login(user)
    overview = client.get(page_url()).content.decode()
    tile = overview[overview.index('id="tile-activity"') :]
    assert "Waiting for review: 11." in tile


def test_a_read_that_fails_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def down(*args: Any) -> Any:
        raise ConnectionError(SECRET)

    _count_queues(waiting=11)
    monkeypatch.setattr("apps.operations.services.read_latest", down)
    user = _superuser()

    with caplog.at_level(logging.WARNING):
        assert _judge(user).status is Status.UNAVAILABLE
        assert _facts(user)["Club reports"] == "unavailable"

    assert SECRET not in caplog.text


# Audit Events


def test_the_chart_of_the_groups_joins_two_of_them() -> None:
    """Seven do not fit in one chart."""
    _count_days(2, {"matches": 5, "partner_apps": 3, "webhooks": 4})

    page = _page(_staff(AUDIT), TimeRange.WEEK)

    [chart] = page.charts
    newest = {line.label: line.points[-1].value for line in chart.series}
    assert newest == {
        "Matches": 5,
        "Accounts": 0,
        "Organizers and Clubs": 0,
        "Partner apps and webhooks": 7,
        "Moderation": 0,
        "Staff": 0,
    }
    # The days before were not counted.
    assert {line.points[0].value for line in chart.series} == {None}
    assert chart.series[0].points[-1].at.date() == TODAY - DAY


def test_the_heatmap_has_a_row_for_each_group_and_30_days() -> None:
    _count_days(3, {"webhooks": 4})

    chart = _section(_staff(AUDIT), "Audit Events by group and day")["chart"]

    assert [line.text for line in chart.lines] == list(GROUP_TITLES.values())
    assert len(chart.days) == 30
    assert chart.days[-1] == "12-26"
    webhooks = chart.lines[list(AuditGroup).index(AuditGroup.WEBHOOKS)]
    assert [cell.text for cell in webhooks.cells[-4:]] == ["No data", "4", "4", "4"]


def _actions(time_range: TimeRange) -> Any:
    return _section(_staff(AUDIT), "Audit Events by action", time_range)


def test_the_actions_with_the_change_from_the_period_before() -> None:
    _count_days(14)
    for ago, label, count in (
        (1, "match.confirm", 1200),
        (7, "match.confirm", 34),
        (8, "match.confirm", 34),
        (2, "webhook.disable", 2),
        (14, "webhook.disable", 5),
        (3, "club.create", 2),
        (10, "club.create", 2),
        (14, "event.create", 1),
        # Before both periods.
        (15, "event.delete", 9),
    ):
        _daily(AUDIT_ACTIONS.name, count, TODAY - ago * DAY, label)

    found = _actions(TimeRange.WEEK)

    assert found["rows"] == [
        ("Match confirmed", "1,234", "34", "+1,200"),
        ("Webhook endpoint turned off by OPEN", "2", "5", "-3"),
        ("Club created", "2", "2", "No change"),
        ("Event created", "0", "1", "-1"),
    ]
    assert found["compared"]
    assert found["period"] == "2026-12-20 to 2026-12-26"
    assert found["missing"] == 0


def test_the_actions_of_the_last_day() -> None:
    _count_days(2)
    _daily(AUDIT_ACTIONS.name, 3, TODAY - DAY, "match.confirm")
    _daily(AUDIT_ACTIONS.name, 1, TODAY - 2 * DAY, "match.confirm")

    found = _actions(TimeRange.DAY)

    assert found["rows"] == [("Match confirmed", "3", "1", "+2")]
    assert found["period"] == "2026-12-26"


def test_13_months_have_no_period_before(client: Client) -> None:
    _daily(AUDIT_ACTIONS.name, 3, TODAY - 390 * DAY, "match.confirm")
    client.force_login(_superuser())

    def headers(time_range: TimeRange) -> list[str]:
        html = client.get(page_url("activity", time_range)).content.decode()
        table = html[html.index('id="ops-audit-events-by-action"') :]
        return re.findall(r'<th scope="col">([^<]+)</th>', table.split("</thead>")[0])

    assert _actions(TimeRange.YEAR)["rows"] == [("Match confirmed", "3", "", "")]
    assert headers(TimeRange.YEAR) == ["Action", "Count"]
    _daily(AUDIT_ACTIONS.name, 3, TODAY - DAY, "match.confirm")
    assert headers(TimeRange.MONTH) == [
        "Action",
        "Count",
        "In the period before",
        "Change",
    ]


def test_days_that_are_not_counted_are_said(client: Client) -> None:
    """Else a change looks real that is not."""
    _count_days(5)

    assert _actions(TimeRange.WEEK)["missing"] == 9
    client.force_login(_superuser())
    html = client.get(page_url("activity", TimeRange.WEEK)).content.decode()
    assert "9 of the days compared are not counted" in html


def test_in_the_hour_after_midnight_the_deleted_day_is_not_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 27, 0, 30, tzinfo=UTC)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    # The task at 00:27 has deleted the oldest day, and the newest is to come.
    for ago in range(2, 398):
        _daily(AUDIT_EVENTS.name, 0, TODAY - ago * DAY, "matches")
    page = build_page(View(_staff(AUDIT), TimeRange.YEAR, now=now), TABS, "activity")

    [found] = [one for one in page.sections if one.title == "Audit Events by action"]

    assert found.context["missing"] == 0


def test_od7_the_page_names_the_actions_left_out(client: Client) -> None:
    client.force_login(_superuser())
    html = client.get(page_url("activity")).content.decode()

    for action in LEFT_OUT:
        label = str(AuditAction(action).label).replace("'", "&#x27;")
        assert label in html
    assert "Today is not in it" in html


# System events


def _replay(at: datetime, engine: str = "1.2.0") -> None:
    RatingReplay.objects.create(
        created_at=at,
        as_of=at.date(),
        config_version="v2",
        config_fingerprint="made-up",
        parameter_fingerprint="made-up",
        matches_considered=1,
        matches_counted=1,
        net_rating_created={},
        engine_version=engine,
        spec_version="1.0",
    )


def _events(user: User, time_range: TimeRange = TimeRange.WEEK) -> list[str]:
    chart = _section(user, "System events", time_range)["chart"]
    return [f"{event.time_text} {event.text}" for event in chart.events]


def test_the_system_events_newest_first() -> None:
    commit = "abcdef1234" * 4
    ReleaseMarker.objects.create(
        kind=ReleaseKind.WEB, value=commit, at=NOW - timedelta(hours=3)
    )
    ReleaseMarker.objects.create(
        kind=ReleaseKind.WORKER, value=commit, at=NOW - timedelta(hours=2)
    )
    _replay(NOW - 20 * DAY, "1.1.0")
    day = HOUR - 2 * DAY
    _replay(day - timedelta(hours=3), "1.1.0")
    _replay(day, "1.2.0")
    _replay(day + timedelta(hours=1), "1.2.0")
    _daily(AUDIT_ACTIONS.name, 2, TODAY - DAY, "match.bulk_void")
    _daily(AUDIT_ACTIONS.name, 1, TODAY - 3 * DAY, "webhook.disable")
    # Nothing else of the audit log.
    _daily(AUDIT_ACTIONS.name, 9, TODAY - 3 * DAY, "match.confirm")

    expected = [
        "2026-12-27 09:04 UTC Release abcdef1",
        "2026-12-26 Bulk voids: 2",
        "2026-12-25 13:00 UTC Replays: 3",
        "2026-12-25 12:00 UTC Engine 1.2.0, before 1.1.0",
        "2026-12-24 Webhook endpoints turned off by OPEN: 1",
    ]
    assert _events(_staff(AUDIT)) == expected
    # OD26: without the permission, nothing says that there is more.
    assert _events(_staff()) == [event for event in expected if "UTC" in event]


def test_an_engine_that_changed_before_the_range_is_no_event() -> None:
    _replay(NOW - 20 * DAY, "1.1.0")
    _replay(NOW - 10 * DAY, "1.2.0")
    _replay(NOW - DAY, "1.2.0")

    assert _events(_staff()) == ["2026-12-26 12:04 UTC Replays: 1"]
    # The first replay of all changes nothing.
    assert "2026-12-07 12:04 UTC Engine" not in str(_events(_staff(), TimeRange.YEAR))


def test_an_engine_that_goes_back_on_the_same_day_is_two_events() -> None:
    for hours, engine in ((3, "1.1.0"), (2, "1.2.0"), (1, "1.1.0")):
        _replay(HOUR - timedelta(hours=hours), engine)

    assert _events(_staff()) == [
        "2026-12-27 11:00 UTC Replays: 3",
        "2026-12-27 11:00 UTC Engine 1.1.0, before 1.2.0",
        "2026-12-27 10:00 UTC Engine 1.2.0, before 1.1.0",
    ]


def test_od8_a_bulk_void_of_today_waits_for_the_end_of_the_day() -> None:
    _daily(AUDIT_ACTIONS.name, 2, TODAY, "match.bulk_void")

    assert _events(_staff(AUDIT)) == []


def test_the_system_events_say_which_days_they_cover(client: Client) -> None:
    def text(user: User, time_range: TimeRange = TimeRange.WEEK) -> str:
        client.force_login(user)
        html = client.get(page_url("activity", time_range)).content.decode()
        start = html.index('id="ops-system-events"')
        return html[start : html.index("</div>\n", start)]

    superuser = _superuser()
    assert "Whole days in UTC, from 2026-12-20 on." in text(superuser)
    assert "None of these days is counted yet." in text(superuser)
    # Yesterday is not counted yet, as in the first hour of a day.
    for ago in (2, 3):
        _daily(AUDIT_EVENTS.name, 0, TODAY - ago * DAY, "matches")
    assert "They are counted up to 2026-12-25." in text(superuser)
    assert "counted" not in text(_staff())
    # OD13: a release is kept for exactly 397 days.
    assert "may be gone" not in text(_staff())
    assert "may be gone" in text(_staff(), TimeRange.YEAR)


def test_only_the_newest_events_show(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(activity, "EVENTS_SHOWN", 3)
    for ago in range(5):
        _replay(HOUR - ago * DAY)
    user = _staff()

    assert len(_events(user)) == 3
    client.force_login(user)
    html = client.get(page_url("activity", TimeRange.WEEK)).content.decode()
    assert "Only the newest 3 show" in html
    html = client.get(page_url("activity", TimeRange.DAY)).content.decode()
    assert "Only the newest" not in html


def test_no_system_event_is_said_plainly(client: Client) -> None:
    client.force_login(_staff())

    html = client.get(page_url("activity")).content.decode()

    assert "Nothing in this time range." in html


# Looking


def test_a_look_at_the_dashboard_writes_no_audit_event(client: Client) -> None:
    client.force_login(_superuser())
    before = AuditEvent.objects.count()

    for tab in ("", *(tab.slug for tab in TABS)):
        for time_range in TimeRange:
            for headers in ({}, REFRESH):
                response = client.get(page_url(tab, time_range), headers=headers)
                assert response.status_code == 200

    assert AuditEvent.objects.count() == before
