"""A win-by margin and an optional score cap on each match (#564).

A match is played to win by 1 or 2 (2 by default) and may have a score
cap, where a game ends whatever the margin. Every submission path takes
both, ``validate_match`` checks the games against them with the engine's
``GameFormat`` rules, the match stores them, and the engine adapter
passes them on. Made-up data only.
"""

import json
from datetime import UTC, date, datetime
from typing import Any

import open_engine
import pytest
from django.db import IntegrityError, transaction
from django.test import Client

from apps.matches.csv_format import CsvMatch, parse_results_csv
from apps.matches.models import (
    GameTarget,
    Match,
    MatchFormat,
    ResultsFile,
    ScoringType,
    WinBy,
)
from apps.matches.services import MatchValidationError, record_match, validate_match
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.matches.tests.test_partner_api import MATCHES, Scene, _headers, _scene
from apps.matches.workflow import edit_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.engine_adapter import EngineMappingError, to_engine_match

PLAYED_ON = date(2026, 6, 1)
_NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.matches.services.timezone.now", lambda: _NOW)


def _validate(**overrides: Any) -> Any:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "team_a": ("player-a1",),
        "team_b": ("player-b1",),
        "games": [(11, 5)],
        "played_on": PLAYED_ON,
        "best_of": 1,
    }
    values.update(overrides)
    return validate_match(**values)


def _codes(**overrides: Any) -> set[tuple[str, str]] | None:
    try:
        _validate(**overrides)
    except MatchValidationError as error:
        return {(issue.field, issue.code) for issue in error.issues}
    return None


# Validation


def test_the_defaults_are_win_by_2_and_no_cap() -> None:
    validated = _validate()

    assert validated.win_by == WinBy.TWO
    assert validated.score_cap is None


def test_a_15_14_game_to_11_with_a_cap_of_15_is_accepted() -> None:
    validated = _validate(games=[(15, 14)], game_target=11, score_cap=15)

    assert validated.games == ((15, 14),)
    assert validated.score_cap == 15
    assert validated.win_by == WinBy.TWO


CAP_TABLE: list[tuple[int, int | None, tuple[int, int], str | None]] = [
    # win_by, score_cap, score, code
    (2, 15, (15, 14), None),
    (2, 15, (15, 13), None),
    (2, 15, (14, 12), None),
    (2, 15, (11, 9), None),
    (2, 15, (11, 10), "not_won_by_two"),
    (2, 15, (16, 14), "above_score_cap"),
    (2, 15, (15, 12), "capped_score_unreachable"),
    (2, 15, (14, 13), "played_past_target"),
    (2, 12, (12, 11), None),
    (2, 12, (12, 10), None),
    (2, None, (15, 14), "played_past_target"),
    (1, None, (11, 10), None),
    (1, None, (11, 3), None),
    (1, None, (12, 11), "played_past_target"),
    (1, 15, (11, 10), None),
    (1, 15, (15, 14), "played_past_target"),
    (1, 15, (16, 15), "above_score_cap"),
]


@pytest.mark.parametrize("scoring_type", ScoringType.values)
@pytest.mark.parametrize(("win_by", "cap", "score", "code"), CAP_TABLE)
def test_games_against_the_win_by_and_cap(
    scoring_type: str,
    win_by: int,
    cap: int | None,
    score: tuple[int, int],
    code: str | None,
) -> None:
    outcome = _codes(
        games=[score],
        game_target=11,
        win_by=win_by,
        score_cap=cap,
        scoring_type=scoring_type,
    )

    assert outcome == (None if code is None else {("games.0", code)})


def test_the_messages_name_no_submitted_score() -> None:
    with pytest.raises(MatchValidationError) as caught:
        _validate(games=[(17, 13)], game_target=11, score_cap=16)

    [issue] = caught.value.issues
    assert issue.code == "above_score_cap"
    assert "17" not in issue.message
    assert "13" not in issue.message


@pytest.mark.parametrize("win_by", [0, 3, True, "2", 2.0])
def test_a_win_by_other_than_1_or_2_is_refused(win_by: object) -> None:
    assert _codes(win_by=win_by) == {("win_by", "invalid_choice")}


@pytest.mark.parametrize("cap", [11, 10, 0, -1, True, "15", 15.0])
def test_a_cap_not_above_the_target_is_refused(cap: object) -> None:
    assert _codes(score_cap=cap, game_target=11) == {("score_cap", "invalid")}


def test_a_cap_is_compared_with_the_chosen_target() -> None:
    assert _codes(score_cap=15, game_target=15, games=[(15, 3)]) == {
        ("score_cap", "invalid")
    }
    assert _codes(score_cap=25, game_target=21, games=[(25, 24)]) is None


@pytest.mark.parametrize("target", GameTarget.values)
@pytest.mark.parametrize("win_by", WinBy.values)
@pytest.mark.parametrize("cap_above", [None, 1, 2, 4])
def test_every_accepted_game_is_accepted_by_the_engine(
    target: int, win_by: int, cap_above: int | None
) -> None:
    """The backend never accepts a game the engine would refuse, and refuses
    only what the engine refuses or a win by 1 game past the target."""
    cap = None if cap_above is None else target + cap_above
    game_format = open_engine.GameFormat(points_to=target, win_by=win_by, cap=cap)
    for high in range(target + 8):
        for low in range(high):
            ours = _codes(
                games=[(high, low)], game_target=target, win_by=win_by, score_cap=cap
            )
            try:
                game_format.validate_game(high, low)
                engine_ok = True
            except open_engine.InvalidMatchError:
                engine_ok = False
            if ours is None:
                assert engine_ok, (high, low)
            elif engine_ok:
                assert win_by == 1, (high, low)
                assert high > target, (high, low)


# Storage


@pytest.mark.django_db
def test_the_database_refuses_a_cap_not_above_the_target() -> None:
    match = MatchFactory.create(score_cap=15)

    with pytest.raises(IntegrityError), transaction.atomic():
        raw_update(match, score_cap=11)


@pytest.mark.django_db
def test_the_database_refuses_another_win_by() -> None:
    match = MatchFactory.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        raw_update(match, win_by=3)


def test_win_by_keeps_a_database_default_for_running_code() -> None:
    for model in (Match, ResultsFile):
        db_default: object = model._meta.get_field("win_by").db_default
        assert db_default == WinBy.TWO


# First-party API


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _client(player: Player) -> Client:
    client = Client()
    client.force_login(player.account)
    return client


def _body(players: list[Player], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "format": "singles",
        "played_on": PLAYED_ON.isoformat(),
        "team_a": [players[0].public_code],
        "team_b": [players[1].public_code],
        "games": [{"team_a": 15, "team_b": 14}],
        "game_target": 11,
        "score_cap": 15,
    }
    values.update(overrides)
    return values


def _post(client: Client, url: str, body: dict[str, Any]) -> Any:
    return client.post(url, json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_a_player_submits_a_capped_match(players: list[Player]) -> None:
    response = _post(_client(players[0]), "/api/v1/matches/", _body(players))

    assert response.status_code == 201, response.content
    assert response.json()["win_by"] == 2
    assert response.json()["score_cap"] == 15
    match = Match.objects.get(public_code=response.json()["code"])
    assert (match.win_by, match.score_cap) == (WinBy.TWO, 15)


@pytest.mark.django_db
def test_a_player_submits_a_win_by_1_match(players: list[Player]) -> None:
    body = _body(
        players, games=[{"team_a": 11, "team_b": 10}], win_by=1, score_cap=None
    )

    response = _post(_client(players[0]), "/api/v1/matches/", body)

    assert response.status_code == 201, response.content
    assert response.json()["win_by"] == 1
    assert response.json()["score_cap"] is None


@pytest.mark.django_db
def test_a_capped_game_without_a_cap_is_refused(players: list[Player]) -> None:
    body = _body(players, score_cap=None)

    response = _post(_client(players[0]), "/api/v1/matches/", body)

    assert response.status_code == 422
    assert [item["code"] for item in response.json()["errors"]] == [
        "played_past_target"
    ]


@pytest.mark.django_db
def test_a_player_correction_keeps_the_cap_unless_sent(players: list[Player]) -> None:
    client = _client(players[0])
    created = _post(client, "/api/v1/matches/", _body(players)).json()
    url = f"/api/v1/matches/{created['code']}/correction"
    body = _body(players, games=[{"team_a": 15, "team_b": 13}])
    del body["score_cap"]

    kept = _post(client, url, body)

    assert kept.status_code == 200, kept.content
    assert kept.json()["score_cap"] == 15
    removed = _post(
        client,
        f"/api/v1/matches/{kept.json()['code']}/correction",
        {**body, "games": [{"team_a": 11, "team_b": 4}], "score_cap": None},
    )
    assert removed.status_code == 200, removed.content
    assert removed.json()["score_cap"] is None


@pytest.mark.django_db
def test_edit_match_takes_the_cap(players: list[Player]) -> None:
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=[(11, 5)],
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match

    corrected = edit_match(
        match,
        actor=players[0].account,
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=[(13, 12)],
        played_on=PLAYED_ON,
        score_cap=13,
        as_player=True,
    )

    assert (corrected.win_by, corrected.score_cap) == (WinBy.TWO, 13)


# Partner API


@pytest.fixture
def scene() -> Scene:
    return _scene()


@pytest.mark.django_db
def test_a_partner_submits_a_capped_match(scene: Scene) -> None:
    body = scene.payload(
        games=[{"team_a": 14, "team_b": 15}], game_target=11, score_cap=15, win_by=2
    )

    response = scene.post(body)

    assert response.status_code == 201, response.content
    assert response.json()["win_by"] == 2
    assert response.json()["score_cap"] == 15


@pytest.mark.django_db
def test_a_partner_correction_keeps_or_removes_the_cap(scene: Scene) -> None:
    body = scene.payload(games=[{"team_a": 15, "team_b": 14}], score_cap=15)
    code = scene.post(body).json()["code"]
    correction: dict[str, Any] = {
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "games": [{"team_a": 15, "team_b": 13}],
    }

    def patch(code: str, extra: dict[str, Any]) -> Any:
        return Client().patch(
            f"{MATCHES}/{code}",
            json.dumps({**correction, **extra}),
            content_type="application/json",
            headers=_headers(scene.token()),
        )

    kept = patch(code, {})
    assert kept.status_code == 200, kept.content
    assert kept.json()["score_cap"] == 15
    # 15-13 still fits a game to 11 with no cap (past the target by 2).
    removed = patch(kept.json()["code"], {"score_cap": None})
    assert removed.status_code == 200, removed.content
    assert removed.json()["score_cap"] is None
    refused = patch(removed.json()["code"], {"games": [{"team_a": 15, "team_b": 14}]})
    assert refused.status_code == 422


@pytest.mark.django_db
def test_a_partner_bulk_check_takes_the_cap(scene: Scene) -> None:
    body = {
        "matches": [
            scene.payload(games=[{"team_a": 15, "team_b": 14}], score_cap=15),
            scene.payload(games=[{"team_a": 15, "team_b": 14}]),
        ]
    }

    response = Client().post(
        f"{MATCHES}/bulk/check",
        body,
        content_type="application/json",
        headers=_headers(scene.token()),
    )

    assert response.status_code == 200, response.content
    assert len(response.json()["passed"]) == 1
    assert len(response.json()["failed"]) == 1


# CSV


CSV_HEADER = (
    "matchType,scoreType,event,date,playerA1,playerA1Id,playerA2,playerA2Id,"
    "playerB1,playerB1Id,playerB2,playerB2Id,teamAGame1,teamBGame1,teamAGame2,"
    "teamBGame2,teamAGame3,teamBGame3,teamAGame4,teamBGame4,teamAGame5,teamBGame5"
)


def _csv(score: str) -> bytes:
    row = f"S,SIDEOUT,,2026-06-01,,P-Z06Z-RMX0,,,,P-TGK9-WK41,,,{score}"
    return f"{CSV_HEADER}\n{row}\n".encode()


def test_the_csv_parser_takes_the_upload_cap_and_win_by() -> None:
    parsed = parse_results_csv(_csv("15,14"), score_cap=15)
    [row] = parsed.rows
    assert isinstance(row, CsvMatch)
    assert (row.win_by, row.score_cap) == (WinBy.TWO, 15)

    [refused] = parse_results_csv(_csv("15,14")).rows
    assert not isinstance(refused, CsvMatch)

    [by_one] = parse_results_csv(_csv("11,10"), win_by=WinBy.ONE).rows
    assert isinstance(by_one, CsvMatch)
    assert by_one.win_by == WinBy.ONE


@pytest.mark.parametrize(
    "overrides", [{"win_by": 3}, {"score_cap": 11}, {"score_cap": True}]
)
def test_the_csv_parser_refuses_a_bad_upload_setting(overrides: Any) -> None:
    with pytest.raises(ValueError, match="must be"):
        parse_results_csv(_csv("11,5"), **overrides)


# Engine


@pytest.mark.django_db
def test_the_engine_gets_the_win_by_and_cap() -> None:
    match = MatchFactory.create(
        games=False, win_by=WinBy.TWO, score_cap=15, game_target=GameTarget.ELEVEN
    )
    match.games.create(game_number=1, team_a_score=15, team_b_score=14)

    engine_match = to_engine_match(match)

    assert engine_match.game_format.win_by == 2
    assert engine_match.game_format.cap == 15
    engine_match.validate()


@pytest.mark.django_db
def test_the_engine_gets_win_by_1() -> None:
    match = MatchFactory.create(win_by=WinBy.ONE)

    assert to_engine_match(match).game_format.win_by == 1
    assert to_engine_match(match).game_format.cap is None


@pytest.mark.django_db
def test_a_stored_cap_the_engine_cannot_take_raises() -> None:
    match = MatchFactory.create()
    match.score_cap = True

    with pytest.raises(EngineMappingError):
        to_engine_match(match)


def test_a_bad_cap_is_reported_with_a_bad_target() -> None:
    assert _codes(score_cap=-3, game_target=12) == {
        ("game_target", "invalid_choice"),
        ("score_cap", "invalid"),
    }
