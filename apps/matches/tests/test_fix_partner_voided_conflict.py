"""A voided match answers 409 before any reason or body check (#33
review). Made-up data only.

A voided match cannot change, so its 409 comes first: a reason, invalid
games, or an unknown player in the request must not turn it into a 422.
``void_match`` and ``edit_match`` refuse a stored voided match before the
reason rule, and the partner PATCH before it resolves any player.
"""

from datetime import date
from typing import Any

import pytest

from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.tests.factories import void_for_test
from apps.matches.tests.test_partner_api import Scene, _scene
from apps.matches.tests.test_partner_match_changes import (
    _correction,
    _delete,
    _patch,
    _submit,
)
from apps.matches.workflow import MatchStateError, edit_match, void_match

pytestmark = pytest.mark.django_db

REASON = "Made-up reason for a test."


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _voided(scene: Scene) -> Match:
    match = _submit(scene)
    void_for_test(match, actor=scene.application)
    return Match.objects.get(pk=match.pk)


def test_void_match_refuses_a_voided_match_before_the_reason(scene: Scene) -> None:
    match = _voided(scene)

    with pytest.raises(MatchStateError):
        void_match(match, actor=scene.application, reason=REASON)


def test_edit_match_refuses_a_voided_match_before_the_reason(scene: Scene) -> None:
    match = _voided(scene)

    with pytest.raises(MatchStateError):
        edit_match(
            match,
            actor=scene.application,
            reason=REASON,
            format=MatchFormat.SINGLES,
            team_a=scene.players[:1],
            team_b=scene.players[2:3],
            games=[(11, 10)],
            played_on=date(2026, 6, 1),
        )


def test_a_delete_with_a_reason_on_a_voided_match_is_409(scene: Scene) -> None:
    match = _voided(scene)

    response = _delete(match.public_code, scene.token(), body={"reason": REASON})

    assert response.status_code == 409
    assert response.json()["code"] == "match_status"


@pytest.mark.parametrize(
    "overrides",
    [
        {"reason": REASON},
        {"games": [{"team_a": 11, "team_b": 10}]},
        {"team_b": [{"code": "not-a-code"}]},
    ],
    ids=["reason", "invalid_games", "unknown_player"],
)
def test_a_patch_on_a_voided_match_is_409(
    scene: Scene, overrides: dict[str, Any]
) -> None:
    match = _voided(scene)
    count = Match.objects.count()

    response = _patch(match.public_code, _correction(scene, **overrides), scene.token())

    assert response.status_code == 409, response.content
    assert response.json()["code"] == "match_status"
    assert Match.objects.count() == count
    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED
