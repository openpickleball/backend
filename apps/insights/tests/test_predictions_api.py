"""How predictions turned out, at /api/v1/insights/predictions: in the
published evaluation (#724) and in OPEN's own matches (#735, ADR 0164).

The fixed table must equal the published report, so the report's own rows
are kept here as they were published and parsed. OPEN's own results are read
from their last release. Made-up Accounts and matches only.
"""

import secrets
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection, models
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.insights import community, published_predictions
from apps.insights.community import (
    match_charts,
    prediction_charts,
    release_charts,
    withdraw_chart,
)
from apps.insights.disclosure import CommunityChart
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import predicted_matches
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.tests.factories import PlayerFactory
from apps.ratings.engine_adapter import load_config
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

PATH = "/api/v1/insights/predictions"
COMMIT = "27c4916f2eaa916f274418b69de5faf6b94db70a"
EVALUATION = f"https://github.com/openpickleball/evaluation/blob/{COMMIT}"

# Copied from the report, section "2. Calibration", at COMMIT. Never edit a
# value here by hand: copy the rows again when a new report is published.
REPORT_ROWS = """\
| 0.1 to 0.2 | 0.146 | 0.200 [0.000, 0.600] | 5 |
| 0.2 to 0.3 | 0.265 | 0.231 [0.064, 0.407] | 26 |
| 0.3 to 0.4 | 0.365 | 0.311 [0.163, 0.450] | 45 |
| 0.4 to 0.5 | 0.450 | 0.450 [0.313, 0.575] | 80 |
| 0.5 to 0.6 | 0.555 | 0.531 [0.435, 0.656] | 64 |
| 0.6 to 0.7 | 0.638 | 0.644 [0.529, 0.783] | 45 |
| 0.7 to 0.8 | 0.739 | 0.800 [0.600, 0.947] | 15 |
| 0.8 to 0.9 | 0.857 | 1.000 [1.000, 1.000] | 3 |
| 0.9 to 1.0 | 0.935 | 1.000 [1.000, 1.000] | 2 |
"""


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def account() -> Any:
    return PlayerFactory.create().account


@pytest.fixture
def client(account: Any) -> Client:
    return signed_in(account)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def answer(client: Client) -> dict[str, Any]:
    response = client.get(PATH)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def published_groups() -> list[dict[str, float]]:
    """The report's rows, as the values of a group in the answer."""
    groups = []
    for row in REPORT_ROWS.splitlines():
        edges, predicted, observed, matches = row.strip("| ").split(" | ")
        chance_from, chance_to = edges.split(" to ")
        win_rate, interval = observed.split(" ", maxsplit=1)
        low, high = interval.strip("[]").split(", ")
        groups.append(
            {
                "chance_from": float(chance_from),
                "chance_to": float(chance_to),
                "predicted_chance": float(predicted),
                "win_rate": float(win_rate),
                "win_rate_low": float(low),
                "win_rate_high": float(high),
                "matches_count": int(matches),
            }
        )
    return groups


# The published values


def test_the_groups_equal_the_published_report(client: Client) -> None:
    groups = [
        {name: value for name, value in group.items() if name != "small"}
        for group in answer(client)["groups"]
    ]

    assert groups == published_groups()


def test_the_match_count_is_the_groups_total(client: Client) -> None:
    body = answer(client)

    assert body["matches_count"] == 285
    assert sum(group["matches_count"] for group in published_groups()) == 285


def test_groups_under_20_matches_are_marked_small(client: Client) -> None:
    body = answer(client)

    assert body["small_group_matches"] == 20
    assert [g["matches_count"] for g in body["groups"] if g["small"]] == [5, 15, 3, 2]


# What the results cover


def test_the_loaded_settings_are_not_the_ones_the_report_tested() -> None:
    """``production_configuration`` and the limit about settings stay true."""
    assert not published_predictions.PRODUCTION_CONFIGURATION
    loaded = load_config()
    assert "e0430f2abfbe59de" not in {
        loaded.fingerprint(),
        loaded.parameter_fingerprint(),
    }


def test_the_answer_says_what_it_covers_and_its_limits(client: Client) -> None:
    body = answer(client)
    del body["groups"]
    # OPEN's own results are apart from the evaluation's.
    del body["live_predictions"], body["upset_rate"]

    assert body == {
        "demonstration": True,
        "matches_count": 285,
        "clubs_count": 1,
        "format": "doubles",
        "production_configuration": False,
        "limits": [
            "These results cover matches at one club. They may not hold at "
            "other clubs.",
            "They cover doubles only. Singles has not been tested.",
            "They cover side-out scoring to 11 only. Rally scoring has not been "
            "tested.",
            "The engine settings were tuned for this test. They are not the "
            "settings OPEN uses now.",
            "They cover only matches where all four players had at least 5 "
            "earlier matches.",
            "The test was not registered in advance, and the ranges are likely "
            "too narrow.",
        ],
        "report_url": f"{EVALUATION}/reports/initial-2026-11/technical-report.md"
        "#2-calibration",
        "method_url": f"{EVALUATION}/writeup.md",
        "small_group_matches": 20,
    }


# OPEN's own results


MONDAY = date(2026, 6, 29)
NEXT_MONDAY = date(2026, 7, 6)
CHARTS = ["live_predictions", "upset_rate"]
FEWER = {"at_least": None, "fewer_than": 20}


def release(today: date = MONDAY) -> None:
    release_charts(ReleaseCadence.PREDICTIONS, prediction_charts, today=today)


def enough_matches() -> RatingReplay:
    """Under 50 percent for the counted team, so both charts are about the
    same teams."""
    replay = make_replay()
    predicted_matches(180, 0.45, replay, wins=60)
    predicted_matches(20, 0.35, replay, wins=5)
    predicted_matches(19, 0.25, replay, wins=19)
    return replay


def own(client: Client) -> dict[str, Any]:
    body = answer(client)
    return {name: body[name] for name in CHARTS}


def group(low: float, high: float, matches: Any = FEWER, **rates: Any) -> Any:
    return {
        "chance_from": low,
        "chance_to": high,
        "predicted_chance": None,
        "win_rate": None,
        "matches": matches,
        **rates,
    }


def test_with_no_release_both_charts_are_null(client: Client) -> None:
    assert own(client) == {"live_predictions": None, "upset_rate": None}


def test_a_release_from_before_these_charts_gives_null(client: Client) -> None:
    release_charts(ReleaseCadence.WEEKLY, match_charts, today=MONDAY)

    assert own(client) == {"live_predictions": None, "upset_rate": None}


def test_a_published_chart_shows_its_groups_as_fractions(client: Client) -> None:
    replay = enough_matches()
    release()

    charts = own(client)

    shown = [
        group(0.0, 0.1),
        group(0.1, 0.2),
        group(0.2, 0.3),
        group(
            0.3,
            0.4,
            {"at_least": 20, "fewer_than": None},
            predicted_chance=0.35,
            win_rate=0.25,
        ),
        group(
            0.4,
            0.5,
            {"at_least": 180, "fewer_than": None},
            predicted_chance=0.45,
            win_rate=0.33,
        ),
    ]
    assert charts["upset_rate"]["groups"] == shown
    assert charts["live_predictions"]["groups"] == [
        *shown,
        *(group(low / 10, (low + 1) / 10) for low in range(5, 10)),
    ]
    for chart in charts.values():
        del chart["groups"]
        assert chart.pop("method")
        assert chart == {
            "status": "published",
            "released_on": "2026-06-29",
            "methods_version": "2",
            "demonstration": True,
            "engine_version": replay.engine_version,
            "parameters_version": replay.parameter_fingerprint,
            "progress": None,
            "matches": {"at_least": 200, "fewer_than": None},
        }


@pytest.mark.parametrize("replayed", [True, False])
def test_cs17_a_sparse_chart_gives_only_rounded_progress(
    client: Client, replayed: bool
) -> None:
    """The versions are null, or a missing one would tell that no replay ever
    ran from a few matches."""
    if replayed:
        predicted_matches(9, 0.45, make_replay())
    release()

    for chart in own(client).values():
        assert chart.pop("method")
        assert chart == {
            "status": "sparse",
            "released_on": "2026-06-29",
            "methods_version": "2",
            "demonstration": True,
            "engine_version": None,
            "parameters_version": None,
            "progress": {
                "so_far": {"at_least": None, "fewer_than": 10},
                "minimum": 200,
            },
            "matches": None,
            "groups": [],
        }


def test_the_method_says_how_to_read_each_chart(client: Client) -> None:
    release()

    methods = {name: chart["method"] for name, chart in own(client).items()}

    assert methods["live_predictions"] != methods["upset_rate"]
    for sentences in methods.values():
        assert all(text.endswith(".") and "\u2014" not in text for text in sentences)
        text = " ".join(sentences)
        for said in (
            "singles and doubles",
            "never from its own result",
            "can differ from what OPEN showed on the day",
            "counted toward ratings when it was made",
            "had not been through a full recalculation when it was made",
            "New players",
            "counts once",
            "at least 20 more matches",
            "some weeks old",
            "voided",
        ):
            assert said in text
    assert "without looking at the result" in " ".join(methods["live_predictions"])
    assert "lower chance" in " ".join(methods["upset_rate"])
    assert "even" in " ".join(methods["upset_rate"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("name", CHARTS)
def test_cs21_a_withdrawn_chart_is_null_until_20_more_matches(name: str) -> None:
    client = signed_in(PlayerFactory.create().account)
    assert own(client)[name] is None

    # Each change clears the cached answer.
    release()
    assert all(own(client).values())

    withdraw_chart(CommunityChart(name))
    after = own(client)
    assert after.pop(name) is None
    assert all(after.values())

    release(NEXT_MONDAY)
    assert own(client)[name] is None

    predicted_matches(20, 0.45, make_replay(), recorded_on=MONDAY + timedelta(days=1))
    release(NEXT_MONDAY)
    assert own(client)[name]["released_on"] == "2026-07-06"


def test_charts_that_wait_keep_their_date_and_versions(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer stays the same to the byte, though the engine, its settings,
    and OPEN's own rules changed."""
    replay = enough_matches()
    release()
    before = client.get(PATH).content
    cache.clear()

    newer = make_replay(
        engine_version="9.9.10", parameter_fingerprint="fedcba9876543210"
    )
    rows: models.QuerySet[Any] = models.QuerySet(MatchUpdate)
    rows.filter(replay=replay).update(replay=newer)
    predicted_matches(19, 0.45, newer, recorded_on=MONDAY + timedelta(days=1))
    monkeypatch.setattr(community, "METHODS_VERSION", "made-up")
    release(NEXT_MONDAY)

    assert client.get(PATH).content == before

    cache.clear()
    predicted_matches(1, 0.45, newer, recorded_on=MONDAY + timedelta(days=1))
    release(NEXT_MONDAY)
    chart = own(client)["upset_rate"]
    assert (chart["released_on"], chart["methods_version"]) == (
        "2026-07-06",
        "made-up",
    )
    assert chart["engine_version"] == "9.9.10"


def test_the_published_table_is_the_same_beside_a_release(client: Client) -> None:
    before = answer(client)
    enough_matches()
    release()
    cache.clear()

    after = answer(client)

    assert after["upset_rate"]
    for name in set(before) - set(CHARTS):
        assert after[name] == before[name]


def test_the_second_answer_reads_no_release(client: Client) -> None:
    release()

    def reads() -> list[str]:
        with CaptureQueriesContext(connection) as captured:
            answer(client)
        return [
            query["sql"]
            for query in captured
            if f'FROM "{CommunityRelease._meta.db_table}"' in query["sql"]
        ]

    [first] = reads()
    # The names of hidden groups are never loaded (CS22).
    assert "large_enough" not in first
    assert reads() == []


def test_the_community_answer_does_not_give_these_charts(client: Client) -> None:
    release()

    response = client.get("/api/v1/insights/community")

    assert response.status_code == 200
    assert not {chart["chart"] for chart in response.json()["charts"]} & set(CHARTS)


# Who may ask


def test_an_account_with_no_player_gets_the_answer() -> None:
    assert len(answer(signed_in(UserFactory.create()))["groups"]) == 9


def test_an_answer_is_not_stored(client: Client) -> None:
    response = client.get(PATH)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_a_signed_out_request_gets_401() -> None:
    assert Client().get(PATH).status_code == 401


def test_an_inactive_account_gets_401(client: Client, account: Any) -> None:
    assert client.get(PATH).status_code == 200
    account.is_active = False
    account.save(update_fields=["is_active"])

    assert client.get(PATH).status_code == 401


def test_a_partner_token_gets_401() -> None:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=" ".join(Scope),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()

    response = Client().get(PATH, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 401
