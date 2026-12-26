"""When a community release is made, replaced, and withdrawn (#722, ADR 0153).

Made-up matches and charts only.
"""

import json
import logging
import threading
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.cache import cache
from django.db import connection, transaction

from apps.insights.community import (
    match_charts,
    period_start,
    release_charts,
    release_weekly_charts,
    withdraw_chart,
)
from apps.insights.disclosure import METHODS_VERSION, CommunityChart, Disclosure
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import made_up_chart, matches, stored
from apps.matches.models import MatchFormat

WEEKLY = ReleaseCadence.WEEKLY
MONTHLY = ReleaseCadence.MONTHLY
PREDICTIONS = ReleaseCadence.PREDICTIONS
MONDAY = date(2026, 6, 29)
SUNDAY = MONDAY + timedelta(days=6)
NEXT_MONDAY = MONDAY + timedelta(days=7)
HIDDEN = "Made-up hidden group"
MATCH_CHARTS = ["matches_by_month", "matches_by_weekday", "matches_by_format"]


class MadeUpError(Exception):
    pass


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _broken(today: date) -> Sequence[Disclosure]:
    match_charts(today)
    raise MadeUpError


def _states(today: date) -> Sequence[Disclosure]:
    """Two formats of one chart, and another chart, as later charts are."""
    return [
        made_up_chart(
            CommunityChart.RATING_SPREAD,
            rating_format=rating_format,
            large_enough=(HIDDEN,),
        )
        for rating_format in MatchFormat.values
    ] + [
        made_up_chart(CommunityChart.PLAYERS_BY_STATE, large_enough=("Ohio",)),
        made_up_chart(CommunityChart.UPSET_RATE),
    ]


def _names(release: CommunityRelease) -> list[str]:
    return [chart["chart"] for chart in release.charts]


# Periods


@pytest.mark.parametrize(
    ("cadence", "day", "start"),
    [
        (WEEKLY, MONDAY, MONDAY),
        (WEEKLY, SUNDAY, MONDAY),
        (WEEKLY, NEXT_MONDAY, NEXT_MONDAY),
        (WEEKLY, date(2027, 1, 1), date(2026, 12, 28)),
        (PREDICTIONS, SUNDAY, MONDAY),
        (PREDICTIONS, date(2027, 1, 1), date(2026, 12, 28)),
        (MONTHLY, date(2026, 6, 1), date(2026, 6, 1)),
        (MONTHLY, date(2026, 6, 30), date(2026, 6, 1)),
        (MONTHLY, date(2027, 1, 1), date(2027, 1, 1)),
    ],
)
def test_cs21_a_week_starts_on_monday_and_a_month_on_the_first(
    cadence: ReleaseCadence, day: date, start: date
) -> None:
    assert period_start(cadence, day) == start


@pytest.mark.django_db
def test_cs21_a_week_gets_one_release_and_the_next_one_replaces_it() -> None:
    matches(10, MONDAY)
    release_charts(WEEKLY, match_charts, today=MONDAY)
    first = stored()
    assert first.released_on == MONDAY
    matches(10, MONDAY)

    release_charts(WEEKLY, match_charts, today=SUNDAY)
    again = stored()
    assert (again.released_on, again.charts) == (MONDAY, first.charts)

    release_charts(WEEKLY, match_charts, today=NEXT_MONDAY)
    after = stored()
    assert after.pk == first.pk
    assert after.released_on == NEXT_MONDAY
    assert after.charts != first.charts


@pytest.mark.django_db
def test_cs21_a_clock_set_back_does_not_release_again() -> None:
    release_charts(WEEKLY, match_charts, today=NEXT_MONDAY)

    release_charts(WEEKLY, match_charts, today=MONDAY)

    assert stored().released_on == NEXT_MONDAY


@pytest.mark.django_db
def test_cs21_a_failed_run_keeps_the_last_release_and_can_be_repeated() -> None:
    matches(10, MONDAY)
    release_charts(WEEKLY, match_charts, today=MONDAY)
    last = stored()

    with pytest.raises(MadeUpError):
        release_charts(WEEKLY, _broken, today=NEXT_MONDAY)

    kept = stored()
    assert (kept.released_on, kept.charts) == (last.released_on, last.charts)

    next_day = NEXT_MONDAY + timedelta(days=1)
    release_charts(WEEKLY, match_charts, today=next_day)
    assert stored().released_on == next_day


@pytest.mark.django_db
def test_cs21_a_monthly_run_leaves_the_weekly_release_alone() -> None:
    release_charts(WEEKLY, match_charts, today=MONDAY)
    release_charts(MONTHLY, _states, today=MONDAY)
    release_charts(MONTHLY, match_charts, today=date(2026, 6, 30))

    assert _names(stored(MONTHLY))[0] == "rating_spread"
    release_charts(MONTHLY, match_charts, today=date(2026, 7, 1))

    assert stored(MONTHLY).released_on == date(2026, 7, 1)
    assert stored().released_on == MONDAY
    assert _names(stored()) == MATCH_CHARTS


@pytest.mark.django_db
def test_a_build_that_gives_nothing_keeps_the_last_release() -> None:
    release_charts(WEEKLY, match_charts, today=MONDAY)

    release_charts(WEEKLY, lambda today: None, today=NEXT_MONDAY)

    assert stored().released_on == MONDAY
    assert _names(stored()) == MATCH_CHARTS


@pytest.mark.django_db
def test_the_weekly_release_is_dated_by_the_utc_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    late = datetime(2026, 7, 5, 23, 59, tzinfo=UTC)
    monkeypatch.setattr("apps.insights.community.timezone.now", lambda: late)

    release_weekly_charts()

    assert stored().released_on == SUNDAY
    assert _names(stored()) == ["rating_spread", "rating_spread", *MATCH_CHARTS]


# What is stored and logged


@pytest.mark.django_db
def test_cs22_a_release_stores_no_exact_count_and_logs_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    matches(137, MONDAY)

    with caplog.at_level(logging.DEBUG, logger="apps.insights"):
        release_charts(WEEKLY, match_charts, today=MONDAY)
        release_charts(WEEKLY, match_charts, today=SUNDAY)

    release = stored()
    assert "130" in json.dumps(release.charts)
    assert "137" not in json.dumps([release.charts, release.large_enough])
    assert release.methods_version == METHODS_VERSION
    assert release.large_enough == {}
    assert [record.getMessage() for record in caplog.records] == [
        "Community charts released.",
        "Community charts already released for this period.",
    ]


@pytest.mark.django_db
def test_cs22_the_large_enough_names_are_kept_apart_from_the_charts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="apps.insights"):
        release_charts(MONTHLY, _states, today=MONDAY)

    release = stored(MONTHLY)
    assert release.large_enough == {
        "rating_spread:singles": [HIDDEN],
        "rating_spread:doubles": [HIDDEN],
        "players_by_state": ["Ohio"],
    }
    assert HIDDEN not in json.dumps(release.charts)
    assert "large_enough" not in json.dumps(release.charts)
    assert HIDDEN not in caplog.text


# Withdrawing a chart


@pytest.mark.django_db
def test_cs21_a_withdrawn_chart_is_deleted_until_the_next_period() -> None:
    release_charts(MONTHLY, _states, today=MONDAY)

    assert withdraw_chart(CommunityChart.RATING_SPREAD) is True

    release = stored(MONTHLY)
    assert _names(release) == ["players_by_state", "upset_rate"]
    assert release.large_enough == {"players_by_state": ["Ohio"]}
    assert release.released_on == MONDAY

    release_charts(MONTHLY, _states, today=date(2026, 6, 30))
    assert "rating_spread" not in _names(stored(MONTHLY))

    release_charts(MONTHLY, _states, today=date(2026, 7, 1))
    assert "rating_spread" in _names(stored(MONTHLY))


@pytest.mark.django_db
def test_cs21_withdrawing_a_chart_leaves_the_other_releases_alone() -> None:
    release_charts(WEEKLY, match_charts, today=MONDAY)
    release_charts(MONTHLY, _states, today=MONDAY)

    assert withdraw_chart(CommunityChart.MATCHES_BY_WEEKDAY) is True

    assert _names(stored()) == ["matches_by_month", "matches_by_format"]
    assert len(stored(MONTHLY).charts) == 4


@pytest.mark.django_db
def test_a_chart_no_release_has_cannot_be_withdrawn() -> None:
    assert withdraw_chart(CommunityChart.MATCHES_BY_MONTH) is False
    release_charts(WEEKLY, match_charts, today=MONDAY)
    assert withdraw_chart(CommunityChart.MATCHES_BY_MONTH) is True

    assert withdraw_chart(CommunityChart.MATCHES_BY_MONTH) is False
    assert withdraw_chart(CommunityChart.RATING_SPREAD) is False


# Two runs at once


def _wait_for_a_lock_waiter() -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks "
                "WHERE locktype = 'advisory' AND NOT granted "
                "AND database = "
                "(SELECT oid FROM pg_database WHERE datname = current_database())"
            )
            row = cursor.fetchone()
        if row is not None and row[0]:
            return
        time.sleep(0.02)
    pytest.fail("The second run did not wait for the lock.")


@pytest.mark.django_db(transaction=True)
def test_cs21_a_run_that_waited_sees_the_release_made_meanwhile() -> None:
    built: list[date] = []
    errors: list[BaseException] = []

    def build(today: date) -> Sequence[Disclosure]:
        built.append(today)
        return match_charts(today)

    def run() -> None:
        try:
            release_charts(WEEKLY, build, today=SUNDAY)
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    second = threading.Thread(target=run)
    with transaction.atomic():
        release_charts(WEEKLY, match_charts, today=MONDAY)
        second.start()
        _wait_for_a_lock_waiter()
    second.join(timeout=20)

    assert not second.is_alive()
    assert errors == []
    assert built == []
    assert stored().released_on == MONDAY


@pytest.mark.django_db(transaction=True)
def test_a_withdrawal_waits_for_a_run_and_removes_its_chart() -> None:
    withdrawn: list[bool] = []

    def run() -> None:
        try:
            withdrawn.append(withdraw_chart(CommunityChart.MATCHES_BY_MONTH))
        finally:
            connection.close()

    second = threading.Thread(target=run)
    with transaction.atomic():
        release_charts(WEEKLY, match_charts, today=MONDAY)
        second.start()
        _wait_for_a_lock_waiter()
    second.join(timeout=20)

    assert withdrawn == [True]
    assert "matches_by_month" not in _names(stored())
