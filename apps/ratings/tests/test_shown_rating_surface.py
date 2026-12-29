"""No operation, event, card, email, or export sends a rating below 2.0
(#863, ADR 0170).

The ratings here are real: the engine rates made-up matches under parameter
set ``v2``, first in a full replay, then live, and leaves two players below
2.0. Every operation that sends a rating is called, and every number it calls
a rating is checked at any depth.

A new operation, or a new number in an answer, fails the first two tests
until it is added here. Send its rating through ``apps.ratings.shown``.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from typing import Any, Final

import open_engine
import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory
from apps.embed.tests.cards import card_app, card_url, link
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.exports.services import request_export
from apps.insights.community import monthly_charts, release_charts, weekly_charts
from apps.insights.models import ReleaseCadence
from apps.insights.tests.community_data import rate
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.players.models import ClubMembership, Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.display import two_decimals
from apps.ratings.engine_adapter import (
    counted_engine_matches,
    engine_version,
    live_config,
    predict_match_win,
)
from apps.ratings.models import (
    EngineSnapshot,
    MatchUpdate,
    RatingChangeKind,
    RatingHistory,
    RatingState,
)
from apps.ratings.services import (
    LiveUpdateOutcome,
    recompute_ratings,
    update_ratings_for_match,
)
from apps.ratings.shown import shown_change
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.notices import run_notices, verified_player
from apps.ratings.tests.test_partner_ratings import _token
from apps.webhooks.models import WebhookEvent
from apps.webhooks.tests.builders import endpoint_for, link_player
from config.api import api

pytestmark = pytest.mark.django_db

SHOWN = open_engine.shown_rating
V1 = "/api/v1"

# The numbers of the API's answers that are a rating, and those that are a
# change of one.
RATINGS: Final = {
    "rating",
    "opponent_rating",
    "average_partner_rating",
    "average_opponent_rating",
    "median",
    "middle_low",
    "middle_high",
    "rating_from",
    "rating_to",
}
CHANGES: Final = {"delta", "change"}
# Every other number with decimals: none is a rating or a change of one.
OTHER_NUMBERS: Final = {
    "actual_share",
    "average_difference",
    "average_opponent_reliability",
    "average_partner_reliability",
    "average_points_lost_per_game",
    "average_points_won_per_game",
    "chance_from",
    "chance_to",
    "difference",
    "effective_weight",
    "expected_share",
    # The ends of a rating gap group, which are constants.
    "gap_from",
    "gap_to",
    "minimum_reliability",
    "opponent_reliability",
    "points_won_percentage",
    "predicted_chance",
    "rd",
    "reliability",
    "share",
    "target",
    "win_chance",
    "win_rate",
    "win_rate_high",
    "win_rate_low",
}


@dataclass(frozen=True)
class World:
    """``me`` and ``partner`` lost nearly every match, so both are below 2.0."""

    me: Player
    partner: Player
    rival: Player
    other: Player
    viewer: Client
    club: Club
    application: PartnerApplication
    # The newest match of ``me`` and ``rival`` in singles.
    match: Match
    last_day: date

    def client(self, player: Player) -> Client:
        return _signed_in(player.account)


def _signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.fixture(autouse=True)
def _load_v2_and_clear_cache(settings: Any) -> Iterator[None]:
    settings.OPEN_ENGINE_PARAMETER_SET = "v2"
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def _ledger(
    four: list[Player], start: date, first: int, count: int, *, won: bool = False
) -> list[Match]:
    """``count`` days with a singles and a doubles match, which the first two
    of ``four`` lose clearly, or win."""
    me, partner, rival, other = four
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    games = ((11, 6), (11, 7)) if won else ((0, 11), (1, 11))
    made = []
    for day in range(first, first + count):
        for match_format, team, opponents in (
            (MatchFormat.SINGLES, [me], [rival]),
            (MatchFormat.DOUBLES, [me, partner], [rival, other]),
        ):
            match, _ = saved_match(
                match_format=match_format,
                players={Team.A: team, Team.B: opponents},
                games=games,
                event=event,
                played_on=start + timedelta(days=day),
            )
            made.append(match)
    return made


@pytest.fixture
def world() -> World:
    # One division, so that every doubles match has a category rating too.
    division = {"gender_division": "womens"}
    four = [verified_player(**division), *PlayerFactory.create_batch(3, **division)]
    me, partner, rival, other = four
    application = approved_application()
    endpoint_for(application)
    for player in (me, rival):
        link_player(application, player)
    club: Club = ClubFactory.create()
    for player in four:
        ClubMembership.objects.create(player=player, club=club)

    start = timezone.now().date() - timedelta(days=30)
    _ledger(four, start, 0, 24)
    recompute_ratings()
    live = [
        *_ledger(four, start, 24, 2),
        *_ledger(four, start, 26, 1, won=True),
        *_ledger(four, start, 27, 1),
    ]
    for match in live:
        assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED
    for player in (me, partner):
        for state in player.rating_states.all():
            assert state.rating < 2.0
    return World(
        me=me,
        partner=partner,
        rival=rival,
        other=other,
        viewer=_signed_in(UserFactory.create()),
        club=club,
        application=application,
        match=live[-2],
        last_day=live[-1].played_on,
    )


# The operations


def _get(client: Client, path: str, **params: Any) -> Any:
    response = client.get(f"{V1}{path}", params)
    assert response.status_code == 200, response.content
    return response.json()


def _partner_get(world: World, path: str, **params: Any) -> Any:
    raw = _token(world.application)
    response = Client().get(
        f"{V1}/partner{path}", params, headers={"Authorization": f"Bearer {raw}"}
    )
    assert response.status_code == 200, response.content
    return response.json()


def _player(path: str) -> Callable[[World], Any]:
    """An operation about ``me``, asked by another Account."""
    return lambda world: _get(world.viewer, f"/players/{world.me.public_code}{path}")


def _community(world: World) -> Any:
    """The charts need more players: these are rated as the engine would."""
    labels = live_config()
    for born, division in ((2000, "womens"), (1990, "mens"), (1960, "mens")):
        for rating in (0.9, 3.2, 3.7):
            for player in PlayerFactory.create_batch(
                20, birth_year=born, birth_month=1, gender_division=division
            ):
                rate(
                    player,
                    rating,
                    engine_version=engine_version(),
                    params_version=labels.params_version,
                    parameter_fingerprint=labels.parameter_fingerprint,
                )
    today = timezone.now().date()
    release_charts(ReleaseCadence.WEEKLY, weekly_charts, today=today)
    release_charts(ReleaseCadence.MONTHLY, monthly_charts, today=today)
    return _get(world.viewer, "/insights/community")


def _export(world: World) -> Any:
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        request_export(world.me.account)
    found = re.search(r"/account/export/([A-Za-z0-9_-]+)", str(mail.outbox[-1].body))
    assert found is not None
    response = world.client(world.me).post(
        f"{V1}/me/export/download",
        {"key": found.group(1)},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    return json.loads(response.content)


def _lookup_by_body(world: World) -> Any:
    raw = _token(world.application)
    response = Client().post(
        f"{V1}/partner/ratings/lookup",
        {"player": [world.me.public_code], "include_peaks": True},
        content_type="application/json",
        headers={"Authorization": f"Bearer {raw}"},
    )
    assert response.status_code == 200, response.content
    return response.json()


def _against(world: World, player: Player, rival: Player) -> dict[str, str]:
    return {
        "format": "singles",
        "team": player.public_code,
        "opponents": rival.public_code,
    }


CALLS: Final[Mapping[str, Callable[[World], Any]]] = {
    "list_rankings": lambda world: _get(
        world.viewer, "/rankings", rating_format="doubles"
    ),
    "list_club_rankings": lambda world: _get(
        world.viewer,
        f"/clubs/{world.club.public_code}/rankings",
        rating_format="singles",
    ),
    "get_community_insights": _community,
    "get_match": lambda world: _get(
        world.client(world.me), f"/matches/{world.match.public_code}"
    ),
    "list_my_matches": lambda world: _get(world.client(world.me), "/me/matches"),
    "download_data_export": _export,
    # As the players who beat the two below 2.0.
    "get_my_highlights": lambda world: _get(
        world.client(world.rival), "/me/insights/highlights", format="doubles"
    ),
    "get_my_match_map": lambda world: _get(
        world.client(world.rival), "/me/insights/match-map", format="doubles"
    ),
    "get_my_season_recap": lambda world: _get(
        world.client(world.me), "/me/insights/recap", year=world.last_day.year
    ),
    "get_my_month_recap": lambda world: _get(
        world.client(world.me),
        "/me/insights/recap/month",
        year=world.last_day.year,
        month=world.last_day.month,
    ),
    "get_match_prediction": lambda world: _get(
        world.client(world.me),
        "/me/match-prediction",
        **_against(world, world.me, world.rival),
    ),
    "get_rating_simulation": lambda world: _get(
        world.client(world.me),
        "/me/rating-simulation",
        **_against(world, world.me, world.rival),
        match_type="tournament",
        games="11-2",
    ),
    "get_partner_player_ratings": lambda world: _partner_get(
        world, f"/players/{world.me.public_code}/ratings"
    ),
    "list_partner_player_rating_history": lambda world: _partner_get(
        world, f"/players/{world.me.public_code}/rating-history"
    ),
    "lookup_partner_ratings": lambda world: _partner_get(
        world, "/ratings", player=world.me.public_code, include_peaks="true"
    ),
    "lookup_partner_ratings_by_body": _lookup_by_body,
    "search_players": lambda world: _get(
        world.viewer, "/players/search", q=world.me.first_name
    ),
    "list_player_matches": _player("/matches"),
    "get_player_ratings": _player("/ratings"),
    "list_player_rating_history": _player("/rating-history"),
    "get_player_peak_ratings": _player("/peak-ratings"),
    "get_player_stats": _player("/stats"),
}


def _numbers(value: Any, names: set[str]) -> Iterator[float]:
    """Every number under one of ``names``, at any depth."""
    if isinstance(value, list):
        for item in value:
            yield from _numbers(item, names)
    elif isinstance(value, dict):
        for name, item in value.items():
            if name in names and isinstance(item, int | float):
                yield float(item)
            else:
                yield from _numbers(item, names)


def _real_ratings() -> set[float]:
    """Every stored rating that is not sent as it is."""
    real = set(RatingState.objects.values_list("rating", flat=True))
    real |= set(RatingHistory.objects.values_list("rating", flat=True))
    for players in MatchUpdate.objects.values_list("players", flat=True):
        for values in players.values():
            real |= {values["rating_before"], values["rating_after"]}
    return {rating for rating in real if rating < 2.5}


def _properties(schema: Any, document: Any, seen: frozenset[str]) -> Iterator[str]:
    """The name of every number with decimals in ``schema``, at any depth."""
    if isinstance(schema, list):
        for item in schema:
            yield from _properties(item, document, seen)
        return
    if not isinstance(schema, dict):
        return
    reference = schema.get("$ref")
    if reference is not None:
        name = reference.rsplit("/", 1)[-1]
        if name not in seen:
            found = document["components"]["schemas"][name]
            yield from _properties(found, document, seen | {name})
        return
    for name, item in schema.get("properties", {}).items():
        options = [item, *item.get("anyOf", [])]
        if any(option.get("type") == "number" for option in options):
            yield name
        yield from _properties(item, document, seen)
    for key in ("items", "additionalProperties", "anyOf", "oneOf", "allOf"):
        yield from _properties(schema.get(key), document, seen)


def _numbers_by_operation() -> dict[str, set[str]]:
    """The numbers with decimals that each operation's answer can hold."""
    document = json.loads(json.dumps(api.get_openapi_schema(), default=str))
    found: dict[str, set[str]] = {}
    for path in document["paths"].values():
        for operation in path.values():
            answers = [
                content.get("schema")
                for status, response in operation["responses"].items()
                if str(status).startswith("2")
                for content in response.get("content", {}).values()
            ]
            found[operation["operationId"]] = set(
                _properties(answers, document, frozenset())
            )
    return found


def test_every_number_in_an_answer_is_known_here() -> None:
    names = set().union(*_numbers_by_operation().values())
    assert names == RATINGS | CHANGES | OTHER_NUMBERS


def test_every_operation_that_sends_a_rating_is_called_here() -> None:
    sending = {
        operation
        for operation, names in _numbers_by_operation().items()
        if names & (RATINGS | CHANGES)
    }
    assert sending == set(CALLS)


@pytest.mark.parametrize("operation", CALLS)
def test_no_operation_sends_a_real_rating_below_2(world: World, operation: str) -> None:
    names = _numbers_by_operation()[operation]
    real = _real_ratings()
    assert min(real) < 2.0

    body = CALLS[operation](world)

    ratings = list(_numbers(body, RATINGS))
    assert all(2.0 <= rating <= 8.0 for rating in ratings)
    assert real.isdisjoint(ratings)
    if names & RATINGS:
        # One that was compressed is there: the answer is about such a player.
        assert min(ratings) < 2.5
    if names & CHANGES:
        changes = list(_numbers(body, CHANGES))
        assert changes
        assert all(change == round(change, 2) for change in changes)


def test_the_lookup_sends_the_engines_shown_rating(world: World) -> None:
    body = CALLS["get_player_ratings"](world)
    state = world.me.rating_states.get(rating_format=RatingFormat.SINGLES)
    assert body["ratings"]["singles"]["rating"] == SHOWN(state.rating)


# What leaves OPEN another way


def test_no_webhook_event_holds_a_real_rating_below_2(world: World) -> None:
    bodies = list(WebhookEvent.objects.values_list("payload", flat=True))
    sent = list(_numbers(bodies, {"rating", "old_rating"}))
    assert min(sent) < 2.5
    assert min(sent) >= 2.0
    assert _real_ratings().isdisjoint(sent)


def test_the_card_and_the_email_show_the_shown_rating(world: World) -> None:
    link(world.me, card_app())
    card = Client().get(card_url(str(world.me.public_code))).content.decode()
    mail.outbox.clear()
    run_notices()
    [message] = [one for one in mail.outbox if one.to == [world.me.account.email]]
    for rating_format in (RatingFormat.SINGLES, RatingFormat.DOUBLES):
        real = world.me.rating_states.get(rating_format=rating_format).rating
        for text in (card, str(message.body)):
            assert two_decimals(SHOWN(real)) in text
            assert two_decimals(real) not in text


# Real to decide, shown to send


def _direct_engine(last_day: date) -> open_engine.RatingEngine:
    """The engine itself, given the same matches in the same steps."""
    ledger = sorted(counted_engine_matches(), key=open_engine.ledger_order)
    replayed = MatchUpdate.objects.filter(replay__isnull=False).values_list(
        "match__public_code", flat=True
    )
    engine = open_engine.replay(
        [match for match in ledger if match.match_id in set(replayed)],
        cfg=open_engine.Config.published("v2"),
        as_of=timezone.now().date(),
    )
    for match in ledger:
        if match.match_id not in set(replayed):
            assert engine.record(match).counted
    return engine


def test_what_is_stored_and_decided_is_the_engines_own(world: World) -> None:
    engine = _direct_engine(world.last_day)
    states = list(RatingState.objects.select_related("player"))
    assert len(states) == 4 * 3 - 2  # Singles for two, doubles and one category.
    for state in states:
        summary = engine.player_summary(
            state.player.public_code, open_engine.RatingFormat(state.rating_format)
        )
        assert (state.rating, state.rd) == (summary.rating, summary.rd)
    assert EngineSnapshot.objects.get().snapshot == engine.to_snapshot()

    mine, theirs = str(world.me.public_code), str(world.rival.public_code)
    held = {
        code: engine.player_summary(code, open_engine.RatingFormat.SINGLES).rating
        for code in (mine, theirs)
    }
    chance = predict_match_win(
        "singles",
        [(mine, held[mine])],
        [(theirs, held[theirs])],
        scoring_type="side_out",
        game_target=11,
        win_by=2,
        best_of=1,
    )
    body = CALLS["get_match_prediction"](world)
    assert body["win_percent"] == max(1, round(chance * 100))

    ranked = _get(world.viewer, "/rankings", rating_format="doubles")["entries"]
    by_rating = sorted(
        (state for state in states if state.rating_format == RatingFormat.DOUBLES),
        key=lambda state: (-state.rating, -state.reliability, state.player.public_code),
    )
    assert [entry["code"] for entry in ranked] == [
        state.player.public_code for state in by_rating
    ]


def test_every_history_change_is_the_difference_of_the_two_beside_it(
    world: World,
) -> None:
    """Across the replay and the live updates after it."""
    path = f"/players/{world.me.public_code}/rating-history"
    items = _get(world.client(world.me), path, limit=100)["items"]
    changes = 0
    for rating_format in {item["rating_format"] for item in items}:
        rows = [item for item in items if item["rating_format"] == rating_format][::-1]
        assert rows[0]["kind"] == RatingChangeKind.REPLAY
        assert rows[0]["delta"] is None
        for before, after in pairwise(rows):
            expected = float(two_decimals(after["rating"])) - float(
                two_decimals(before["rating"])
            )
            assert after["delta"] == round(expected, 2)
            changes += 1
    assert changes == 4 * 3


def test_a_matchs_change_agrees_with_the_history(world: World) -> None:
    match = CALLS["get_match"](world)
    history = CALLS["list_player_rating_history"](world)["items"]
    newest = next(item for item in history if item["rating_format"] == "singles")
    assert match["rating_change"]["delta"] == newest["delta"]
    row = MatchUpdate.objects.get(match=world.match).values_for(
        str(world.me.public_code)
    )
    assert newest["delta"] == shown_change(
        row.rating_before, row.rating_after, delta=None, params_version="v2"
    )
