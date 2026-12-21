"""A code repeated only in ``opponents`` is reported there (#261).

The repeat 422 named ``query.team`` whatever list held the repeat, so a
client sent to fix ``team`` had nothing to fix there. A repeat that
touches ``team``, a code on both sides included, stays on ``team``.
Made-up data only.
"""

from typing import Any

import pytest
from django.test import override_settings

from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.tests.test_match_prediction_api import ask, signed_in

pytestmark = pytest.mark.django_db


def _fields(response: Any) -> list[tuple[str, str]]:
    errors = response.json()["errors"]
    return [(error["field"], error["code"]) for error in errors]


@override_settings(MATCH_PREDICTIONS_ENABLED=True)
def test_a_repeat_within_opponents_is_reported_on_opponents() -> None:
    me = PlayerFactory.create()
    rival = generate(CodeType.PLAYER)

    response = ask(
        signed_in(me.account),
        format="doubles",
        team=[me.public_code, generate(CodeType.PLAYER)],
        opponents=[rival, rival],
    )

    assert response.status_code == 422
    assert _fields(response) == [("query.opponents", "duplicate_player")]


@override_settings(MATCH_PREDICTIONS_ENABLED=True)
@pytest.mark.parametrize("both_sides", [False, True], ids=["in-team", "both-sides"])
def test_a_repeat_touching_team_is_reported_on_team(both_sides: bool) -> None:
    me = PlayerFactory.create()
    other = generate(CodeType.PLAYER)
    if both_sides:
        team = [me.public_code, other]
        opponents = [other, generate(CodeType.PLAYER)]
    else:
        team = [other, other]
        opponents = [me.public_code, generate(CodeType.PLAYER)]

    response = ask(
        signed_in(me.account), format="doubles", team=team, opponents=opponents
    )

    assert response.status_code == 422
    assert _fields(response) == [("query.team", "duplicate_player")]
