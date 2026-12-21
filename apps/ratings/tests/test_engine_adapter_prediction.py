"""A match prediction from the engine (#261, ADR 0146).

``predict_match_win`` builds an empty engine, adds only the players in
the match with their stored ratings, and returns the engine's own
probability. The engine reads only the ratings for a prediction, so a
small engine and a full one that replayed matches must give exactly the
same answer for the same ratings: an engine upgrade that changes this
fails here. Made-up players and matches only.
"""

from datetime import date

import open_engine
import pytest

from apps.ratings.engine_adapter import (
    EngineMappingError,
    load_config,
    predict_match_win,
)

PLAYERS = ("PA", "PB", "PC", "PD", "PE", "PF")


def _match(
    number: int,
    team_a: tuple[str, ...],
    team_b: tuple[str, ...],
    games: tuple[tuple[int, int], ...],
    rating_format: open_engine.RatingFormat,
) -> open_engine.Match:
    return open_engine.Match(
        match_id=f"M{number}",
        team_a=team_a,
        team_b=team_b,
        games=games,
        played_on=date(2026, 3, number),
        rating_format=rating_format,
        best_of=len(games) if len(games) > 1 else 1,
    )


def _full_engine() -> open_engine.RatingEngine:
    """An engine that replayed made-up singles and doubles matches."""
    doubles = open_engine.RatingFormat.DOUBLES
    singles = open_engine.RatingFormat.SINGLES
    matches = [
        _match(1, ("PA", "PB"), ("PC", "PD"), ((11, 6),), doubles),
        _match(2, ("PA", "PC"), ("PB", "PE"), ((11, 9),), doubles),
        _match(3, ("PE", "PF"), ("PA", "PD"), ((7, 11),), doubles),
        _match(4, ("PB", "PF"), ("PC", "PE"), ((11, 4),), doubles),
        _match(5, ("PA",), ("PB",), ((11, 8),), singles),
        _match(6, ("PC",), ("PA",), ((11, 5),), singles),
        _match(7, ("PB",), ("PC",), ((9, 11),), singles),
    ]
    return open_engine.replay(matches, cfg=load_config(), as_of=date(2026, 3, 31))


def _rating(
    engine: open_engine.RatingEngine, code: str, rating_format: open_engine.RatingFormat
) -> float:
    return float(engine.players[code].ratings[rating_format].rating)


@pytest.mark.parametrize(
    ("rating_format", "team", "opponents"),
    [
        ("doubles", ("PA", "PB"), ("PC", "PE")),
        ("singles", ("PA",), ("PC",)),
    ],
)
@pytest.mark.parametrize(
    ("game_target", "win_by", "best_of"), [(11, 2, 1), (15, 1, 3), (21, 2, 5)]
)
def test_a_small_engine_answers_exactly_as_the_full_engine(
    rating_format: str,
    team: tuple[str, ...],
    opponents: tuple[str, ...],
    game_target: int,
    win_by: int,
    best_of: int,
) -> None:
    full = _full_engine()
    engine_format = open_engine.RatingFormat(rating_format)
    expected = full.predict_win_probability(
        team,
        opponents,
        engine_format,
        open_engine.GameFormat(
            scoring=open_engine.ScoringType.SIDE_OUT,
            points_to=game_target,
            win_by=win_by,
        ),
        best_of,
    )

    answer = predict_match_win(
        rating_format,
        [(code, _rating(full, code, engine_format)) for code in team],
        [(code, _rating(full, code, engine_format)) for code in opponents],
        scoring_type="side_out",
        game_target=game_target,
        win_by=win_by,
        best_of=best_of,
    )

    assert type(answer) is float
    assert answer == expected


def test_the_answer_is_from_the_teams_side() -> None:
    stronger = predict_match_win(
        "doubles",
        [("PA", 4.2), ("PB", 4.0)],
        [("PC", 3.4), ("PD", 3.3)],
        scoring_type="side_out",
        game_target=11,
        win_by=2,
        best_of=1,
    )
    weaker = predict_match_win(
        "doubles",
        [("PC", 3.4), ("PD", 3.3)],
        [("PA", 4.2), ("PB", 4.0)],
        scoring_type="side_out",
        game_target=11,
        win_by=2,
        best_of=1,
    )

    assert stronger > 0.5 > weaker
    assert stronger + weaker == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rating_format", "mixed"),
        ("scoring_type", "made_up"),
        ("game_target", 12),
        ("win_by", 3),
        ("best_of", 2),
    ],
)
def test_a_value_with_no_engine_value_raises(field: str, value: object) -> None:
    values: dict[str, object] = {
        "rating_format": "singles",
        "scoring_type": "side_out",
        "game_target": 11,
        "win_by": 2,
        "best_of": 1,
    }
    values[field] = value
    rating_format = values.pop("rating_format")

    with pytest.raises(EngineMappingError):
        predict_match_win(
            rating_format,  # type: ignore[arg-type]
            [("PA", 3.5)],
            [("PB", 3.5)],
            **values,  # type: ignore[arg-type]
        )
