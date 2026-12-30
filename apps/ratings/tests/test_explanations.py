"""Why a match moved a player's rating, in words (#501, ADR 0166).

``get_match`` gives ``rating_change_explanation`` beside ``rating_change``.
Both come from the same stored update of the match, so they agree. The text
is about the viewer only: it names no other player, no other player's value,
and no doubles category. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import open_engine
import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import raw_update
from apps.players.models import Player
from apps.ratings import explanations
from apps.ratings.engine_adapter import load_config
from apps.ratings.explanations import explain, own_match_change
from apps.ratings.match_changes import MatchRatingChange
from apps.ratings.models import MatchUpdate
from apps.ratings.own_matches import StoredMatch
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.stats import Outcome
from apps.ratings.tests.builders import MIXED, saved_match
from apps.ratings.tests.factories import make_match_update, make_replay
from config.api import api

ME = "PL-MADE-UP1"
CANNOT = "We can't explain this change."
NO_CHANGE = "We don't have a rating change to show for this match."
NEW_PLAYER = (
    "Ratings move more while OPEN is still getting to know a player, and less "
    "as they play more."
)
SELF_REPORTED = (
    "Matches that players report themselves move ratings less than league or "
    "tournament matches. When the same two teams report several within 90 "
    "days, each one counts less than the one before."
)
PROVISIONAL = "This can still change when OPEN next recalculates ratings."


def said(
    expected: float,
    actual: float,
    delta: float,
    result: Outcome = Outcome.WIN,
    *,
    match_format: MatchFormat = MatchFormat.DOUBLES,
    match_type: str = MatchType.LEAGUE,
    reliability: float = 50.0,
    provisional: bool = False,
) -> str:
    """The text for made-up stored values, from the player's own side."""
    stored = StoredMatch(
        code="MA-MADE-UP1",
        played_on=date(2026, 3, 1),
        team=Team.A,
        result=result,
        expected_share=expected,
        actual_share=actual,
        win_chance=None,
        provisional=provisional,
        params_version="v1",
        players={
            ME: {
                "rating_before": 3.5,
                "rating_after": 3.5 + delta,
                "delta": delta,
                "reliability_after": reliability,
            }
        },
    )
    return explain(stored, code=ME, match_format=match_format, match_type=match_type)


# Each sentence


@pytest.mark.parametrize(
    ("match_format", "who"),
    [(MatchFormat.DOUBLES, "Your team"), (MatchFormat.SINGLES, "You")],
)
@pytest.mark.parametrize(
    ("expected", "actual", "delta", "result", "text"),
    [
        (
            0.5,
            0.69,
            0.12,
            Outcome.WIN,
            " won 69% of the points. From the ratings before the match, OPEN "
            "expected about 50%. You did better than expected, so your rating "
            "went up.",
        ),
        (
            0.79,
            0.55,
            -0.12,
            Outcome.WIN,
            " won the match with 55% of the points. From the ratings before the "
            "match, OPEN expected about 79%. Ratings follow the share of points, "
            "not who wins, so your rating went down.",
        ),
        (
            0.21,
            0.4,
            0.12,
            Outcome.LOSS,
            " lost the match with 40% of the points. From the ratings before the "
            "match, OPEN expected about 21%. Ratings follow the share of points, "
            "not who wins, so your rating went up.",
        ),
        (
            0.5,
            0.31,
            -0.12,
            Outcome.LOSS,
            " won 31% of the points. From the ratings before the match, OPEN "
            "expected about 50%. You did less well than expected, so your rating "
            "went down.",
        ),
        (
            0.441,
            0.439,
            -0.0005,
            Outcome.LOSS,
            " won 44% of the points, about what OPEN expected from the ratings "
            "before the match. Your rating barely changed.",
        ),
        (
            0.5,
            0.52,
            0.004,
            Outcome.WIN,
            " won 52% of the points. From the ratings before the match, OPEN "
            "expected about 50%. Your rating went up, by less than 0.01.",
        ),
        (
            0.5,
            0.48,
            -0.004,
            Outcome.LOSS,
            " won 48% of the points. From the ratings before the match, OPEN "
            "expected about 50%. Your rating went down, by less than 0.01.",
        ),
        (
            0.5,
            0.52,
            0.0,
            Outcome.WIN,
            " won 52% of the points. From the ratings before the match, OPEN "
            "expected about 50%. Your rating stayed the same.",
        ),
    ],
    ids=[
        "won_up",
        "won_down",
        "lost_up",
        "lost_down",
        "as_expected",
        "slightly_up",
        "slightly_down",
        "same",
    ],
)
def test_each_sentence(
    match_format: MatchFormat,
    who: str,
    expected: float,
    actual: float,
    delta: float,
    result: Outcome,
    text: str,
) -> None:
    assert said(expected, actual, delta, result, match_format=match_format) == (
        who + text
    )


def test_a_small_change_against_the_result_says_who_won() -> None:
    assert said(0.55, 0.52, -0.004).startswith(
        "Your team won the match with 52% of the points."
    )
    assert said(0.45, 0.48, 0.004, Outcome.LOSS).startswith(
        "Your team lost the match with 48% of the points."
    )


@pytest.mark.parametrize(
    ("expected", "actual", "delta", "way"),
    [
        (0.4, 0.5, 0.05, "You did better than expected, so your rating went up."),
        (
            0.6,
            0.5,
            -0.05,
            "You did less well than expected, so your rating went down.",
        ),
    ],
)
def test_a_match_nobody_won_says_no_result(
    expected: float, actual: float, delta: float, way: str
) -> None:
    text = said(expected, actual, delta, Outcome.NEITHER)

    assert text.startswith("Your team won 50% of the points. ")
    assert text.endswith(way)


@pytest.mark.parametrize(
    ("delta", "ending"),
    [
        (0.00499, "Your rating went up, by less than 0.01."),
        (0.00501, "You did better than expected, so your rating went up."),
    ],
)
def test_less_than_a_hundredth_is_what_the_app_shows_as_zero(
    delta: float, ending: str
) -> None:
    assert said(0.5, 0.6, delta).endswith(ending)


@pytest.mark.parametrize(
    ("share", "percent"),
    [
        (0.0, "0%"),
        (0.004, "0%"),
        (0.545, "55%"),
        # Float noise from 1 minus a share is not a lower percentage.
        (1 - 0.455, "55%"),
        (0.54499, "54%"),
        (0.285, "29%"),
        (1.0, "100%"),
    ],
)
def test_a_half_percent_goes_up(share: float, percent: str) -> None:
    delta = 0.1 if share > 0.7 else -0.1
    text = said(0.7, share, delta, Outcome.NEITHER)

    assert text.startswith(f"Your team won {percent} of the points.")


def test_equal_percentages_win_over_the_size_of_the_change() -> None:
    assert said(0.504, 0.5, 0.0).endswith("Your rating barely changed.")
    assert "expected about 51%" in said(0.505, 0.504, -0.0002)


@pytest.mark.parametrize(("actual", "delta"), [(0.6, -0.1), (0.4, 0.1)])
def test_a_change_against_the_shares_is_not_explained(
    actual: float, delta: float
) -> None:
    text = said(0.5, actual, delta, provisional=True, reliability=10.0)

    assert text == CANNOT


# At most one sentence is added


@pytest.mark.parametrize(
    ("values", "added"),
    [
        ({}, ""),
        ({"reliability": 29.9}, NEW_PLAYER),
        ({"reliability": 30.0}, ""),
        ({"match_type": MatchType.SELF_REPORTED}, SELF_REPORTED),
        ({"match_type": MatchType.REC_VERIFIED}, ""),
        ({"match_type": MatchType.TOURNAMENT}, ""),
        ({"provisional": True}, PROVISIONAL),
        (
            {
                "reliability": 29.9,
                "match_type": MatchType.SELF_REPORTED,
                "provisional": True,
            },
            NEW_PLAYER,
        ),
        (
            {"match_type": MatchType.SELF_REPORTED, "provisional": True},
            SELF_REPORTED,
        ),
    ],
)
def test_the_first_that_applies_is_added(values: dict[str, Any], added: str) -> None:
    plain = said(0.5, 0.69, 0.12)

    assert said(0.5, 0.69, 0.12, **values) == f"{plain} {added}".strip()


def test_a_match_that_went_as_expected_gets_one_too() -> None:
    assert said(0.5, 0.5, 0.0, provisional=True).endswith(
        f"Your rating barely changed. {PROVISIONAL}"
    )


# What the sentences rest on. A new parameter set that fails here needs ADR
# 0166 read again before it is loaded.


def test_the_engine_rules_the_sentences_rest_on() -> None:
    config = load_config()

    # Only the share of points moves a rating, never who won.
    assert config.win_weight == 0
    weights = config.match_weights
    own = weights[open_engine.MatchType.SELF_REPORTED]
    assert own < weights[open_engine.MatchType.LEAGUE]
    assert own < weights[open_engine.MatchType.TOURNAMENT]
    assert own == min(weights.values())
    assert config.self_reported_repeat_factor < 1
    assert config.self_reported_repeat_window_days == 90
    assert "90 days" in explanations.SELF_REPORTED


# The match page


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def page(viewer: Player, match: Match) -> dict[str, Any]:
    client = Client()
    client.force_login(viewer.account)
    response = client.get(f"/api/v1/matches/{match.public_code}")
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def shown(viewer: Player, match: Match) -> tuple[Any, str | None]:
    body = page(viewer, match)
    change = body["rating_change"]
    return change and change["delta"], body["rating_change_explanation"]


def league_match(**values: Any) -> tuple[Match, dict[Team, list[Player]]]:
    return saved_match(
        event=EventFactory.create(
            kind=EventKind.LEAGUE, organizer=verified_organizer()
        ),
        **values,
    )


def store(match: Match, deltas: dict[Player, float], **values: Any) -> MatchUpdate:
    return make_match_update(
        match,
        values.pop("replay", None) or make_replay(),
        dict.fromkeys(deltas, (3.5, 50.0)),
        rating_format=values.pop("rating_format", match.format),
        deltas=deltas,
        **values,
    )


@pytest.mark.django_db
def test_each_team_reads_its_own_side() -> None:
    # Team A won, 2 games to 1.
    match, players = league_match()
    (one, partner), (two, other) = players[Team.A], players[Team.B]
    store(
        match,
        {one: 0.12, partner: 0.11, two: -0.12, other: -0.13},
        expected_a=0.4,
        actual_a=0.55,
    )

    assert shown(one, match) == (
        0.12,
        "Your team won 55% of the points. From the ratings before the match, "
        "OPEN expected about 40%. You did better than expected, so your rating "
        "went up.",
    )
    assert shown(two, match) == (
        -0.12,
        "Your team won 45% of the points. From the ratings before the match, "
        "OPEN expected about 60%. You did less well than expected, so your "
        "rating went down.",
    )


@pytest.mark.django_db
def test_a_category_match_is_explained_from_overall_doubles() -> None:
    match, players = league_match(divisions=MIXED)
    assert match.rating_format == RatingFormat.MIXED_DOUBLES
    me = players[Team.A][0]
    store(
        match,
        {me: -0.3},
        rating_format=RatingFormat.MIXED_DOUBLES,
        expected_a=0.9,
        actual_a=0.55,
    )

    assert shown(me, match) == (None, NO_CHANGE)

    store(match, {me: 0.2}, expected_a=0.4, actual_a=0.55)

    delta, text = shown(me, match)
    assert delta == 0.2
    assert text is not None
    assert "expected about 40%" in text
    assert "mixed" not in text.lower()


@pytest.mark.django_db
@pytest.mark.parametrize("match_format", list(MatchFormat))
def test_a_hidden_player_leaves_the_number_and_no_reason(match_format: str) -> None:
    match, players = saved_match(match_format=match_format)
    me, rival = players[Team.A][0], players[Team.B][0]
    make_match_update(
        match,
        None,
        {me: (3.5, 10.0)},
        rating_format=match.format,
        deltas={me: 0.12},
        actual_a=0.7,
    )
    get_user_model().objects.filter(pk=rival.account_id).update(is_active=False)

    # A new player's self-reported, provisional match: nothing is added.
    assert shown(me, match) == (0.12, CANNOT)


@pytest.mark.django_db
def test_a_match_with_no_update_says_so() -> None:
    match, players = saved_match()
    me, rival = players[Team.A][0], players[Team.B][0]

    assert shown(me, match) == (None, NO_CHANGE)

    # The same with a hidden player: there is no change to explain.
    get_user_model().objects.filter(pk=rival.account_id).update(is_active=False)
    assert shown(me, match) == (None, NO_CHANGE)


@pytest.mark.django_db
def test_an_update_without_the_viewer_shows_no_change() -> None:
    # The engine always reports every player. Never an error if it did not.
    match, players = saved_match()
    me, rival = players[Team.A][0], players[Team.B][0]
    store(match, {rival: 0.1})

    assert shown(me, match) == (None, NO_CHANGE)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
@pytest.mark.parametrize("rated", [True, False])
def test_a_match_that_does_not_count_has_no_text(status: str, rated: bool) -> None:
    match, players = saved_match()
    me = players[Team.A][0]
    if rated:
        store(match, {me: 0.12})
    raw_update(match, status=status)

    assert shown(me, match) == (None, None)


@pytest.mark.django_db
def test_a_held_match_has_no_text() -> None:
    match, players = saved_match()
    me = players[Team.A][0]
    store(match, {me: 0.12})
    other, _ = saved_match(players=players)
    MatchFlag.objects.create(
        match=other, duplicate_of=match, reason=FlagReason.POSSIBLE_DUPLICATE
    )

    assert shown(me, match) == (None, None)


@pytest.mark.django_db
def test_the_number_and_the_reason_follow_the_replay_together() -> None:
    # A live update rates the later match first. The late one, a heavy loss,
    # then changes what was expected of it.
    event = EventFactory.create(
        kind=EventKind.TOURNAMENT, organizer=verified_organizer()
    )
    day = date(2026, 3, 10)
    match, players = saved_match(
        match_format=MatchFormat.SINGLES,
        event=event,
        games=((9, 11), (11, 9), (8, 11)),
        played_on=day,
    )
    me = players[Team.A][0]
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED
    live, live_text = shown(me, match)
    saved_match(
        match_format=MatchFormat.SINGLES,
        event=event,
        players=players,
        games=((0, 11), (1, 11)),
        played_on=day - timedelta(days=5),
    )
    late = Match.objects.order_by("-pk")[0]
    assert update_ratings_for_match(late.pk) == LiveUpdateOutcome.LATE

    assert replay_ratings() == ReplayOutcome.REPLAYED
    replayed, text = shown(me, match)

    assert live_text is not None
    assert text is not None
    assert live < 0 < replayed
    assert "so your rating went down." in live_text
    assert "so your rating went up." in text


@pytest.mark.django_db
def test_the_number_and_the_reason_come_from_one_read() -> None:
    match, players = league_match()
    me = players[Team.A][0]
    store(match, {me: 0.12}, expected_a=0.4, actual_a=0.55)

    with CaptureQueriesContext(connection) as queries:
        found = own_match_change(me, me.account, match)

    table = MatchUpdate._meta.db_table
    assert len([q for q in queries if table in q["sql"]]) == 1
    assert found.change == MatchRatingChange(delta=0.12, provisional=False)
    assert found.explanation is not None


# The API schema


def test_only_the_match_page_documents_the_explanation() -> None:
    schemas = api.get_openapi_schema()["components"]["schemas"]

    having = {
        name
        for name, schema in schemas.items()
        if "rating_change_explanation" in schema.get("properties", {})
    }
    assert having == {"MyMatchPageOut"}
    field = schemas["MyMatchPageOut"]["properties"]["rating_change_explanation"]
    assert {"type": "string"} in field["anyOf"]
    assert {"type": "null"} in field["anyOf"]
    assert "rating_change_explanation" in schemas["MyMatchPageOut"]["required"]
