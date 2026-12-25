"""A player's summary from the engine as plain data (#45).

``rating_summary`` turns an ``open_engine.PlayerSummary`` into a frozen
``RatingSummary`` of plain values, as the engine returned them (hard rule
2). Made-up data only.
"""

import dataclasses
from datetime import date

import open_engine
import pytest

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Team
from apps.players.models import GenderDivision
from apps.ratings.engine_adapter import (
    load_config,
    rating_summary,
    reliability_path,
    to_engine_match,
)
from apps.ratings.tests.builders import saved_match

PLAIN_LEAVES = (str, int, float, bool, type(None), date)


def _assert_plain(summary: object) -> None:
    assert dataclasses.is_dataclass(summary)
    for field in dataclasses.fields(summary):
        value = getattr(summary, field.name)
        if field.name in ("reliability_path", "assumed_match"):
            _assert_plain(value)
            continue
        assert type(value) in PLAIN_LEAVES, (field.name, type(value))


@pytest.mark.django_db
def test_a_played_summary_converts_to_plain_data() -> None:
    match, players = saved_match(
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        divisions={
            Team.A: (GenderDivision.MENS, GenderDivision.MENS),
            Team.B: (GenderDivision.MENS, GenderDivision.MENS),
        },
    )
    engine = open_engine.RatingEngine(load_config())
    engine.record(to_engine_match(match))
    code = str(players[Team.A][0].public_code)
    engine_summary = engine.player_summary(
        code, open_engine.RatingFormat.DOUBLES_MEN, as_of=date(2026, 3, 31)
    )
    engine_path = engine.reliability_path(
        code, open_engine.RatingFormat.DOUBLES_MEN, as_of=date(2026, 3, 31)
    )

    summary = rating_summary(engine_summary, engine_path)

    _assert_plain(summary)
    assert summary.__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert summary.player_id == code
    assert summary.rating_format == "doubles_men"
    assert type(summary.rating_format) is str
    assert summary.rating == engine_summary.rating
    assert summary.rd == engine_summary.rd
    assert summary.reliability == engine_summary.reliability
    assert summary.established is engine_summary.established
    assert summary.matches_played == engine_summary.matches_played == 1
    assert summary.last_played == engine_summary.last_played == match.played_on
    assert summary.calculated_as_of is None
    assert summary.live_updates_since_recalculation == (
        engine_summary.live_updates_since_recalculation
    )
    assert summary.config_version == engine_summary.config_version
    assert summary.params_version == engine_summary.params_version == "v1"
    assert summary.parameter_fingerprint == engine_summary.parameter_fingerprint
    assert summary.reliability_path == reliability_path(engine_path)
