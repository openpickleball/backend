"""A player's rating history at /api/v1/players/{code}/rating-history (issue #53).

Sign-in is required. The player's own Account always sees it. Another
Account sees it while the player's Account is active, with no setting,
players aged 13 to 17 included (``PlayerPrivacy.shown_to_signed_in``,
ADR 0097), as with match history. A player whose Account is inactive gets
the same 404 as an unknown or malformed code. Pages are
limit and offset, newest first, every rating format, with each item's
reliability and the demonstration label, and never a replay id or row id.

A live update names the Match behind it (``match``) and the stored change
(``delta``); a replay or removed row has neither (issue #359). The player
always sees the match code. Another Account sees it only when the Match
is confirmed now, as ``list_player_matches`` shows it; otherwise
``match`` is null. Made-up
data only.
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import (
    OFFICIAL_RATING_FORMATS,
    Match,
    MatchStatus,
    RatingFormat,
)
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.reliability import reliability_level
from apps.ratings.tests.factories import make_history, make_replay

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
MAX_OFFSET = 2**63 - 1
START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ITEM_KEYS = {
    "rating_format",
    "kind",
    "rating",
    "reliability",
    "reliability_level",
    "imported_reliability",
    "provisional",
    "established",
    "spec_version",
    "demonstration",
    "official",
    "recorded_at",
    "match",
    "delta",
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def history(client: Client, code: str, **params: Any) -> Any:
    return client.get(f"/api/v1/players/{code}/rating-history", params)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def encoded(value: object) -> object:
    """``value`` as the API's JSON encoder writes it."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def item_json(row: RatingHistory, *, match: str | None = None) -> dict[str, Any]:
    """``row`` as the API returns it, with ``match`` as the viewer sees it."""
    return {
        "rating_format": row.rating_format,
        "kind": row.kind,
        "rating": row.rating,
        "reliability": row.reliability,
        "reliability_level": reliability_level(
            row.reliability, established=row.established
        ),
        "imported_reliability": row.imported_reliability,
        "provisional": row.provisional,
        "established": row.established,
        "spec_version": row.spec_version,
        "demonstration": True,
        "official": row.rating_format in OFFICIAL_RATING_FORMATS,
        "recorded_at": encoded(row.created_at),
        "match": match,
        "delta": row.delta,
    }


def own_json(row: RatingHistory) -> dict[str, Any]:
    """``row`` as its player sees it: with the match code when it has one."""
    return item_json(row, match=None if row.match is None else row.match.public_code)


def set_deprecated(
    player: Player, level: str, setting: str = "rating_history_visibility"
) -> None:
    """Store a deprecated column (ADR 0097): nothing first-party reads it."""
    PlayerPrivacy.objects.filter(player=player).update(**{setting: level})


def deactivate(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


@pytest.fixture
def player() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def rows(player: Player) -> list[RatingHistory]:
    """A live update, a replay, and a removal, oldest first."""
    match = MatchFactory.create()
    live = make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        delta=0.125,
        created_at=START,
    )
    replay = make_history(
        player,
        rating_format=RatingFormat.SINGLES,
        rating=4.123456789,
        reliability=72.25,
        imported_reliability=55.5,
        established=True,
        calculated_as_of=date(2026, 3, 31),
        created_at=START + timedelta(days=1),
    )
    removed = make_history(
        player,
        kind=RatingChangeKind.REMOVED,
        replay=make_replay(),
        rating_format=RatingFormat.MIXED_DOUBLES,
        created_at=START + timedelta(days=2),
    )
    return [live, replay, removed]


# Who may see it


def test_a_signed_out_request_gets_401(player: Player, rows: list[Any]) -> None:
    response = history(Client(), player.public_code)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_the_player_sees_every_change_newest_first(
    player: Player, rows: list[RatingHistory]
) -> None:
    response = history(signed_in(player.account), player.public_code)

    assert response.status_code == 200
    assert response.json() == {
        "items": [own_json(row) for row in reversed(rows)],
        "count": 3,
    }


def test_the_player_sees_it_whatever_the_deprecated_column(
    player: Player, rows: list[RatingHistory]
) -> None:
    set_deprecated(player, Visibility.PRIVATE)

    response = history(signed_in(player.account), player.public_code)

    assert response.status_code == 200
    assert response.json()["count"] == 3


def test_another_account_sees_it_whatever_the_deprecated_column(
    player: Player, rows: list[RatingHistory]
) -> None:
    set_deprecated(player, Visibility.PRIVATE)

    response = history(signed_in(UserFactory.create()), player.public_code)

    assert response.status_code == 200
    assert response.json()["items"] == [item_json(row) for row in reversed(rows)]


def test_hidden_unknown_and_malformed_codes_get_the_same_404(
    player: Player, rows: list[RatingHistory]
) -> None:
    viewer = signed_in(UserFactory.create())
    inactive = PlayerFactory.create()
    make_history(inactive)
    deactivate(inactive)

    unknown = history(viewer, generate(CodeType.PLAYER))
    answers = [
        history(viewer, inactive.public_code),
        history(viewer, "not-a-code"),
        history(viewer, generate(CodeType.MATCH)),
    ]

    assert unknown.status_code == 404
    assert unknown.json() == NOT_FOUND
    for response in answers:
        assert response.status_code == 404
        assert response.json() == unknown.json()


def test_a_minor_sees_their_own_history() -> None:
    minor = PlayerFactory.create(minor=True)
    row = make_history(minor)

    response = history(signed_in(minor.account), minor.public_code)

    assert response.status_code == 200
    assert response.json()["items"] == [item_json(row)]


def test_a_minors_history_is_seen_by_another_account() -> None:
    minor = PlayerFactory.create(minor=True)
    row = make_history(minor)

    response = history(signed_in(UserFactory.create()), minor.public_code)

    assert response.status_code == 200
    assert response.json()["items"] == [item_json(row)]


# What an item holds


def test_items_hold_no_replay_or_row_id(
    player: Player, rows: list[RatingHistory]
) -> None:
    items = history(signed_in(player.account), player.public_code).json()["items"]

    for item in items:
        assert set(item) == ITEM_KEYS
        assert item["demonstration"] is True
    assert {item["kind"] for item in items} == {
        "live_update",
        "replay",
        "removed",
    }
    text = json.dumps(items)
    assert player.public_code not in text
    replay_ids = {row.replay_id for row in rows if row.replay_id is not None}
    for item in items:
        assert not {key for key in item if key in {"id", "pk", "replay"}}
        assert not {key for key in item if key.endswith("_id")}
        assert not replay_ids & {value for value in item.values() if type(value) is int}


def test_values_are_returned_as_stored(
    player: Player, rows: list[RatingHistory]
) -> None:
    items = history(signed_in(player.account), player.public_code).json()["items"]

    singles = next(item for item in items if item["rating_format"] == "singles")
    assert singles["rating"] == 4.123456789
    assert singles["reliability"] == 72.25
    assert singles["reliability_level"] == "reliable"
    assert singles["imported_reliability"] == 55.5
    assert singles["established"] is True
    assert singles["provisional"] is False


def test_each_item_carries_the_level_for_its_own_row(player: Player) -> None:
    # Never reliable while not established, however high the reliability.
    make_history(player, reliability=60.0, established=False, created_at=START)
    make_history(
        player,
        reliability=29.999,
        established=False,
        created_at=START + timedelta(days=1),
    )

    items = history(signed_in(player.account), player.public_code).json()["items"]

    assert [item["reliability_level"] for item in items] == ["new", "building"]


def test_another_players_history_is_not_included(
    player: Player, rows: list[RatingHistory]
) -> None:
    make_history(PlayerFactory.create())

    response = history(signed_in(player.account), player.public_code)

    assert response.json()["count"] == 3


def test_a_player_with_no_history_gets_an_empty_page(player: Player) -> None:
    response = history(signed_in(player.account), player.public_code)

    assert response.status_code == 200
    assert response.json() == {"items": [], "count": 0}


def test_rows_recorded_at_the_same_time_are_newest_id_first(player: Player) -> None:
    first = make_history(player, created_at=START)
    second = make_history(player, created_at=START)

    items = history(signed_in(player.account), player.public_code).json()["items"]

    assert items == [item_json(second), item_json(first)]


# Paging


def test_the_default_page_is_20(player: Player) -> None:
    for day in range(25):
        make_history(player, created_at=START + timedelta(days=day))

    body = history(signed_in(player.account), player.public_code).json()

    assert body["count"] == 25
    assert len(body["items"]) == 20


def test_limit_and_offset_page_through_newest_first(
    player: Player, rows: list[RatingHistory]
) -> None:
    body = history(
        signed_in(player.account), player.public_code, limit=1, offset=1
    ).json()

    assert body == {"items": [item_json(rows[1])], "count": 3}


def test_the_largest_limit_is_100(player: Player) -> None:
    for day in range(101):
        make_history(player, created_at=START + timedelta(days=day))
    client = signed_in(player.account)

    body = history(client, player.public_code, limit=100).json()

    assert len(body["items"]) == 100
    assert body["count"] == 101


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"limit": 0}, "query.limit"),
        ({"limit": 101}, "query.limit"),
        ({"offset": -1}, "query.offset"),
        ({"offset": MAX_OFFSET + 1}, "query.offset"),
    ],
)
def test_out_of_range_paging_gets_422(
    player: Player, params: dict[str, int], field: str
) -> None:
    response = history(signed_in(player.account), player.public_code, **params)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert [error["field"] for error in body["errors"]] == [field]


def test_largest_offset_returns_an_empty_page(player: Player) -> None:
    response = history(signed_in(player.account), player.public_code, offset=MAX_OFFSET)

    assert response.status_code == 200
    assert response.json() == {"items": [], "count": 0}


def test_a_bad_limit_gets_the_same_422_for_a_hidden_and_an_unknown_code() -> None:
    viewer = signed_in(UserFactory.create())
    inactive = PlayerFactory.create()
    deactivate(inactive)

    hidden = history(viewer, inactive.public_code, limit=0)
    unknown = history(viewer, generate(CodeType.PLAYER), limit=0)

    assert hidden.status_code == 422
    assert hidden.json() == unknown.json()


# The match behind each change (issue #359)


def confirmed_match() -> Match:
    match: Match = MatchFactory.create()
    raw_update(match, status=MatchStatus.CONFIRMED)
    return match


def test_the_player_sees_the_match_and_delta_of_a_live_update(
    player: Player, rows: list[RatingHistory]
) -> None:
    items = history(signed_in(player.account), player.public_code).json()["items"]

    live = next(item for item in items if item["kind"] == "live_update")
    assert rows[0].match is not None
    assert live["match"] == rows[0].match.public_code
    assert live["delta"] == 0.125


def test_replay_and_removed_rows_have_no_match_or_delta(
    player: Player, rows: list[RatingHistory]
) -> None:
    items = history(signed_in(player.account), player.public_code).json()["items"]

    for item in items:
        if item["kind"] in {"replay", "removed"}:
            assert item["match"] is None
            assert item["delta"] is None


def test_delta_is_returned_as_stored(player: Player) -> None:
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=MatchFactory.create(),
        delta=-0.0123456789,
    )

    (item,) = history(signed_in(player.account), player.public_code).json()["items"]

    assert item["delta"] == -0.0123456789


def test_another_account_sees_the_code_of_a_confirmed_match(player: Player) -> None:
    match = confirmed_match()
    row = make_history(
        player, kind=RatingChangeKind.LIVE_UPDATE, match=match, delta=0.25
    )

    response = history(signed_in(UserFactory.create()), player.public_code)

    assert response.json()["items"] == [item_json(row, match=match.public_code)]


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_another_account_gets_no_code_for_a_match_not_confirmed_now(
    player: Player, status: str
) -> None:
    match = MatchFactory.create()
    raw_update(match, status=status)
    row = make_history(
        player, kind=RatingChangeKind.LIVE_UPDATE, match=match, delta=0.25
    )

    other = history(signed_in(UserFactory.create()), player.public_code).json()
    own = history(signed_in(player.account), player.public_code).json()

    assert other["items"] == [item_json(row, match=None)]
    assert other["items"][0]["delta"] == 0.25
    assert match.public_code not in json.dumps(other)
    assert own["items"] == [item_json(row, match=match.public_code)]


def test_the_deprecated_match_history_column_hides_no_code(
    player: Player,
) -> None:
    match = confirmed_match()
    row = make_history(
        player, kind=RatingChangeKind.LIVE_UPDATE, match=match, delta=0.25
    )
    set_deprecated(player, Visibility.PRIVATE, "match_history_visibility")

    other = history(signed_in(UserFactory.create()), player.public_code).json()

    assert other["items"] == [item_json(row, match=match.public_code)]


def test_a_page_takes_the_same_queries_however_many_matches_it_names(
    player: Player,
) -> None:
    client = signed_in(UserFactory.create())
    history(client, player.public_code)
    with CaptureQueriesContext(connection) as none:
        history(client, player.public_code)
    for day in range(5):
        make_history(
            player,
            kind=RatingChangeKind.LIVE_UPDATE,
            match=confirmed_match(),
            delta=0.1,
            created_at=START + timedelta(days=day),
        )

    with CaptureQueriesContext(connection) as five:
        body = history(client, player.public_code).json()

    assert body["count"] == 5
    assert all(item["match"] is not None for item in body["items"])
    assert len(five.captured_queries) == len(none.captured_queries)
