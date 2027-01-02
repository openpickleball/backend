"""The rating change on each match of a player's match list (issue #787).

``GET /api/v1/players/{code}/matches`` gives each match ``rating_change``:
the listed player's own change, in singles for a singles match and in
overall doubles for every doubles match. Others, and the player's preview,
get their live update row for the match, as their rating history stores it
(ADR 0156). The player gets the newest calculation (ADR 0166). Never the
viewer's. Under set ``v1`` it is the stored delta (ADR 0170). Anyone but the
player gets null when another player in the match has an inactive Account. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext

from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.player_matches import PlayerMatchPagination
from apps.matches.schemas import with_match_details
from apps.matches.tests.factories import raw_update
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.tests.builders import MIXED, saved_match
from apps.ratings.tests.factories import make_history, make_match_update
from config.api import api

pytestmark = pytest.mark.django_db

CHANGE_KEYS = {"delta", "provisional", "demonstration"}
FIRST_DAY = date(2026, 3, 1)
MENS = {Team.A: (GenderDivision.MENS,) * 2, Team.B: (GenderDivision.MENS,) * 2}
WOMENS = {Team.A: (GenderDivision.WOMENS,) * 2, Team.B: (GenderDivision.WOMENS,) * 2}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def stranger() -> Player:
    """A signed-in player who played in none of the matches."""
    player: Player = PlayerFactory.create()
    return player


def signed_in(player: Player) -> Client:
    client = Client()
    client.force_login(player.account)
    return client


def changes(viewer: Player, listed: Player, **params: Any) -> dict[str, Any]:
    """Each listed match's ``rating_change``, by the match's code."""
    response = signed_in(viewer).get(
        f"/api/v1/players/{listed.public_code}/matches", params
    )
    assert response.status_code == 200, response.content
    return {item["code"]: item["rating_change"] for item in response.json()["items"]}


def live(
    player: Player,
    match: Match,
    rating_format: str | None = None,
    delta: float | None = 0.125,
    **values: Any,
) -> RatingHistory:
    """A live update row of ``player`` for ``match``, by default in the
    format ``rating_change`` reads: singles, or overall doubles."""
    return make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        rating_format=rating_format or match.format,
        delta=delta,
        **values,
    )


def newest(player: Player, match: Match, delta: float = 0.125) -> None:
    """The newest calculation of ``match``, which only ``player`` reads."""
    make_match_update(
        match,
        None,
        {player: (3.5, 50.0)},
        rating_format=match.format,
        deltas={player: delta},
    )


def deactivate(player: Player) -> None:
    get_user_model().objects.filter(pk=player.account_id).update(is_active=False)


def _singles(
    players: dict[Team, list[Player]] | None = None, day: int = 0
) -> tuple[Match, Player, Player]:
    match, made = saved_match(
        match_format=MatchFormat.SINGLES,
        players=players,
        played_on=FIRST_DAY + timedelta(days=day),
    )
    return match, made[Team.A][0], made[Team.B][0]


def test_another_player_sees_the_stored_change_of_a_singles_match(
    stranger: Player,
) -> None:
    match, listed, _ = _singles()
    live(listed, match, delta=-0.0371, live_updates_since_recalculation=1)

    assert changes(stranger, listed)[match.public_code] == {
        "delta": -0.0371,
        "provisional": True,
        "demonstration": True,
    }


def test_the_provisional_label_is_the_rows_own(stranger: Player) -> None:
    match, listed, _ = _singles()
    live(
        listed,
        match,
        calculated_as_of=FIRST_DAY,
        live_updates_since_recalculation=0,
    )

    assert changes(stranger, listed)[match.public_code]["provisional"] is False


@pytest.mark.parametrize(
    ("divisions", "category"),
    [
        (MIXED, RatingFormat.MIXED_DOUBLES),
        (MENS, RatingFormat.DOUBLES_MEN),
        (WOMENS, RatingFormat.DOUBLES_WOMEN),
    ],
)
def test_a_category_match_shows_overall_doubles_never_its_category(
    stranger: Player, divisions: dict[Team, tuple[str, ...]], category: str
) -> None:
    match, players = saved_match(divisions=divisions)
    assert match.rating_format == category
    listed = players[Team.A][0]
    live(listed, match, category, delta=0.25)

    assert changes(stranger, listed)[match.public_code] is None

    live(listed, match, RatingFormat.DOUBLES, delta=-0.5)

    assert changes(stranger, listed)[match.public_code]["delta"] == -0.5


def test_a_plain_doubles_match_shows_overall_doubles(stranger: Player) -> None:
    match, players = saved_match(rating_format=RatingFormat.DOUBLES)
    listed = players[Team.B][1]
    live(listed, match, delta=0.0625)

    assert changes(stranger, listed)[match.public_code]["delta"] == 0.0625


@pytest.mark.parametrize("match_format", list(MatchFormat))
def test_no_change_in_the_rating_is_zero_not_null(
    stranger: Player, match_format: str
) -> None:
    match, players = saved_match(match_format=match_format)
    listed = players[Team.A][0]
    live(listed, match, delta=0.0)

    change = changes(stranger, listed)[match.public_code]

    assert change is not None
    assert change["delta"] == 0.0


def test_a_player_aged_13_to_17_is_shown_like_an_adult(stranger: Player) -> None:
    minor = PlayerFactory.create(minor=True)
    match, _, _ = _singles({Team.A: [minor], Team.B: [PlayerFactory.create()]})
    live(minor, match, delta=0.2)

    assert changes(stranger, minor)[match.public_code]["delta"] == 0.2


# Whose change it is


def test_a_viewer_who_played_sees_the_listed_players_change() -> None:
    match, players = saved_match()
    listed, partner = players[Team.A]
    opponent = players[Team.B][0]
    for player, delta in ((listed, 0.1), (partner, 0.2), (opponent, -0.3)):
        live(player, match, delta=delta)
    newest(listed, match, delta=0.1)

    for viewer in (listed, partner, opponent):
        assert changes(viewer, listed)[match.public_code]["delta"] == 0.1


def test_the_viewers_own_change_never_stands_in_for_the_players() -> None:
    match, listed, viewer = _singles()
    live(viewer, match, delta=-0.3)

    assert changes(viewer, listed)[match.public_code] is None


def test_each_match_gets_its_own_change(stranger: Player) -> None:
    first, listed, opponent = _singles()
    teams = {Team.A: [listed], Team.B: [opponent]}
    second, _, _ = _singles(teams, day=1)
    third, _, _ = _singles(teams, day=2)
    live(listed, first, delta=0.1)
    live(listed, third, delta=-0.3)

    shown = changes(stranger, listed)

    assert shown[first.public_code]["delta"] == 0.1
    assert shown[second.public_code] is None
    assert shown[third.public_code]["delta"] == -0.3


# Null: the match does not count now, or no live update names it


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_does_not_count_shows_no_change(status: str) -> None:
    # Only the player's own list holds such a match.
    match, listed, _ = _singles()
    newest(listed, match)
    assert changes(listed, listed)[match.public_code] is not None
    raw_update(match, status=status)

    assert changes(listed, listed)[match.public_code] is None


def test_a_held_match_shows_no_change(stranger: Player) -> None:
    match, listed, opponent = _singles()
    other, _, _ = _singles({Team.A: [listed], Team.B: [opponent]}, day=1)
    for made in (match, other):
        live(listed, made)
        newest(listed, made)
    MatchFlag.objects.create(
        match=other, duplicate_of=match, reason=FlagReason.POSSIBLE_DUPLICATE
    )

    for viewer in (stranger, listed):
        assert changes(viewer, listed) == {
            match.public_code: None,
            other.public_code: None,
        }


def test_a_match_rated_only_by_a_replay_shows_no_change(stranger: Player) -> None:
    match, listed, _ = _singles()
    make_history(listed, rating_format=RatingFormat.SINGLES)

    for viewer in (stranger, listed):
        assert changes(viewer, listed)[match.public_code] is None


def test_a_live_update_with_no_stored_delta_shows_no_change(stranger: Player) -> None:
    match, listed, _ = _singles()
    live(listed, match, delta=None)

    assert changes(stranger, listed)[match.public_code] is None


# Another player in the match whose Account is inactive


def test_an_inactive_singles_opponent_hides_the_change(stranger: Player) -> None:
    match, listed, opponent = _singles()
    shown, _, _ = _singles({Team.A: [listed], Team.B: [PlayerFactory.create()]}, day=1)
    live(listed, match, delta=0.1)
    newest(listed, match, delta=0.1)
    live(listed, shown, delta=0.2)
    deactivate(opponent)

    others = changes(stranger, listed)
    assert others[match.public_code] is None
    # Only that match: the others keep theirs.
    assert others[shown.public_code]["delta"] == 0.2
    assert changes(listed, listed)[match.public_code]["delta"] == 0.1


@pytest.mark.parametrize(
    ("team", "index"), [(Team.A, 1), (Team.B, 0), (Team.B, 1)], ids=str
)
def test_one_inactive_player_in_a_doubles_match_hides_the_change(
    stranger: Player, team: Team, index: int
) -> None:
    match, players = saved_match()
    listed = players[Team.A][0]
    live(listed, match, delta=0.1)
    newest(listed, match, delta=0.1)
    hidden = players[team][index]
    deactivate(hidden)

    assert changes(stranger, listed)[match.public_code] is None
    # A viewer who played in the match gets no more than a stranger.
    for viewer in (*players[Team.A][1:], *players[Team.B]):
        if viewer != hidden:
            assert changes(viewer, listed)[match.public_code] is None
    assert changes(listed, listed)[match.public_code]["delta"] == 0.1


# The player's preview of their own list


def test_the_preview_shows_what_another_signed_in_player_sees(
    stranger: Player,
) -> None:
    match, listed, _ = _singles()
    hidden, _, gone = _singles(
        {Team.A: [listed], Team.B: [PlayerFactory.create()]}, day=1
    )
    live(listed, match, delta=0.1)
    live(listed, hidden, delta=0.2)
    newest(listed, hidden, delta=0.2)
    deactivate(gone)

    preview = changes(listed, listed, view_as="signed_in")

    assert preview == changes(stranger, listed)
    assert preview[match.public_code]["delta"] == 0.1
    assert preview[hidden.public_code] is None
    assert changes(listed, listed)[hidden.public_code]["delta"] == 0.2


# Reading a page


def _page_queries(viewer: Player, listed: Player) -> int:
    client = signed_in(viewer)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(
            f"/api/v1/players/{listed.public_code}/matches", {"limit": 100}
        )
    assert response.status_code == 200
    assert all(item["rating_change"] for item in response.json()["items"])
    return len(queries)


def test_the_query_count_does_not_grow_with_the_matches(stranger: Player) -> None:
    match, listed, opponent = _singles()
    live(listed, match)
    one = _page_queries(stranger, listed)
    for day in range(1, 12):
        made, _, _ = _singles({Team.A: [listed], Team.B: [opponent]}, day=day)
        live(listed, made, delta=0.01 * day)

    assert _page_queries(stranger, listed) == one


def test_an_empty_page_reads_no_changes(stranger: Player) -> None:
    match, listed, _ = _singles()
    live(listed, match)

    with CaptureQueriesContext(connection) as queries:
        assert changes(stranger, listed, offset=5) == {}

    table = RatingHistory._meta.db_table
    assert not [q for q in queries if table in q["sql"]]


def test_a_page_with_no_listed_player_raises(stranger: Player) -> None:
    # Falling back to the viewer would show their change as the player's.
    request = RequestFactory().get("/")
    request.auth = stranger.account  # type: ignore[attr-defined]
    page = PlayerMatchPagination()

    with pytest.raises(AttributeError):
        page.paginate_queryset(
            with_match_details(Match.objects.order_by("pk"), stranger.account),
            PlayerMatchPagination.Input(limit=20, offset=0),
            request,
        )


# The API schema


def _component(schema: dict[str, Any], ref: dict[str, Any]) -> dict[str, Any]:
    component: dict[str, Any] = schema["components"]["schemas"][
        ref["$ref"].rsplit("/", 1)[-1]
    ]
    return component


def test_the_operation_documents_the_rating_change() -> None:
    schema = api.get_openapi_schema()
    operation = schema["paths"]["/api/v1/players/{code}/matches"]["get"]
    page = _component(
        schema, operation["responses"][200]["content"]["application/json"]["schema"]
    )
    item = _component(schema, page["properties"]["items"]["items"])

    assert item["title"] == "PlayerMatchOut"
    assert "rating_format" not in item["properties"]
    field = item["properties"]["rating_change"]
    assert "rating_change" in item["required"]
    change = _component(schema, field["anyOf"][0])
    assert set(change["properties"]) == CHANGE_KEYS
    assert "your" not in str(change).lower()
    for text in (operation["description"], field["description"]):
        words = " ".join(text.split())
        assert "replay" in words
        assert "Null never means" in words
