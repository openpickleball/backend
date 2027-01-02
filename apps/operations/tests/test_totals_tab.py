"""The Totals tab (#815, ADR 0165: OD3, OD7, OD8, OD21, OD26). Made-up data
only."""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import ChartKind, TimeChart
from apps.operations import services, totals_tab
from apps.operations.collectors import (
    PLAYERS_TOTAL,
    PROVISIONAL_RATINGS,
    SETTLED_RATINGS,
    TOTALS,
)
from apps.operations.dashboard import Page, View, build_page
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import FRAGMENT, REFRESH, page_url

pytestmark = pytest.mark.django_db

# A Wednesday. Its week began on the 28th.
NOW = datetime(2026, 12, 30, 12, 4, tzinfo=UTC)
HOUR = datetime(2026, 12, 30, 12, tzinfo=UTC)
TODAY = date(2026, 12, 30)
MONDAY = date(2026, 12, 28)
DAY = timedelta(days=1)
BUILD = "apps.exports.tasks.build_data_export"

KEPT = ". Players whose Account was deleted but whose matches stay are counted too."
# What the tab reads: its own totals, and three that the Ratings tab has too.
SHOWN = (*TOTALS, PLAYERS_TOTAL, PROVISIONAL_RATINGS, SETTLED_RATINGS)
# What each permission shows: its facts, and the lines of the shared charts.
MINE: dict[str, set[str]] = {
    "accounts.view_user": {
        "Accounts",
        "New Accounts",
        "Account deletions",
        "Data exports waiting",
    },
    "players.view_player": {
        "Players",
        "Rated players",
        "Profile pictures",
        "Pictures waiting to be deleted",
    },
    "partners.view_partnerapplication": {"Linked apps", "Partner apps"},
    "clubs.view_organizer": {"Organizers"},
    "clubs.view_club": {"Clubs"},
    "events.view_event": {"Events"},
    "webhooks.view_webhookendpoint": {"Webhook endpoints"},
}
CHART_TITLES: dict[str, set[str]] = {
    "accounts.view_user": {
        "Totals, counted each week",
        "Accounts that joined and left in the week before",
        "Data exports waiting",
        "Age of the oldest waiting data export",
    },
    "players.view_player": {"Totals, counted each week", "Rated players"},
    "partners.view_partnerapplication": {
        "Totals, counted each week",
        "Partner apps by review state",
    },
    "clubs.view_organizer": {"Organizers by verification state"},
    "clubs.view_club": {"Totals, counted each day"},
    "events.view_event": {"Totals, counted each day"},
    "webhooks.view_webhookendpoint": {"Totals, counted each day"},
}
SHARED = {"Totals, counted each week", "Totals, counted each day"}


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def _staff(*permissions: str) -> User:
    account: User = UserFactory.create(is_staff=True)
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return User.objects.get(pk=account.pk)


def _page(user: User, time_range: TimeRange = TimeRange.DAY) -> Page:
    return build_page(View(user, time_range, now=NOW), TABS, "totals")


def _facts(user: User) -> dict[str, str]:
    return {row.title: row.value.text for row in _page(user).facts}


def _charts(user: User, time_range: TimeRange = TimeRange.DAY) -> dict[str, TimeChart]:
    return {chart.title: chart for chart in _page(user, time_range).charts}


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


def _store_each_total() -> dict[str, int]:
    """A number for each series, none twice, by metric."""
    stored = {}
    number = 71_001
    for metric in SHOWN:
        stored[metric.name] = number
        for label in metric.labels:
            if metric.cadence.daily:
                day = MONDAY if metric.cadence is Cadence.WEEK else TODAY
                _daily(metric.name, number, day, label)
            else:
                Sample.objects.create(metric=metric.name, at=HOUR, value=number)
            number += 1
    return stored


# Who sees what (OD26)


@pytest.mark.parametrize("permission", MINE)
def test_od26_each_permission_shows_its_own_parts_alone(
    client: Client, permission: str
) -> None:
    numbers = _store_each_total()
    user = _staff(permission)
    others = set().union(*(titles for who, titles in MINE.items() if who != permission))
    other_charts = set().union(*CHART_TITLES.values()) - SHARED
    other_charts -= CHART_TITLES[permission]
    other_numbers = {
        f"{numbers[metric.name]:,}" for metric in SHOWN if metric.seen_by != permission
    }

    page = _page(user)

    assert {row.title for row in page.facts} == MINE[permission]
    assert {chart.title for chart in page.charts} == CHART_TITLES[permission]
    sections = {section.title for section in page.sections}
    assert sections == (
        {"Data export builds"} if permission == "accounts.view_user" else set()
    )
    client.force_login(user)
    for time_range in TimeRange:
        for headers in (FRAGMENT, REFRESH):
            html = client.get(
                page_url("totals", time_range), headers=headers
            ).content.decode()
            hidden = {*others, *other_charts, *other_numbers}
            assert not {text for text in hidden if text in html}
        overview = client.get(page_url("", time_range)).content.decode()
        assert 'id="tile-totals"' in overview
        for number in numbers.values():
            assert f"{number:,}" not in overview


def test_od26_without_any_of_them_there_is_no_tab(client: Client) -> None:
    _store_each_total()
    client.force_login(_staff("matches.view_match", "audit.view_auditevent"))

    for headers in ({}, FRAGMENT, REFRESH):
        assert client.get(page_url("totals"), headers=headers).status_code == 403
    overview = client.get(page_url()).content.decode()
    assert "Totals" not in overview
    assert page_url("totals") not in overview


def test_a_superuser_sees_every_part() -> None:
    page = _page(UserFactory.create(is_staff=True, is_superuser=True))

    assert {row.title for row in page.facts} == set().union(*MINE.values())
    assert {chart.title for chart in page.charts} == set().union(*CHART_TITLES.values())
    assert page.facts_title == "Latest totals"
    assert len(page.ranges) == 4


def test_od26_only_who_may_see_players_reads_that_some_have_no_account() -> None:
    _store_each_total()

    for permission in MINE:
        page = _page(_staff(permission))
        told = {row.title for row in page.facts if KEPT in row.value.text}
        mine = permission == "players.view_player"
        assert told == ({"Players", "Rated players"} if mine else set())
        assert "deleted" not in page.note


def test_od26_the_note_and_the_shared_titles_name_nothing_guarded() -> None:
    titles = {title for mine in MINE.values() for title in mine}

    for text in (totals_tab.NOTE, *SHARED):
        words = text.lower()
        for title in titles:
            for word in title.lower().split():
                if word not in ("waiting", "to", "be", "new"):
                    assert not re.search(rf"\b{word}\b", words), (text, word)


def test_od26_only_what_the_person_may_see_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[set[str]] = []
    real = services.read_latest_days

    def read(names: Any, since: date) -> Any:
        asked.append(set(names))
        return real(names, since)

    monkeypatch.setattr(services, "read_latest_days", read)

    _page(_staff("clubs.view_club", "players.view_player"))

    assert asked == [
        {
            "clubs_total",
            "players_total",
            "provisional_ratings",
            "settled_ratings",
            "profile_pictures_total",
            "pictures_to_delete",
        }
    ]


def test_nothing_is_counted_while_the_page_loads() -> None:
    _store_each_total()
    user = UserFactory.create(is_staff=True, is_superuser=True)

    with CaptureQueriesContext(connection) as queries:
        _page(user, TimeRange.MONTH)

    statements = [query["sql"] for query in queries]
    assert any("operations_dailysample" in sql for sql in statements)
    counted = ("accounts_", "events_", "exports_", "partners_", "webhooks_", "audit_")
    for sql in statements:
        assert not re.search(rf'(?:FROM|JOIN) "?(?:{"|".join(counted)})', sql), sql
        # The page asks for the viewer's own ties in other tables, for the links.
        assert "operations_" in sql or "count(" not in sql.lower(), sql


def test_the_tab_draws_each_total_and_nothing_else() -> None:
    drawn = [name for chart in totals_tab.CHARTS for name in chart.metrics]

    assert sorted(drawn) == sorted(metric.name for metric in SHOWN)


# The facts


@pytest.fixture
def superuser() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def test_the_latest_totals(superuser: User) -> None:
    for name, value in {
        "accounts_total": 1234,
        "players_total": 1240,
        "new_accounts": 5,
        "account_deletions": 1,
        "linked_apps_total": 60,
        "profile_pictures_total": 0,
        "pictures_to_delete": 0,
    }.items():
        _daily(name, value, MONDAY)
        _daily(name, 99, MONDAY - 7 * DAY)
    for name, value in {
        "clubs_total": 3,
        "events_total": 4,
        "webhook_endpoints_total": 2,
    }.items():
        _daily(name, value)
        _daily(name, 99, TODAY - DAY)
    for number, label in enumerate(("verified", "in_trial", "unverified", "closed")):
        _daily("organizers_total", number, label=label)
    for number, label in enumerate(
        ("not_requested", "requested", "approved", "suspended", "revoked"), 1
    ):
        _daily("partner_apps_total", number, MONDAY, label)
    for label, provisional, settled in (("singles", 2, 1100), ("doubles", 0, 7)):
        _daily("provisional_ratings", provisional, label=label)
        _daily("settled_ratings", settled, label=label)
    Sample.objects.create(metric="data_exports_waiting", at=HOUR, value=2)
    Sample.objects.create(metric="oldest_data_export_age", at=HOUR, value=90)

    assert _facts(superuser) == {
        "Accounts": "1,234 on 2026-12-28",
        "Players": f"1,240 on 2026-12-28{KEPT}",
        "Rated players": f"Singles: 1,102, doubles: 7 on 2026-12-30{KEPT}",
        "New Accounts": "5 from 2026-12-21 to 2026-12-27",
        "Account deletions": "1 from 2026-12-21 to 2026-12-27. Deletions also hold "
        "Accounts that a moderator removed.",
        "Linked apps": "60 on 2026-12-28",
        "Profile pictures": "0 on 2026-12-28",
        "Pictures waiting to be deleted": "0 on 2026-12-28",
        "Organizers": "Verified: 0, in trial: 1, unverified: 2, closed: 3 "
        "on 2026-12-30",
        "Clubs": "3 on 2026-12-30",
        "Events": "4 on 2026-12-30",
        "Partner apps": "No open request: 1, requested: 2, approved: 3, "
        "suspended: 4, revoked: 5 on 2026-12-28",
        "Webhook endpoints": "2 on 2026-12-30",
        "Data exports waiting": "2, the oldest for 90 s",
    }


def test_no_data_export_waits(superuser: User) -> None:
    Sample.objects.create(metric="data_exports_waiting", at=HOUR, value=0)
    Sample.objects.create(metric="oldest_data_export_age", at=HOUR, value=0)

    assert _facts(superuser)["Data exports waiting"] == "None"


def test_od21_nothing_stored_is_unavailable_and_not_zero(superuser: User) -> None:
    assert set(_facts(superuser).values()) == {"unavailable"}


@pytest.mark.parametrize(
    ("metric", "title", "known", "too_old"),
    [
        ("accounts_total", "Accounts", TODAY - 8 * DAY, TODAY - 9 * DAY),
        ("players_total", "Players", TODAY - 8 * DAY, TODAY - 9 * DAY),
        ("clubs_total", "Clubs", TODAY - DAY, TODAY - 2 * DAY),
    ],
)
def test_od21_an_old_total_is_unavailable(
    superuser: User, metric: str, title: str, known: date, too_old: date
) -> None:
    _daily(metric, 7, too_old)
    assert _facts(superuser)[title] == "unavailable"

    _daily(metric, 7, known)
    note = KEPT if title == "Players" else ""
    assert _facts(superuser)[title] == f"7 on {known}{note}"


def test_od21_old_data_exports_are_unavailable(superuser: User) -> None:
    for name in ("data_exports_waiting", "oldest_data_export_age"):
        Sample.objects.create(metric=name, at=HOUR - timedelta(hours=2), value=1)

    assert _facts(superuser)["Data exports waiting"] == "unavailable"


def test_a_failed_read_leaves_the_rest_of_the_page(
    superuser: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any) -> Any:
        raise RuntimeError("made-up secret detail")

    Sample.objects.create(metric="data_exports_waiting", at=HOUR, value=0)
    Sample.objects.create(metric="oldest_data_export_age", at=HOUR, value=0)
    monkeypatch.setattr(services, "read_latest_days", fail)

    facts = _facts(superuser)

    assert facts.pop("Data exports waiting") == "None"
    assert set(facts.values()) == {"unavailable"}


# The charts


def test_the_states_are_stacked_with_readable_names(superuser: User) -> None:
    _store_each_total()
    charts = _charts(superuser)

    organizers = charts["Organizers by verification state"]
    apps = charts["Partner apps by review state"]

    assert organizers.kind == apps.kind == ChartKind.STACKED_BARS
    assert [line.label for line in organizers.series] == [
        "Verified",
        "In trial",
        "Unverified",
        "Closed",
    ]
    assert [line.label for line in apps.series] == [
        "No open request",
        "Requested",
        "Approved",
        "Suspended",
        "Revoked",
    ]
    # Each name has its own number.
    values = [line.points[-1].value for line in organizers.series]
    assert values == sorted(value for value in values if value is not None)


def test_who_joined_and_who_left_are_not_stacked(superuser: User) -> None:
    chart = _charts(superuser)["Accounts that joined and left in the week before"]

    assert chart.kind == ChartKind.LINE
    assert [line.label for line in chart.series] == ["New Accounts", "Deletions"]


@pytest.mark.parametrize(
    ("time_range", "weeks", "days"),
    [
        (TimeRange.DAY, 1, 1),
        (TimeRange.WEEK, 1, 7),
        (TimeRange.MONTH, 4, 30),
        (TimeRange.YEAR, 56, 397),
    ],
)
def test_each_range_has_whole_weeks_and_days(
    superuser: User, time_range: TimeRange, weeks: int, days: int
) -> None:
    _store_each_total()
    charts = _charts(superuser, time_range)

    weekly = charts["Totals, counted each week"]
    daily = charts["Totals, counted each day"]

    assert {len(line.points) for line in weekly.series} == {weeks}
    assert weekly.series[0].points[-1].at.date() == MONDAY
    assert {len(line.points) for line in daily.series} == {days}
    assert daily.series[0].points[-1].at.date() == TODAY


# Rated players


def _ratings(day: date, provisional: float | None, settled: float | None) -> None:
    for label in ("singles", "doubles"):
        if provisional is not None:
            _daily("provisional_ratings", provisional, day, label)
        if settled is not None:
            _daily("settled_ratings", settled, day, label)


def test_rated_players_are_the_provisional_and_the_settled_ones(
    superuser: User,
) -> None:
    _daily("provisional_ratings", 2, label="singles")
    _daily("settled_ratings", 30, label="singles")
    _daily("provisional_ratings", 5, label="doubles")
    _daily("settled_ratings", 40, label="doubles")

    chart = _charts(superuser, TimeRange.WEEK)["Rated players"]

    assert chart.kind == ChartKind.LINE
    assert [(line.label, line.points[-1].value) for line in chart.series] == [
        ("Singles", 32),
        ("Doubles", 45),
    ]


@pytest.mark.parametrize(("provisional", "settled"), [(3, None), (None, 3)])
def test_od21_a_gap_in_either_is_a_gap_in_the_rated_players(
    superuser: User, provisional: float | None, settled: float | None
) -> None:
    _ratings(TODAY - 3 * DAY, 1, 2)
    _ratings(TODAY - 2 * DAY, provisional, settled)
    _ratings(TODAY - DAY, 4, 5)
    _ratings(TODAY, provisional, settled)

    chart = _charts(superuser, TimeRange.WEEK)["Rated players"]

    for line in chart.series:
        # Today has only one of the two so far, which is not yet a gap.
        assert line.points[-1].at.date() == TODAY - DAY
        assert [point.value for point in line.points[-3:]] == [3, None, 9]
    # The newest of the two are of different days, so there is no sum of them.
    assert _facts(superuser)["Rated players"] == "unavailable"


def test_od26_the_open_provisional_ratings_do_not_open_the_rated_players(
    client: Client,
) -> None:
    """All staff see the provisional ones on the Ratings tab. Here they are part
    of a guarded number."""
    _store_each_total()
    user = _staff("clubs.view_club")
    client.force_login(user)

    page = _page(user)

    assert {row.title for row in page.facts} == {"Clubs"}
    assert {chart.title for chart in page.charts} == {"Totals, counted each day"}
    html = client.get(page_url("totals", TimeRange.DAY), headers=REFRESH)
    assert "rated" not in html.content.decode().lower()


# The builds of the data exports


def _builds(user: User, time_range: TimeRange = TimeRange.DAY) -> Any:
    [found] = _page(user, time_range).sections
    return found


def _run(metric: str, value: float, at: datetime, label: str = BUILD) -> None:
    Sample.objects.create(metric=metric, label=label, at=at, value=value)


def test_the_builds_of_the_data_exports(superuser: User) -> None:
    for at, succeeded in ((HOUR - timedelta(hours=1), 3), (HOUR - 3 * DAY, 10)):
        _run("tasks_ended", succeeded, at, "succeeded")
        _run("task_successes", succeeded, at)
        _run("task_failures", 1, at)
        _run("task_unfinished", 2, at)
        _run("task_seconds", 8, at)
        # Another task is not in it.
        _run("task_successes", 500, at, "config.ping")

    assert dict(_builds(superuser).context["rows"]) == {
        "Runs that ended without an error": "3",
        "Runs that failed": "1",
        "Runs that never finished": "2",
        "Average time of a run": "2 s",
    }
    week = dict(_builds(superuser, TimeRange.WEEK).context["rows"])
    assert (week["Runs that ended without an error"], week["Runs that failed"]) == (
        "13",
        "2",
    )


def test_no_build_in_the_range_is_zero_only_when_runs_were_counted(
    superuser: User,
) -> None:
    assert not _builds(superuser).available

    _run("tasks_ended", 0, HOUR - timedelta(hours=1), "succeeded")

    assert dict(_builds(superuser).context["rows"]) == {
        "Runs that ended without an error": "0",
        "Runs that failed": "0",
        "Runs that never finished": "0",
        "Average time of a run": "none ended",
    }


def test_the_builds_say_what_their_time_leaves_out(
    client: Client, superuser: User
) -> None:
    _run("tasks_ended", 0, HOUR - timedelta(hours=1), "succeeded")
    client.force_login(superuser)

    html = client.get(page_url("totals")).content.decode()

    assert "without the wait for the worker" in html
    assert "Today is not in it" not in html
