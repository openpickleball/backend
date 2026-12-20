"""A player reports a second match of the same teams on one day through the
API (#712, ADR 0148): ``separate_from`` and ``another_match``. Made-up data
only.
"""

from collections.abc import Sequence
from typing import Any

import pytest
from django.test import Client

from apps.matches.models import Match, MatchStatus
from apps.matches.tests.repeat_builders import (
    S1,
    an_event,
    counted,
    direct_sender,
    event_sender,
    four_players,
    live,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

MATCHES = "/api/v1/matches/"


@pytest.fixture
def players() -> list[Player]:
    return four_players()


def _client(player: Player) -> Client:
    client = Client()
    client.force_login(player.account)
    return client


def _submit(
    players: Sequence[Player], *, by: int = 0, second: int = 7, **more: Any
) -> Any:
    body = {
        "format": "doubles",
        "played_on": "2026-06-01",
        "team_a": [player.public_code for player in players[:2]],
        "team_b": [player.public_code for player in players[2:]],
        "games": [{"team_a": 11, "team_b": second}],
        **more,
    }
    return _client(players[by]).post(MATCHES, body, content_type="application/json")


def _confirm(player: Player, code: str) -> Any:
    return _client(player).post(f"{MATCHES}{code}/confirm")


@pytest.mark.parametrize("second", [7, 5], ids=["same_scores", "other_scores"])
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_both_matches_count_once_the_other_team_confirms_each(
    second: int, order: tuple[int, int], players: list[Player]
) -> None:
    first = _submit(players).json()["code"]
    response = _submit(players, second=second, separate_from=[first])
    assert response.status_code == 201
    assert response.json()["another_match"] is True
    codes = (first, response.json()["code"])

    for index in order:
        # The other team sees what the reporter said before confirming.
        seen = _client(players[2]).get(f"{MATCHES}{codes[index]}").json()
        assert seen["another_match"] is (index == 1)
        assert _confirm(players[2], codes[index]).status_code == 200

    assert (counted(), live()) == (2, 2)


def test_the_409_names_the_code_to_send(players: list[Player]) -> None:
    first = _submit(players).json()["code"]

    # A teammate reports the same match too.
    response = _submit(players, by=1)

    assert response.status_code == 409
    (error,) = response.json()["errors"]
    assert error["existing_code"] == first
    again = _submit(players, by=1, separate_from=[error["existing_code"]])
    assert again.status_code == 201
    # A retry of that request adds nothing: the new report is not named.
    retry = _submit(players, by=1, separate_from=[first])
    assert retry.status_code == 409
    assert retry.json()["errors"][0]["existing_code"] == again.json()["code"]
    assert live() == 2


def test_a_code_is_read_as_players_type_it(players: list[Player]) -> None:
    first = _submit(players).json()["code"]
    typed = first.lower().replace("-", " ")

    assert _submit(players, separate_from=[typed]).status_code == 201


def test_an_organizers_result_is_never_another_match(players: list[Player]) -> None:
    trusted = event_sender(an_event()).send(players, S1)
    games = [{"team_a": 11, "team_b": 7}, {"team_a": 11, "team_b": 9}]

    response = _submit(players, games=games, separate_from=[str(trusted.public_code)])

    assert response.status_code == 409
    assert live() == 1


def test_a_code_that_does_not_fit_tells_nothing(players: list[Player]) -> None:
    """Unknown, malformed, and another lineup's codes: one answer."""
    strangers = four_players()
    theirs = str(direct_sender().send(strangers, S1).public_code)
    _submit(players)

    answers = [
        _submit(players, separate_from=[code])
        for code in (theirs, "M-0000-0000-0000", "not a code", "", "\u0000")
    ]

    assert {answer.status_code for answer in answers} == {409}
    assert len({answer.content for answer in answers}) == 1


@pytest.mark.parametrize("value", [["M"] * 11, ["M" * 65], "M-1", [1], [None]], ids=str)
def test_the_list_is_bounded(value: object, players: list[Player]) -> None:
    response = _submit(players, separate_from=value)

    assert response.status_code == 422
    assert "M" * 65 not in response.content.decode()
    assert live() == 0


def test_a_client_that_sends_nothing_new_still_works(players: list[Player]) -> None:
    response = _submit(players)

    assert response.status_code == 201
    assert response.json()["another_match"] is False
    assert Match.objects.get().status == MatchStatus.PENDING


def test_only_the_players_own_submission_takes_the_field() -> None:
    schemas = _document()["components"]["schemas"]

    named = {
        name
        for name, schema in schemas.items()
        if "separate_from" in schema.get("properties", {})
    }
    assert named == {"MatchSubmitIn"}
    assert "separate_from" not in schemas["MatchSubmitIn"]["required"]


def _document() -> dict[str, Any]:
    document: dict[str, Any] = Client().get("/api/v1/openapi.json").json()
    return document
