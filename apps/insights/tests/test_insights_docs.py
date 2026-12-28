"""docs/insights/README.md names every Insights operation, served chart, and
minimum, with the values the code has (#730)."""

import re
from importlib.metadata import version
from pathlib import Path
from types import ModuleType

from django.conf import settings

from apps.insights import (
    community,
    disclosure,
    group_standing,
    highlights,
    match_map,
    milestones,
    opponents,
    personal,
    published_predictions,
    recap,
)
from apps.insights.disclosure import CommunityChart
from apps.insights.milestones import MILESTONE_STEPS
from apps.insights.schemas import SERVED_CHARTS, SERVED_PREDICTION_CHARTS
from apps.matches import played_range
from apps.ratings import percentiles
from config.api import api

PAGE = Path(settings.BASE_DIR) / "docs/insights/README.md"

# The page names a measure's minimum by the measure, under this heading, and
# any other limit by its constant.
MEASURES: dict[str, dict[str, tuple[ModuleType, str]]] = {
    "Your own insights": {
        "close_games": (personal, "CLOSE_GAMES_MINIMUM"),
        "comebacks": (personal, "COMEBACKS_MINIMUM"),
        "deciding_games": (personal, "DECIDING_GAMES_MINIMUM"),
        "points": (personal, "POINTS_MINIMUM"),
        "streaks": (personal, "STREAKS_MINIMUM"),
        "variety": (personal, "VARIETY_MINIMUM"),
        "get_my_season_recap": (recap, "RECAP_MINIMUM"),
        "get_my_month_recap": (recap, "MONTH_RECAP_MINIMUM"),
        "get_my_event_recap": (recap, "EVENT_RECAP_MINIMUM"),
        "get_my_milestones": (milestones, "MILESTONES_MINIMUM"),
        "get_my_frequent_opponents": (opponents, "FREQUENT_OPPONENTS_MINIMUM"),
        "upsets": (highlights, "UPSETS_MINIMUM"),
        "best_wins": (highlights, "BEST_WINS_MINIMUM"),
        "rating_gaps": (highlights, "RATING_GAP_MINIMUM"),
        "get_my_match_map": (match_map, "MATCH_MAP_MINIMUM"),
        "get_my_group_standing": (group_standing, "GROUP_STANDING_MINIMUM"),
    },
    "Community charts": {
        "rating_spread": (disclosure, "MINIMUM_SPREAD"),
        "matches_by_month": (disclosure, "MINIMUM_BY_MONTH"),
        "matches_by_weekday": (disclosure, "MINIMUM_BY_WEEKDAY"),
        "matches_by_format": (disclosure, "MINIMUM_BY_FORMAT"),
    },
    "Rules ready, not served yet": {
        "matches_by_hour": (disclosure, "MINIMUM_BY_HOUR"),
    },
    "In OPEN's own matches": {
        "live_predictions": (disclosure, "MINIMUM_PREDICTIONS"),
        "upset_rate": (disclosure, "MINIMUM_PREDICTIONS"),
    },
}
OTHER_LIMITS: dict[str, ModuleType] = {
    "MINIMUM_COUNT": disclosure,
    "MINIMUM_PREDICTED": disclosure,
    "NEW_PREDICTED_MATCHES": community,
    "APPEARS_AT": disclosure,
    "STAYS_AT": disclosure,
    "MINIMUM_GROUPS": disclosure,
    "MINIMUM_AGE": disclosure,
    "ROUNDING": disclosure,
    "CLOSE_GAME_MARGIN": personal,
    "ACTIVITY_MAX_DAYS": played_range,
    "FREQUENT_OPPONENTS_LIMIT": opponents,
    "UPSETS_LIMIT": highlights,
    "BEST_WINS_LIMIT": highlights,
    "MATCH_MAP_LIMIT": match_map,
    "SMALL_GROUP_MATCHES": published_predictions,
    "PERCENTILE_MINIMUM_POPULATION": percentiles,
}


def _table(heading: str) -> dict[str, dict[str, str]]:
    """The table under ``heading``, by the name in each row's first cell."""
    section = re.split(
        rf"^#+ {re.escape(heading)}$", PAGE.read_text(), flags=re.MULTILINE
    )[1]
    section = re.split(r"^#", section, maxsplit=1, flags=re.MULTILINE)[0]
    lines = [line for line in section.splitlines() if line.startswith("|")]
    header, _, *rows = [
        [cell.strip() for cell in row[1:-1].split("|")] for row in lines
    ]
    return {row[0].strip("`"): dict(zip(header, row, strict=True)) for row in rows}


def _number(cell: str) -> int | None:
    found = re.search(r"\d+", cell)
    return int(found[0]) if found else None


def test_every_operation_is_listed_with_its_path() -> None:
    operations = {
        operation["operationId"]: f"`{method.upper()} {path}`"
        for path, path_item in api.get_openapi_schema()["paths"].items()
        for method, operation in path_item.items()
        if "insights" in operation["tags"]
    }

    assert {name: row["Path"] for name, row in _table("Operations").items()} == (
        operations
    )


def test_every_served_chart_is_listed_and_no_other() -> None:
    assert tuple(_table("Community charts")) == SERVED_CHARTS
    assert tuple(_table("In OPEN's own matches")) == SERVED_PREDICTION_CHARTS

    waiting = _table("Rules ready, not served yet")
    assert set(waiting) <= {chart.value for chart in CommunityChart}
    assert not set(waiting) & {*SERVED_CHARTS, *SERVED_PREDICTION_CHARTS}


def test_every_measure_shows_the_minimum_in_the_code() -> None:
    for heading, measures in MEASURES.items():
        shown = {
            name: number
            for name, row in _table(heading).items()
            if (number := _number(row["Minimum"])) is not None
        }
        assert shown == {
            name: getattr(module, constant)
            for name, (module, constant) in measures.items()
        }, heading


def test_every_other_limit_shows_the_value_in_the_code() -> None:
    shown = {name: _number(row["Value"]) for name, row in _table("Limits").items()}

    assert shown == {
        name: getattr(module, name) for name, module in OTHER_LIMITS.items()
    }


def test_no_minimum_in_the_code_is_left_out() -> None:
    compared = {
        *OTHER_LIMITS,
        *(constant for group in MEASURES.values() for _, constant in group.values()),
    }
    modules = (
        personal,
        recap,
        milestones,
        opponents,
        highlights,
        match_map,
        group_standing,
        disclosure,
        published_predictions,
        percentiles,
    )

    assert {
        name
        for module in modules
        for name, value in vars(module).items()
        if "MINIMUM" in name and isinstance(value, int)
    } <= compared


def test_every_milestone_step_is_listed() -> None:
    shown = {
        kind: tuple(int(number) for number in re.findall(r"\d+", row["Steps"]))
        for kind, row in _table("Milestones").items()
    }

    assert shown == {kind.value: steps for kind, steps in MILESTONE_STEPS.items()}


def test_relative_links_resolve() -> None:
    targets = re.findall(r"\]\((?!https?://)([^)#]*)(?:#[^)]*)?\)", PAGE.read_text())

    assert targets
    assert [target for target in targets if not (PAGE.parent / target).exists()] == []


def test_engine_links_are_for_the_installed_version() -> None:
    tags = re.findall(r"openpickleball/engine/blob/([^/]+)/", PAGE.read_text())

    assert set(tags) == {f"v{version('openpickleball-engine')}"}
