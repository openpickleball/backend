"""The Ratings tab: whether live updates and replays keep up (#812, ADR 0165:
OD3, OD6, OD9, OD12, OD19, OD21, OD26). Made-up data only."""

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
from apps.charts.components import ChartKind, TimeChart, Unit
from apps.operations import activity, rating_health, thresholds
from apps.operations.collectors import TASK_FAILURES, TASK_SECONDS, TASK_SUCCESSES
from apps.operations.dashboard import Drawn, HistoryChart, View, draw_charts
from apps.operations.models import DailySample, ReleaseKind, ReleaseMarker, Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import REFRESH, page_url
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import REPLAY_REASONS, RatingReplayRequest, ReplayReason
from apps.ratings.services import recompute_ratings
from apps.ratings.tests.factories import make_history, make_replay, make_state
from config import operations, scheduled_jobs
from config.celery import HEARTBEAT_CACHE_KEY
from config.task_counters import UPDATE_RATINGS, WAIT_LABELS

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 11, 12, 2, 30, tzinfo=UTC)
TODAY = date(2026, 3, 11)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
VIEW_MATCH = "matches.view_match"
VIEW_PLAYER = "players.view_player"


@pytest.fixture(autouse=True)
def _world(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    monkeypatch.setattr(operations, "broker_queue_sizes", dict)
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(minutes=3))
    yield
    cache.clear()


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True, mfa=True)
    return account


def _granted(account: User, *permissions: str) -> User:
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return User.objects.get(pk=account.pk)


def _view(user: User, time_range: TimeRange = TimeRange.WEEK, **kwargs: Any) -> View:
    return View(user, time_range, now=NOW, **kwargs)


def _fact(user: User, title: str) -> str:
    [tab] = [tab for tab in TABS if tab.slug == "ratings"]
    return {row.title: row.value.text for row in tab.read_facts(_view(user))}[title]


def _sample(metric: str, value: float, at: datetime, label: str = "") -> None:
    Sample.objects.create(metric=metric, label=label, value=value, at=at)


def _daily(metric: str, value: float, day: date) -> None:
    DailySample.objects.create(
        metric=metric,
        day=day,
        minimum=value,
        average=value,
        maximum=value,
        last=value,
        samples=1,
    )


def _values(chart: TimeChart) -> dict[str, list[float | None]]:
    return {one.label: [point.value for point in one.points] for one in chart.series}


# Facts


def test_the_unrated_matches_come_from_the_newest_hourly_sample(staff: User) -> None:
    for hour, count, age in ((9, 7, 60), (11, 3, 7200)):
        at = datetime(2026, 3, 11, hour, tzinfo=UTC)
        _sample("unrated_matches", count, at)
        _sample("oldest_unrated_age", age, at)

    assert _fact(staff, "Unrated matches") == (
        "3, the oldest recorded 2\xa0hours before (read in the hour from 11:00 UTC)"
    )


def test_no_unrated_match_is_said_as_such(staff: User) -> None:
    _sample("unrated_matches", 0, NOW.replace(minute=0, second=0))
    _sample("oldest_unrated_age", 0, NOW.replace(minute=0, second=0))

    text = _fact(staff, "Unrated matches")

    assert text == "none (read in the hour from 12:00 UTC)"


def test_an_old_sample_of_the_unrated_matches_is_not_known(staff: User) -> None:
    assert _fact(staff, "Unrated matches") == "not known"

    _sample("unrated_matches", 3, datetime(2026, 3, 11, 9, tzinfo=UTC))

    assert _fact(staff, "Unrated matches") == "not known"


def test_the_snapshot_shows_its_sampled_size_and_its_last_change(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.ratings import freshness

    assert _fact(staff, "Engine snapshot") == "none yet"

    found = freshness.rating_freshness()
    changed = freshness.RatingFreshness(
        status="ok",
        last_rating_update_at=NOW - 2 * HOUR,
        oldest_pending_age_seconds=None,
        spec_version=found.spec_version,
        engine_version=found.engine_version,
        last_replay_as_of=None,
        last_replay_config_version=None,
    )
    monkeypatch.setattr(rating_health, "rating_freshness", lambda: changed)
    last = "last changed 2026-03-11 10:02 UTC (2\xa0hours ago)"
    assert _fact(staff, "Engine snapshot") == f"size not known, {last}"

    _sample("engine_snapshot_size", 2_700_000, datetime(2026, 3, 11, 12, tzinfo=UTC))
    assert _fact(staff, "Engine snapshot") == (
        f"up to 2.7 MB (read in the hour from 12:00 UTC), {last}"
    )


def test_the_replay_requests_that_wait_are_one_total(staff: User) -> None:
    assert _fact(staff, "Replay requests waiting") == "0"
    for reason in (ReplayReason.DISPUTE, ReplayReason.HOLD):
        RatingReplayRequest.objects.create(earliest_date=TODAY, reason=reason)

    assert _fact(staff, "Replay requests waiting") == "2"


def test_the_last_percentile_refresh_is_the_last_success_of_its_entry(
    staff: User,
) -> None:
    entry = "refresh-rating-percentiles"
    assert _fact(staff, "Last percentile refresh") == "none known"

    cache.set(scheduled_jobs.since_key(entry), (NOW - 9 * HOUR, False))
    assert _fact(staff, "Last percentile refresh") == "none known"

    scheduled_jobs.record_success(entry, NOW - HOUR)
    assert (
        _fact(staff, "Last percentile refresh")
        == "2026-03-11 11:02 UTC (1\xa0hour ago)"
    )


def test_the_facts_that_stay_as_they_were(staff: User) -> None:
    assert _fact(staff, "Latest rating change") == "No ratings yet"
    assert _fact(staff, "Provisional ratings") == "none"
    player = PlayerFactory.create()
    make_history(player, created_at=NOW - HOUR)
    make_state(player, rating_format="singles")

    assert (
        _fact(staff, "Latest rating change") == "2026-03-11 11:02 UTC (1\xa0hour ago)"
    )
    assert _fact(staff, "Provisional ratings") == "Singles 1"


# Charts


def _drawn(user: User, id: str, time_range: TimeRange = TimeRange.WEEK) -> TimeChart:
    [chart] = [
        one
        for one in draw_charts(rating_health.CHARTS, _view(user, time_range))
        if one.id == id
    ]
    return chart


def test_p50_and_p95_of_the_waits_come_from_the_counts_in_ranges(staff: User) -> None:
    at = datetime(2026, 3, 11, 10, tzinfo=UTC)
    counts = {"to_5000ms": 90, "to_300000ms": 10}
    for label in WAIT_LABELS:
        _sample("rating_waits", counts.get(label, 0), at, label)

    chart = _drawn(staff, "rating-waits")

    assert chart.unit == Unit.SECONDS
    values = {
        name: [value for value in line if value is not None]
        for name, line in _values(chart).items()
    }
    # 50 of the 90 in the first 5 seconds, and 5 of the 10 from 2 to 5 minutes.
    assert values == {
        "about p50": [pytest.approx(5 * 50 / 90)],
        "about p95": [pytest.approx(210)],
    }


def test_the_waits_say_that_replays_are_not_in_them() -> None:
    [chart] = [one for one in rating_health.CHARTS if one.id == "rating-waits"]

    assert "without matches that a replay rated" in chart.title


def test_the_delay_has_the_limit_of_the_public_status(
    staff: User, settings: Any
) -> None:
    settings.OPEN_RATING_DELAY_THRESHOLD_SECONDS = 1234

    threshold = _drawn(staff, "rating-delay").threshold

    assert threshold is not None
    assert threshold.value == 1234


def test_od6_provisional_and_settled_ratings_are_named_by_format(staff: User) -> None:
    user = _granted(staff, VIEW_PLAYER)
    for id in ("provisional-ratings", "settled-ratings"):
        assert [one.label for one in _drawn(user, id).series] == ["Singles", "Doubles"]


# Replays


def test_the_newest_replays_show_their_versions_and_no_count_or_reason(
    client: Client, staff: User
) -> None:
    make_replay(
        created_at=NOW - HOUR,
        as_of=date(2026, 3, 10),
        engine_version="1.2.3",
        spec_version="7",
        config_version="1.0.9",
        params_version="v2",
        config_fingerprint="abcdefabcdefabcd",
        matches_considered=54_321,
        matches_counted=43_219,
        reasons=["dispute"],
        duration=timedelta(seconds=2.5),
        net_rating_created={"doubles": 0.7654},
    )
    client.force_login(staff)

    html = client.get(page_url("ratings", TimeRange.DAY)).content.decode()

    section = html[html.index('id="ops-replays"') :]
    row = re.findall(r"<td>(.*?)</td>", section[: section.index("</table>")])
    assert row == [
        "2026-03-11 11:02 UTC",
        "2026-03-10",
        "1.2.3",
        "7",
        "1.0.9",
        "v2",
        "abcdefabcdefabcd",
        "2.50 s",
    ]
    for hidden in ("54321", "54,321", "43,219", "0.7654", "isput"):
        assert hidden not in html


def _run_times(user: User, time_range: TimeRange = TimeRange.WEEK) -> TimeChart:
    chart: TimeChart = rating_health.run_times(_view(user, time_range))["chart"]
    return chart


def test_the_run_time_is_the_longest_replay_of_each_utc_day(staff: User) -> None:
    yesterday = datetime(2026, 3, 10, tzinfo=UTC)
    for at, seconds in (
        (yesterday, 3.0),
        (yesterday + timedelta(hours=23, minutes=59), 9.0),
        (NOW, 2.0),
        # Stored before OPEN measured it.
        (yesterday - 2 * DAY, None),
        # Before the first of the seven days.
        (yesterday - 6 * DAY, 99.0),
    ):
        duration = None if seconds is None else timedelta(seconds=seconds)
        make_replay(created_at=at, duration=duration)

    chart = _run_times(staff)

    assert chart.kind == ChartKind.STACKED_BARS
    assert _values(chart) == {"Longest replay": [None] * 5 + [9.0, 2.0]}
    assert chart.series[0].points[-1].at == datetime(2026, 3, 11, tzinfo=UTC)


@pytest.mark.parametrize(
    ("time_range", "days"),
    [
        (TimeRange.DAY, 7),
        (TimeRange.WEEK, 7),
        (TimeRange.MONTH, 30),
        (TimeRange.YEAR, 397),
    ],
)
def test_the_days_follow_the_time_range_but_are_at_least_seven(
    staff: User, time_range: TimeRange, days: int
) -> None:
    assert len(_run_times(staff, time_range).series[0].points) == days
    by_reason = rating_health.by_reason(_view(staff, time_range))["chart"]
    assert len(by_reason.series[0].points) == days


# Why they ran


def test_every_reason_is_in_one_group() -> None:
    grouped = [name for _, names in rating_health.REASON_GROUPS for name in names]

    assert sorted(grouped) == sorted(REPLAY_REASONS)
    assert len(rating_health.REASON_GROUPS) <= 6


def test_a_replay_counts_once_in_each_group_of_its_reasons(staff: User) -> None:
    for reasons in (
        ["edit", "void"],
        ["late", "void"],
        ["recompute"],
        None,
    ):
        make_replay(created_at=NOW - DAY, reasons=reasons)
    make_replay(created_at=NOW, reasons=["scheduled"])

    found = rating_health.by_reason(_view(staff))

    chart = found["chart"]
    # A day without a replay is zero, not a gap.
    assert _values(chart) == {
        "Voided or corrected": [0, 0, 0, 0, 0, 2, 0],
        "Disputed, held, or released": [0] * 7,
        "Late match": [0, 0, 0, 0, 0, 1, 0],
        "Live update could not rate it": [0] * 7,
        "Scheduled": [0, 0, 0, 0, 0, 0, 1],
        "Run by hand": [0, 0, 0, 0, 0, 1, 0],
    }
    assert found["without_reason"] == 1


def test_the_longest_replay_of_each_day_shows_its_size(staff: User) -> None:
    for days in range(12):
        make_replay(
            created_at=NOW - days * DAY,
            duration=timedelta(seconds=days + 1),
            matches_considered=2000,
            matches_counted=1900,
        )
    make_replay(
        created_at=NOW - HOUR,
        duration=timedelta(seconds=0.5),
        matches_considered=1,
        matches_counted=1,
    )

    rows = rating_health.by_reason(_view(staff, TimeRange.MONTH))["longest"]

    assert [row.day for row in rows] == [TODAY - days * DAY for days in range(10)]
    assert rows[0] == rating_health.LongestReplay(
        day=TODAY,
        considered="2,000",
        counted="1,900",
        run_time="1 s",
        per_thousand="500 ms",
    )


def test_a_replay_without_a_run_time_or_matches_has_no_rate(staff: User) -> None:
    make_replay(created_at=NOW, duration=None)
    make_replay(
        created_at=NOW - DAY,
        duration=timedelta(seconds=1),
        matches_considered=0,
        matches_counted=0,
    )

    today, yesterday = rating_health.by_reason(_view(staff))["longest"]

    assert (today.run_time, today.per_thousand) == ("not recorded", "")
    assert (yesterday.run_time, yesterday.per_thousand) == ("1 s", "")


@pytest.mark.parametrize("granted", [False, True])
def test_od26_the_reasons_and_sizes_need_view_match(
    client: Client, staff: User, granted: bool
) -> None:
    make_replay(created_at=NOW, reasons=["dispute"], matches_considered=54_321)
    client.force_login(_granted(staff, VIEW_MATCH) if granted else staff)

    html = client.get(page_url("ratings", TimeRange.WEEK)).content.decode()

    for text in ("54,321", "Replays by reason and size", "Disputed, held"):
        assert (text in html) is granted, text


# When to redesign the updates (#703)


def _points(user: User) -> dict[str, tuple[str, str]]:
    rows = rating_health.redesign(_view(user))["rows"]
    return {row.title: (row.now, row.word) for row in rows}


def _updates(succeeded: int, failed: int, seconds: float) -> None:
    at = datetime(2026, 3, 10, 9, tzinfo=UTC)
    for metric, value in (
        (TASK_SUCCESSES, succeeded),
        (TASK_FAILURES, failed),
        (TASK_SECONDS, seconds),
    ):
        _sample(metric.name, value, at, UPDATE_RATINGS)
        _sample(metric.name, 1000, at, "config.ping")


@pytest.mark.parametrize(
    ("value", "word"), [(4999, "below"), (5000, "reached"), (5001, "reached")]
)
def test_the_players_against_their_point(staff: User, value: int, word: str) -> None:
    _daily("players_total", 1, date(2026, 3, 2))
    _daily("players_total", value, date(2026, 3, 9))
    user = _granted(staff, VIEW_PLAYER)

    assert _points(user)["Players"] == (f"{value:,}", word)


@pytest.mark.parametrize(("value", "word"), [(24_999, "below"), (25_000, "reached")])
def test_the_counted_matches_against_their_point(
    staff: User, value: int, word: str
) -> None:
    _daily("counted_matches", value, TODAY - DAY)
    user = _granted(staff, VIEW_MATCH)

    assert _points(user)["Counted matches"] == (f"{value:,}", word)


@pytest.mark.parametrize(
    ("seconds", "text", "word"), [(9.9, "990 ms", "below"), (10, "1 s", "reached")]
)
def test_the_average_live_update_of_a_week_against_its_point(
    staff: User, seconds: float, text: str, word: str
) -> None:
    _updates(succeeded=8, failed=2, seconds=seconds)

    title = "Average run time of a live update, 7 days"
    assert _points(staff)[title] == (text, word)


def test_whether_ratings_are_delayed_now(
    staff: User, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    settings.OPEN_RATING_DELAY_THRESHOLD_SECONDS = 600
    recompute_ratings()
    request = RatingReplayRequest.objects.create(
        earliest_date=TODAY, reason=ReplayReason.VOID
    )
    RatingReplayRequest.objects.filter(pk=request.pk).update(
        created_at=NOW - timedelta(seconds=600)
    )
    assert _points(staff)["Ratings now"] == ("On time", "below")

    RatingReplayRequest.objects.filter(pk=request.pk).update(
        created_at=NOW - timedelta(seconds=601)
    )
    assert _points(staff)["Ratings now"] == ("Delayed", "reached")


def test_an_old_total_or_none_is_not_known(staff: User) -> None:
    recompute_ratings()
    user = _granted(staff, VIEW_PLAYER, VIEW_MATCH)
    _daily("players_total", 9000, date(2026, 2, 23))
    _daily("counted_matches", 90_000, TODAY - 3 * DAY)

    points = _points(user)

    assert points.pop("Ratings now") == ("On time", "below")
    assert set(points.values()) == {("", "not known")}
    assert len(points) == 3


def test_a_failed_read_hides_no_other_row(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise ConnectionError("made-up host")

    monkeypatch.setattr(rating_health, "rating_freshness", fail)
    _updates(succeeded=1, failed=0, seconds=3)

    points = _points(staff)

    assert points["Ratings now"] == ("", "not known")
    assert points["Average run time of a live update, 7 days"] == ("3 s", "reached")


@pytest.mark.parametrize(
    ("permissions", "titles"),
    [
        ((), ()),
        ((VIEW_PLAYER,), ("Players",)),
        ((VIEW_MATCH,), ("Counted matches",)),
        ((VIEW_PLAYER, VIEW_MATCH), ("Players", "Counted matches")),
    ],
)
def test_od26_a_guarded_row_is_neither_shown_nor_read_nor_hinted_at(
    client: Client,
    staff: User,
    permissions: tuple[str, ...],
    titles: tuple[str, ...],
) -> None:
    _daily("players_total", 4321, date(2026, 3, 9))
    _daily("counted_matches", 23_456, TODAY)
    user = _granted(staff, *permissions)
    client.force_login(user)

    with CaptureQueriesContext(connection) as queries:
        points = _points(user)
    # A request empties the log of the queries.
    sql = "\n".join(query["sql"] for query in queries)
    html = client.get(page_url("ratings", TimeRange.DAY)).content.decode()
    section = html[html.index("When to redesign rating updates") :]
    section = section[: section.index("</div>")]

    guarded = {
        "Players": ("players_total", ">4,321<", ">5,000<"),
        "Counted matches": ("counted_matches", ">23,456<", ">25,000<"),
    }
    for title, (metric, value, limit) in guarded.items():
        shown = title in titles
        assert (title in points) is shown
        assert (f"'{metric}'" in sql) is shown
        for text in (title, value, limit):
            assert (text in section) is shown, text
    assert "memory" in section


def test_the_points_are_those_of_the_issue() -> None:
    assert thresholds.REDESIGN_PLAYERS == 5000
    assert thresholds.REDESIGN_COUNTED_MATCHES == 25_000
    assert timedelta(seconds=1) == thresholds.REDESIGN_UPDATE_TIME


# Version markers


def _labels(user: User, time_range: TimeRange = TimeRange.WEEK) -> list[str]:
    return [m.label for m in _run_times(user, time_range).markers]


@pytest.mark.parametrize(
    ("change", "label"),
    [
        ({"params_version": "v2"}, "Ratings: parameters v2"),
        ({"params_version": None}, "Ratings: parameters not named"),
        ({"engine_version": "9.9.0"}, "Ratings: engine 9.9.0"),
        ({"spec_version": "8"}, "Ratings: spec 8"),
        ({"config_version": "3.0.0"}, "Ratings: config 3.0.0"),
        (
            {"config_fingerprint": "abcdef0123456789"},
            "Ratings: config fingerprint abcdef0123456789",
        ),
        (
            {
                "engine_version": "1.2.0",
                "params_version": "v2",
                "config_fingerprint": "abcdef0123456789",
            },
            "Ratings: engine 1.2.0, parameters v2",
        ),
    ],
)
def test_a_replay_with_other_versions_is_marked(
    staff: User, change: dict[str, Any], label: str
) -> None:
    make_replay(created_at=NOW - 3 * DAY)
    make_replay(created_at=NOW - 2 * DAY, **change)
    make_replay(created_at=NOW - DAY, **change)

    [marker] = _run_times(staff).markers

    assert (marker.at, marker.label) == (NOW - 2 * DAY, label)


def test_neither_the_first_replay_nor_an_equal_one_is_marked(staff: User) -> None:
    make_replay(created_at=NOW - 2 * DAY)
    make_replay(created_at=NOW - DAY, reasons=["late"], matches_considered=99)

    assert _labels(staff) == []


def test_a_parameter_set_that_gets_a_name_is_marked(staff: User) -> None:
    make_replay(created_at=NOW - 2 * DAY, params_version=None)
    make_replay(created_at=NOW - DAY, params_version="v1")

    assert _labels(staff) == ["Ratings: parameters v1"]


def test_a_change_before_the_range_is_not_shown_and_the_next_is_compared_with_it(
    staff: User,
) -> None:
    make_replay(created_at=NOW - 40 * DAY)
    make_replay(created_at=NOW - 20 * DAY, params_version="v2")
    make_replay(created_at=NOW - 2 * DAY, params_version="v2")

    assert _labels(staff) == []
    assert _labels(staff, TimeRange.MONTH) == ["Ratings: parameters v2"]


def test_the_activity_tab_shows_the_same_changes_of_the_engine(staff: User) -> None:
    """Both follow the time of a replay, not its row id."""
    make_replay(created_at=NOW - DAY, engine_version="1.2.0")
    make_replay(created_at=NOW - 3 * DAY, engine_version="1.1.0")
    make_replay(created_at=NOW - 2 * DAY, engine_version="1.1.0", params_version="v9")

    assert [(m.at, m.label) for m in _run_times(staff).markers] == [
        (NOW - 2 * DAY, "Ratings: parameters v9"),
        (NOW - DAY, "Ratings: engine 1.2.0, parameters v1"),
    ]
    assert [(e.at, e.text) for e in activity._engine_changes(NOW - 9 * DAY)] == [
        (NOW - DAY, "Engine 1.2.0, before 1.1.0")
    ]


def test_every_chart_of_the_tab_marks_versions_and_releases(staff: User) -> None:
    ReleaseMarker.objects.create(kind=ReleaseKind.WEB, value="1.2.3", at=NOW - 3 * DAY)
    make_replay(created_at=NOW - 3 * DAY)
    make_replay(created_at=NOW - 2 * DAY, params_version="v2")
    at = datetime(2026, 3, 8, tzinfo=UTC)
    user = _granted(staff, VIEW_MATCH, VIEW_PLAYER)
    view = _view(user)
    _sample("rating_delay", 1, at)

    charts = draw_charts(rating_health.CHARTS, view)
    charts += [
        rating_health.run_times(view)["chart"],
        rating_health.by_reason(view)["chart"],
    ]

    assert len(charts) == 11
    for chart in charts:
        assert [m.label for m in chart.markers] == [
            "Release 1.2.3",
            "Ratings: parameters v2",
        ], chart.id


def test_markers_that_cannot_be_read_leave_the_charts(
    staff: User, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail() -> None:
        raise ConnectionError("made-up host")

    ReleaseMarker.objects.create(kind=ReleaseKind.WEB, value="1.2.3", at=NOW - 3 * DAY)
    monkeypatch.setattr(rating_health, "version_changes", fail)
    make_replay(created_at=NOW, duration=timedelta(seconds=1))

    chart = _drawn(staff, "unrated-matches")

    assert chart.available
    assert [marker.label for marker in chart.markers] == ["Release 1.2.3"]
    assert _run_times(staff).available
    assert "made-up host" not in caplog.text


# The page as a whole


def test_every_chart_and_section_is_drawn_empty_and_with_a_refresh(
    client: Client,
) -> None:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    for headers in ({}, REFRESH):
        for time_range in TimeRange:
            url = page_url("ratings", time_range)
            html = client.get(url, headers=headers).content.decode()
            assert "unavailable" not in html
            assert "These are demonstration ratings." in html


def test_no_chart_of_the_tab_hides_who_may_see_it() -> None:
    """No ``Drawn`` opens a guarded count to all staff."""
    for chart in rating_health.CHARTS:
        assert isinstance(chart, HistoryChart)
        drawn = chart.drawn
        assert drawn is None or (isinstance(drawn, Drawn) and not drawn.seen_by)
