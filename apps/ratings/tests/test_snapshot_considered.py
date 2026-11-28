"""The Match ids an engine snapshot has considered (#141). Made-up data only.

``snapshot_considered_match_ids`` reads the snapshot's processed and
reserved match ids (the engine's ``to_snapshot()`` keys), so the
Operations page can find the oldest counted Match no replay or live
update has considered yet.
"""

import pytest

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, Team
from apps.players.models import GenderDivision
from apps.ratings.engine_adapter import record_live, snapshot_considered_match_ids
from apps.ratings.tests.builders import saved_match


def _match() -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions={Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )
    return match


@pytest.mark.django_db
def test_a_recorded_match_is_considered() -> None:
    match = _match()
    snapshot = record_live(None, match).snapshot

    assert snapshot_considered_match_ids(snapshot) == frozenset(
        {str(match.public_code)}
    )


def test_processed_and_reserved_ids_are_both_considered() -> None:
    snapshot = {
        "processed_match_ids": ["M-AAA", "M-BBB"],
        "reserved_match_ids": ["M-CCC"],
    }

    assert snapshot_considered_match_ids(snapshot) == frozenset(
        {"M-AAA", "M-BBB", "M-CCC"}
    )


@pytest.mark.parametrize("snapshot", [None, {}])
def test_an_empty_snapshot_has_considered_nothing(
    snapshot: dict[str, object] | None,
) -> None:
    assert snapshot_considered_match_ids(snapshot) == frozenset()


@pytest.mark.parametrize("value", ["M-AAA", 3, None, {"M-AAA": 1}])
def test_a_value_that_is_not_a_list_counts_as_none(value: object) -> None:
    snapshot = {"processed_match_ids": value, "reserved_match_ids": ["M-CCC"]}

    assert snapshot_considered_match_ids(snapshot) == frozenset({"M-CCC"})


def test_only_string_ids_are_kept() -> None:
    snapshot = {"processed_match_ids": ["M-AAA", 7, None], "reserved_match_ids": []}

    assert snapshot_considered_match_ids(snapshot) == frozenset({"M-AAA"})
