"""A partner corrects a match whose player deleted their Account (#33
review). Made-up data only.

The partner reads show such a player with a null code, and the
submission rules refuse an inactive Account's Player, so the partner
could not name the team. A team left out of the correction keeps the
stored match's team, and ``edit_match`` lets a correction keep the
corrected match's players (ADR 0048).
"""

import pytest
from django.db import transaction

from apps.accounts.deletion import delete_account
from apps.matches.models import Match, MatchParticipant, MatchStatus, Team
from apps.matches.tests.test_partner_api import Scene, _scene
from apps.matches.tests.test_partner_match_changes import (
    _correction,
    _patch,
    _submit,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _team(match: Match, team: Team) -> list[int]:
    return list(
        MatchParticipant.objects.filter(match=match, team=team)
        .order_by("pk")
        .values_list("player_id", flat=True)
    )


def _deleted_opponent(scene: Scene) -> Match:
    match = _submit(scene)
    account = scene.players[1].account
    assert account is not None
    with transaction.atomic():
        delete_account(account, actor=account)
    return match


def test_a_left_out_team_keeps_the_stored_team(scene: Scene) -> None:
    match = _deleted_opponent(scene)
    body = _correction(scene, games=[{"team_a": 11, "team_b": 5}])
    del body["team_b"]

    response = _patch(match.public_code, body, scene.token())

    assert response.status_code == 200, response.content
    corrected = Match.objects.get(public_code=response.json()["code"])
    assert _team(corrected, Team.B) == [scene.players[1].pk]
    assert _team(corrected, Team.A) == [scene.players[0].pk]
    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED


def test_a_null_team_keeps_the_stored_team(scene: Scene) -> None:
    match = _deleted_opponent(scene)
    body = _correction(scene, team_b=None, games=[{"team_a": 11, "team_b": 6}])

    response = _patch(match.public_code, body, scene.token())

    assert response.status_code == 200, response.content
    corrected = Match.objects.get(public_code=response.json()["code"])
    assert _team(corrected, Team.B) == [scene.players[1].pk]


def test_a_given_team_still_resolves_by_the_submission_rules(scene: Scene) -> None:
    match = _deleted_opponent(scene)
    body = _correction(scene, team_b=[{"code": "not-a-code"}])

    response = _patch(match.public_code, body, scene.token())

    assert response.status_code == 422
    assert [error["field"] for error in response.json()["errors"]] == ["body.team_b.0"]
    assert Match.objects.get(pk=match.pk).status == MatchStatus.CONFIRMED
