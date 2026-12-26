"""The community charts, GET /api/v1/insights/community (#722, #723, #733,
ADR 0153).

It reads the stored rows, never a match or a rating, and answers from the cache
until a release or a withdrawal clears it. Sign-in and no-store are in
``test_cs23_every_operation_...``. Made-up data only.
"""

import json
import logging
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.insights.community import (
    match_charts,
    monthly_charts,
    release_charts,
    weekly_charts,
    withdraw_chart,
)
from apps.insights.disclosure import CommunityChart
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import made_up_chart, matches, rated
from apps.matches.models import MatchFormat, RatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_replay
from config.api import api

pytestmark = pytest.mark.django_db

URL = "/api/v1/insights/community"
MONDAY = date(2026, 6, 29)
NEXT_MONDAY = date(2026, 7, 6)
WEEKLY = ReleaseCadence.WEEKLY
MONTHLY = ReleaseCadence.MONTHLY
HIDDEN = "Made-up hidden group"
FEWER = {"at_least": None, "fewer_than": 10}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def client() -> Client:
    client = Client()
    client.force_login(PlayerFactory.create().account)
    return client


def _charts(client: Client) -> list[dict[str, Any]]:
    response = client.get(URL)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    assert list(body) == ["charts"]
    charts: list[dict[str, Any]] = body["charts"]
    return charts


def _group(name: str, **values: Any) -> dict[str, Any]:
    """A group in the answer: every field that is not given is null."""
    return {
        "name": name,
        "rating_from": None,
        "rating_to": None,
        "count": None,
        "size": None,
        "median": None,
        "middle_low": None,
        "middle_high": None,
        **values,
    }


def _release(today: date = MONDAY) -> None:
    release_charts(WEEKLY, match_charts, today=today)


def _reads(client: Client, table: str) -> int:
    """How many queries of one request read ``table``."""
    with CaptureQueriesContext(connection) as captured:
        _charts(client)
    return sum(f'FROM "{table}"' in query["sql"] for query in captured)


@pytest.mark.django_db(transaction=True)
def test_a_published_chart_shows_its_rounded_groups(client: Client) -> None:
    matches(98, MONDAY)
    matches(39, MONDAY, format=MatchFormat.SINGLES)
    _release()

    months, weekdays, formats = _charts(client)

    assert formats == {
        "chart": "matches_by_format",
        "rating_format": None,
        "status": "published",
        "released_on": "2026-06-29",
        "methods_version": "1",
        "demonstration": False,
        "progress": None,
        "note": None,
        "groups": [
            _group("singles", count={"at_least": 30, "fewer_than": None}),
            _group("doubles", count={"at_least": 90, "fewer_than": None}),
        ],
    }
    assert months["chart"] == "matches_by_month"
    assert len(months["groups"]) == 12
    assert months["groups"][0] == _group("2025-07", count=FEWER)
    assert weekdays["chart"] == "matches_by_weekday"
    assert weekdays["groups"][0]["name"] == "monday"
    assert "137" not in client.get(URL).content.decode()


@pytest.mark.django_db(transaction=True)
def test_cs17_a_sparse_chart_shows_only_its_progress(client: Client) -> None:
    matches(37, MONDAY)
    _release()

    months, weekdays, _formats = _charts(client)

    assert months["status"] == "published"
    assert weekdays["status"] == "sparse"
    assert weekdays["groups"] == []
    assert weekdays["progress"] == {
        "so_far": {"at_least": 30, "fewer_than": None},
        "minimum": 100,
    }


def test_the_rating_spread_comes_first_in_both_formats(client: Client) -> None:
    for count, rating in ((23, 2.7), (34, 3.6), (18, 5.2)):
        rated(count, rating)
    rated(47, 3.1, RatingFormat.SINGLES)
    release_charts(WEEKLY, weekly_charts, today=MONDAY)

    charts = _charts(client)

    assert [(chart["chart"], chart["rating_format"]) for chart in charts] == [
        ("rating_spread", "singles"),
        ("rating_spread", "doubles"),
        ("matches_by_month", None),
        ("matches_by_weekday", None),
        ("matches_by_format", None),
    ]
    # The stored engine and parameter versions are not in the answer.
    assert charts[0] == {
        "chart": "rating_spread",
        "rating_format": "singles",
        "status": "sparse",
        "released_on": "2026-06-29",
        "methods_version": "1",
        "demonstration": True,
        "progress": {
            "so_far": {"at_least": 40, "fewer_than": None},
            "minimum": 50,
        },
        "note": None,
        "groups": [],
    }
    assert charts[1] == {
        "chart": "rating_spread",
        "rating_format": "doubles",
        "status": "published",
        "released_on": "2026-06-29",
        "methods_version": "1",
        "demonstration": True,
        "progress": None,
        "note": None,
        "groups": [
            _group(
                "2.0 to 3.0",
                rating_from=2.0,
                rating_to=3.0,
                count={"at_least": 20, "fewer_than": None},
            ),
            _group(
                "3.0 to 4.0",
                rating_from=3.0,
                rating_to=4.0,
                count={"at_least": 30, "fewer_than": None},
            ),
            _group(
                "4.0 to 8.0",
                rating_from=4.0,
                rating_to=8.0,
                count={"at_least": 10, "fewer_than": None},
            ),
        ],
    }


def _players(count: int, age: int, division: str, rating: float) -> None:
    rated(
        count,
        rating,
        birth_year=MONDAY.year - age - 1,
        birth_month=1,
        gender_division=division,
    )


def _details(client: Client) -> dict[tuple[str, str], dict[str, Any]]:
    release_charts(MONTHLY, monthly_charts, today=MONDAY)
    cache.clear()
    return {
        (chart["chart"], chart["rating_format"]): chart for chart in _charts(client)
    }


def test_the_charts_by_age_and_division_show_sizes_and_statistics(
    client: Client,
) -> None:
    _players(27, 22, "mens", 3.14)
    _players(31, 35, "womens", 3.65)
    _players(33, 45, "womens", 4.2)

    charts = _details(client)

    assert list(charts) == [
        ("ratings_by_age", "singles"),
        ("ratings_by_age", "doubles"),
        ("ratings_by_division", "singles"),
        ("ratings_by_division", "doubles"),
    ]
    shown = {
        "rating_format": "doubles",
        "status": "published",
        "released_on": "2026-06-29",
        "methods_version": "1",
        "demonstration": True,
        "progress": None,
    }
    small, large = {"size": "20 to 49"}, {"size": "50 to 99"}
    low = {"median": 3.1, "middle_low": 3.1, "middle_high": 3.1}
    middle = {"median": 3.7, "middle_low": 3.7, "middle_high": 3.7}
    high = {"median": 4.2, "middle_low": 4.2, "middle_high": 4.2}
    assert charts["ratings_by_age", "doubles"] == {
        "chart": "ratings_by_age",
        **shown,
        "note": None,
        "groups": [
            _group("18 to 29", **small, **low),
            _group("30 to 39", **small, **middle),
            _group("40 and over", **small, **high),
        ],
    }
    assert charts["ratings_by_division", "doubles"] == {
        "chart": "ratings_by_division",
        **shown,
        "note": "Players who hide their gender division are left out.",
        "groups": [
            _group("mens", **small, **low),
            _group("womens", **large, **{**high, "middle_low": 3.7}),
        ],
    }


@pytest.mark.parametrize(("men", "women"), [(24, 40), (40, 24), (0, 0)])
def test_cs17_a_sparse_detail_chart_gives_no_hint_of_which_group_was_short(
    client: Client, men: int, women: int
) -> None:
    _players(men, 22, "mens", 3.1)
    _players(women, 22, "womens", 3.1)
    make_replay()

    charts = _details(client)

    for name in ("ratings_by_age", "ratings_by_division"):
        assert charts[name, "doubles"] == {
            "chart": name,
            "rating_format": "doubles",
            "status": "sparse",
            "released_on": "2026-06-29",
            "methods_version": "1",
            "demonstration": True,
            "progress": None,
            "note": None,
            "groups": [],
        }


def test_a_release_from_before_the_rating_spread_is_still_served(
    client: Client,
) -> None:
    """Its groups have no band ends, and it holds no spread."""
    CommunityRelease.objects.create(
        cadence=WEEKLY,
        released_on=MONDAY,
        methods_version="1",
        charts=[
            {
                "chart": "matches_by_format",
                "rating_format": None,
                "demonstration": False,
                "groups": [
                    {"name": "singles", "count": FEWER},
                    {"name": "doubles", "count": {"at_least": 90, "fewer_than": None}},
                ],
                "note": None,
                "version": None,
                "status": "published",
            }
        ],
    )

    [chart] = _charts(client)

    assert chart["rating_format"] is None
    assert chart["groups"][0] == _group("singles", count=FEWER)


def test_the_description_says_who_counts_and_how_to_leave() -> None:
    paths = api.get_openapi_schema()["paths"]
    text = " ".join(paths[URL]["get"]["description"].split())

    assert "ranking_visibility" in text
    assert "next release" in text
    assert "No OPEN rating is live yet, so label these as not final." in text
    for part in (
        "age_group_visibility",
        "gender_division_visibility",
        "January 1",
        "once a month",
        "Show its note",
        "do not say which group",
        "does not mean that age or division causes",
    ):
        assert part in text


@pytest.mark.parametrize("schema", ["PrivacyIn", "PrivacyOut"])
def test_cs05_the_ranking_setting_says_it_leaves_community_stats(schema: str) -> None:
    fields = api.get_openapi_schema()["components"]["schemas"][schema]["properties"]

    assert "community stats" in fields["ranking_visibility"]["description"]
    # The area setting only decides the area rankings.
    assert "community stats" not in fields["area_ranking_visibility"]["description"]


@pytest.mark.parametrize("schema", ["PrivacyIn", "PrivacyOut"])
@pytest.mark.parametrize(
    ("setting", "chart"),
    [
        ("age_group_visibility", "ratings_by_age"),
        ("gender_division_visibility", "ratings_by_division"),
    ],
)
def test_cs05_a_detail_setting_says_which_chart_it_leaves(
    schema: str, setting: str, chart: str
) -> None:
    fields = api.get_openapi_schema()["components"]["schemas"][schema]["properties"]

    assert f"{chart} chart" in fields[setting]["description"]
    assert "from its next release" in fields[setting]["description"]


def test_before_the_first_release_the_list_is_empty(client: Client) -> None:
    matches(10, MONDAY)

    assert _charts(client) == []


@pytest.mark.django_db(transaction=True)
def test_a_release_and_a_withdrawal_clear_the_cached_answer(client: Client) -> None:
    assert _charts(client) == []

    _release()
    assert {chart["released_on"] for chart in _charts(client)} == {"2026-06-29"}

    _release(NEXT_MONDAY)
    assert {chart["released_on"] for chart in _charts(client)} == {"2026-07-06"}

    withdraw_chart(CommunityChart.MATCHES_BY_WEEKDAY)
    assert [chart["chart"] for chart in _charts(client)] == [
        "matches_by_month",
        "matches_by_format",
    ]


@pytest.mark.django_db(transaction=True)
def test_a_failed_release_leaves_the_answer(client: Client) -> None:
    matches(10, MONDAY)
    _release()
    before = _charts(client)

    def broken(today: date) -> Any:
        raise RuntimeError

    with pytest.raises(RuntimeError):
        release_charts(WEEKLY, broken, today=NEXT_MONDAY)

    assert _charts(client) == before
    cache.clear()
    assert _charts(client) == before


def test_it_reads_one_stored_row_whatever_the_number_of_matches(
    client: Client, django_assert_num_queries: Any
) -> None:
    _release()
    # The first request may do one-off work for the session.
    _charts(client)
    cache.clear()
    with CaptureQueriesContext(connection) as few:
        _charts(client)
    matches(40, MONDAY)
    cache.clear()

    with django_assert_num_queries(len(few)) as many:
        _charts(client)

    sql = [query["sql"] for query in many.captured_queries]
    assert sum('FROM "insights_communityrelease"' in query for query in sql) == 1
    assert not any("matches_" in query for query in sql)


def test_a_cached_answer_reads_no_release(client: Client) -> None:
    _release()
    assert _reads(client, "insights_communityrelease") == 1

    assert _reads(client, "insights_communityrelease") == 0


def test_cs22_the_large_enough_names_are_never_returned_cached_or_logged(
    client: Client,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_charts(
        WEEKLY,
        lambda today: [
            made_up_chart(CommunityChart.MATCHES_BY_FORMAT, large_enough=(HIDDEN,))
        ],
        today=MONDAY,
    )
    assert HIDDEN in json.dumps(CommunityRelease.objects.get().large_enough)
    cached: list[Any] = []
    store = cache.set

    def recording(key: str, value: Any, *args: Any, **kwargs: Any) -> Any:
        cached.append(value)
        return store(key, value, *args, **kwargs)

    monkeypatch.setattr(cache, "set", recording)

    with (
        caplog.at_level(logging.DEBUG),
        CaptureQueriesContext(connection) as captured,
    ):
        response = client.get(URL)

    assert [chart["chart"] for chart in response.json()["charts"]] == [
        "matches_by_format"
    ]
    assert "large_enough" not in response.content.decode()
    assert HIDDEN not in response.content.decode()
    assert any("matches_by_format" in str(value) for value in cached)
    assert HIDDEN not in str(cached)
    assert HIDDEN not in caplog.text
    assert not any("large_enough" in query["sql"] for query in captured)


def test_a_stored_chart_this_version_does_not_serve_is_left_out(
    client: Client,
) -> None:
    """A rolled back deploy can find a chart that a newer one released."""
    release_charts(
        ReleaseCadence.MONTHLY,
        lambda today: [
            made_up_chart(CommunityChart.PLAYERS_BY_STATE),
            made_up_chart(CommunityChart.MATCHES_BY_FORMAT),
        ],
        today=MONDAY,
    )

    assert [chart["chart"] for chart in _charts(client)] == ["matches_by_format"]


def test_the_charts_come_in_one_fixed_order(client: Client) -> None:
    release_charts(
        ReleaseCadence.MONTHLY,
        lambda today: [made_up_chart(CommunityChart.MATCHES_BY_MONTH)],
        today=MONDAY,
    )
    release_charts(
        WEEKLY,
        lambda today: [
            made_up_chart(CommunityChart.MATCHES_BY_FORMAT),
            made_up_chart(CommunityChart.MATCHES_BY_WEEKDAY),
        ],
        today=NEXT_MONDAY,
    )

    assert [(chart["chart"], chart["released_on"]) for chart in _charts(client)] == [
        ("matches_by_month", "2026-06-29"),
        ("matches_by_weekday", "2026-07-06"),
        ("matches_by_format", "2026-07-06"),
    ]
