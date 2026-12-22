"""The percentile in the rating lookup (issue #57, ADR 0109).

``GET /api/v1/players/{code}/ratings`` gives each item a ``percentile``:
on singles and doubles, the value the last refresh stored, while the
player is in the format's population now; null otherwise, and always
null on a category format. Every viewer gets the same value. Partner
reads and player search never carry it. Made-up data only.
"""

import json
import secrets
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import (
    Game,
    Match,
    MatchParticipant,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import MatchFactory
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings import percentiles
from apps.ratings.models import RatingChangeKind, RatingPercentile
from apps.ratings.percentiles import refresh_percentiles
from apps.ratings.services import apply_rating, record_replay
from apps.ratings.tests.factories import make_state, rating_summary, replay_provenance
from config.api import api

pytestmark = pytest.mark.django_db

CaptureOnCommit = Callable[..., Any]
AS_OF = date(2026, 3, 31)
PERCENTILE_TABLE = RatingPercentile._meta.db_table
AccessToken = get_access_token_model()


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _small_minimum(monkeypatch: pytest.MonkeyPatch) -> None:
    """Five players are enough here, so each expected value stays readable.

    These tests check what the lookup shows for a handful of players.
    The real minimum is tested in ``test_percentile_minimum.py``.
    """
    monkeypatch.setattr(percentiles, "PERCENTILE_MINIMUM_POPULATION", 5)


def rated(
    rating: float,
    *,
    rating_format: str = RatingFormat.SINGLES,
    established: bool = True,
    calculated_as_of: date | None = AS_OF,
    **player: Any,
) -> Player:
    """A player with one replayed, established rating."""
    made: Player = PlayerFactory.create(**player)
    make_state(
        made,
        rating_format=rating_format,
        rating=rating,
        established=established,
        calculated_as_of=calculated_as_of,
    )
    return made


def five_others(rating_format: str = RatingFormat.SINGLES) -> list[Player]:
    return [
        rated(value, rating_format=rating_format) for value in (1.0, 2.0, 3.0, 4.0, 5.0)
    ]


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def viewer() -> Client:
    return signed_in(UserFactory.create())


def ratings(client: Client, player: Player, **params: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/players/{player.public_code}/ratings", params)
    assert response.status_code == 200, response.json()
    found: dict[str, Any] = response.json()["ratings"]
    return found


def percentile(client: Client, player: Player, rating_format: str = "singles") -> Any:
    return ratings(client, player)[rating_format]["percentile"]


def refresh(capture: CaptureOnCommit) -> None:
    with capture(execute=True):
        refresh_percentiles()


def set_privacy(player: Player, **changes: str) -> None:
    update_privacy(player=player, actor=player.account, changes=changes)


# The field


def test_each_item_carries_the_stored_percentile(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    players = [rated(value) for value in (1.0, 2.0, 3.0, 3.0, 4.0, 5.0)]
    refresh(django_capture_on_commit_callbacks)
    client = viewer()

    assert [percentile(client, player) for player in players] == [
        0,
        20,
        40,
        40,
        80,
        100,
    ]


def test_singles_and_doubles_each_carry_their_own(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others(RatingFormat.SINGLES)
    five_others(RatingFormat.DOUBLES)
    player = rated(9.0)
    make_state(
        player,
        rating_format=RatingFormat.DOUBLES,
        rating=0.5,
        established=True,
        calculated_as_of=AS_OF,
    )
    refresh(django_capture_on_commit_callbacks)

    found = ratings(viewer(), player)

    assert found["singles"]["percentile"] == 100
    assert found["doubles"]["percentile"] == 0


def test_a_category_format_is_always_null(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    for rating_format in ("mixed_doubles", "doubles_men"):
        make_state(
            player,
            rating_format=rating_format,
            rating=9.0,
            established=True,
            calculated_as_of=AS_OF,
        )
    refresh(django_capture_on_commit_callbacks)

    found = ratings(signed_in(player.account), player)

    assert found["singles"]["percentile"] == 100
    assert found["mixed_doubles"]["percentile"] is None
    assert found["doubles_men"]["percentile"] is None


def test_null_before_any_refresh() -> None:
    five_others()
    player = rated(9.0)

    assert percentile(viewer(), player) is None


def test_every_viewer_gets_the_same_value(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    refresh(django_capture_on_commit_callbacks)
    own = signed_in(player.account)

    assert percentile(own, player) == 100
    assert percentile(viewer(), player) == 100
    preview = ratings(own, player, view_as="signed_in")
    assert preview["singles"]["percentile"] == 100
    set_privacy(player, gender_division_visibility="private")
    assert percentile(viewer(), player) == 100


# Null for players outside the population


def test_a_provisional_rating_is_null(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0, calculated_as_of=None)
    refresh(django_capture_on_commit_callbacks)

    assert percentile(signed_in(player.account), player) is None
    assert percentile(viewer(), player) is None


def test_a_rating_that_is_not_established_is_null(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0, established=False)
    refresh(django_capture_on_commit_callbacks)

    assert percentile(viewer(), player) is None


def test_a_player_aged_13_to_17_is_null_while_out_of_rankings(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    # The before-18 ranking lock keeps them out of rankings, not an age
    # test (ADR 0123).
    five_others()
    minor = rated(9.0, minor=True)
    refresh(django_capture_on_commit_callbacks)

    assert percentile(signed_in(minor.account), minor) is None
    assert percentile(viewer(), minor) is None


def test_an_adult_who_left_rankings_is_null(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    set_privacy(player, ranking_visibility="private")
    refresh(django_capture_on_commit_callbacks)

    assert percentile(viewer(), player) is None


# Leaving shows null at once, before any refresh


def test_leaving_rankings_after_a_refresh_is_null_on_the_next_request(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    refresh(django_capture_on_commit_callbacks)
    client = viewer()
    assert percentile(client, player) == 100

    with django_capture_on_commit_callbacks(execute=True):
        set_privacy(player, ranking_visibility="private")

    assert RatingPercentile.objects.filter(player=player).exists()
    assert percentile(client, player) is None
    assert percentile(signed_in(player.account), player) is None


def test_losing_established_after_a_refresh_is_null_on_the_next_request(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = PlayerFactory.create()
    replay = record_replay(replay_provenance())
    apply_rating(
        player=player,
        summary=rating_summary(
            player,
            rating_format=RatingFormat.SINGLES,
            rating=9.0,
            established=True,
            calculated_as_of=replay_provenance().as_of,
        ),
        kind=RatingChangeKind.REPLAY,
        replay=replay,
    )
    refresh(django_capture_on_commit_callbacks)
    client = viewer()
    assert percentile(client, player) == 100

    with django_capture_on_commit_callbacks(execute=True):
        # A later replay that leaves the rating not established.
        apply_rating(
            player=player,
            summary=rating_summary(
                player,
                rating_format=RatingFormat.SINGLES,
                rating=9.5,
                established=False,
                calculated_as_of=replay_provenance().as_of,
            ),
            kind=RatingChangeKind.REPLAY,
            replay=replay,
        )

    assert percentile(client, player) is None


def _singles_match(player: Player) -> Match:
    """A confirmed singles Match that counts, with ``player`` in it."""
    played: Match = MatchFactory.create(
        status=MatchStatus.CONFIRMED, participants=False, games=False
    )
    MatchParticipant.objects.create(match=played, player=player, team=Team.A)
    MatchParticipant.objects.create(
        match=played, player=PlayerFactory.create(), team=Team.B
    )
    Game.objects.create(match=played, game_number=1, team_a_score=11, team_b_score=4)
    return played


def test_a_live_update_after_a_refresh_is_null_on_the_next_request(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = PlayerFactory.create()
    replay = record_replay(replay_provenance())
    singles = {
        "rating_format": RatingFormat.SINGLES,
        "established": True,
        "calculated_as_of": replay_provenance().as_of,
    }
    apply_rating(
        player=player,
        summary=rating_summary(player, rating=9.0, **singles),
        kind=RatingChangeKind.REPLAY,
        replay=replay,
    )
    refresh(django_capture_on_commit_callbacks)
    client = viewer()
    assert percentile(client, player) == 100
    assert percentile(client, player) == 100  # Now from the cache.

    # A live update not yet replayed makes the rating provisional.
    with django_capture_on_commit_callbacks(execute=True):
        apply_rating(
            player=player,
            summary=rating_summary(
                player, rating=9.1, live_updates_since_recalculation=1, **singles
            ),
            kind=RatingChangeKind.LIVE_UPDATE,
            match=_singles_match(player),
            delta=0.1,
        )

    assert RatingPercentile.objects.filter(player=player).exists()
    found = ratings(client, player)["singles"]
    assert found["provisional"] is True
    assert found["percentile"] is None


def test_an_inactive_account_gets_the_404(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    refresh(django_capture_on_commit_callbacks)
    get_user_model().objects.filter(pk=player.account_id).update(is_active=False)

    response = viewer().get(f"/api/v1/players/{player.public_code}/ratings")

    assert response.status_code == 404


# The cache


def test_a_refresh_that_changes_a_value_shows_on_a_cached_lookup(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    others = five_others()
    player = rated(4.5)
    refresh(django_capture_on_commit_callbacks)
    client = viewer()
    assert percentile(client, player) == 80

    # Another player leaves rankings: their own scope is cleared, not this
    # player's. Only the refresh's shared scope clear updates this answer.
    with django_capture_on_commit_callbacks(execute=True):
        set_privacy(others[4], ranking_visibility="private")
    assert percentile(client, player) == 80

    refresh(django_capture_on_commit_callbacks)

    assert percentile(client, player) == 100


def test_a_refresh_that_changes_nothing_keeps_cached_answers(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    refresh(django_capture_on_commit_callbacks)
    client = viewer()
    percentile(client, player)

    refresh(django_capture_on_commit_callbacks)

    with CaptureQueriesContext(connection) as queries:
        assert percentile(client, player) == 100
    assert not any(PERCENTILE_TABLE in q["sql"] for q in queries.captured_queries)


def test_the_percentile_is_read_in_the_ratings_query(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    refresh(django_capture_on_commit_callbacks)
    client = viewer()

    with CaptureQueriesContext(connection) as miss:
        percentile(client, player)
    with CaptureQueriesContext(connection) as hit:
        percentile(client, player)

    reads = [q for q in miss.captured_queries if PERCENTILE_TABLE in q["sql"]]
    assert len(reads) == 1
    assert "ratings_ratingstate" in reads[0]["sql"]
    assert not any(PERCENTILE_TABLE in q["sql"] for q in hit.captured_queries)
    assert len(hit.captured_queries) < len(miss.captured_queries)


# Never elsewhere


def _token() -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=approved_application(ScopeSet.READ_ONLY),
        scope=Scope.RATINGS_READ,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def test_a_partner_read_never_carries_it(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0)
    refresh(django_capture_on_commit_callbacks)

    response = Client().get(
        f"/api/v1/partner/players/{player.public_code}/ratings",
        headers={"Authorization": f"Bearer {_token()}"},
    )

    assert response.status_code == 200
    assert response.json()["ratings"]["singles"]
    assert b"percentile" not in response.content


def test_player_search_never_carries_it(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    player = rated(9.0, display_name="Quillon Adair")
    refresh(django_capture_on_commit_callbacks)

    response = viewer().get("/api/v1/players/search", {"q": "Quillon"})

    assert response.status_code == 200
    [item] = response.json()["items"]
    assert item["code"] == player.public_code
    assert item["ratings"]["singles"]
    assert b"percentile" not in response.content


def test_only_the_lookup_documents_it() -> None:
    # Through JSON, as served: status codes become string keys.
    document = json.loads(json.dumps(api.get_openapi_schema()))
    schemas = document["components"]["schemas"]

    holding = {
        name
        for name, schema in schemas.items()
        if "percentile" in schema.get("properties", {})
    }

    assert holding == {"LookupRatingOut"}
    assert "percentile" not in schemas["RatingOut"]["properties"]
    partner = document["paths"]["/api/v1/partner/players/{code}/ratings"]["get"]
    assert partner["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PlayerRatingsOut"
    }
    lookup = document["paths"]["/api/v1/players/{code}/ratings"]["get"]
    assert lookup["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PlayerRatingLookupOut"
    }
    field = schemas["LookupRatingOut"]["properties"]["percentile"]
    assert "percentile" in schemas["LookupRatingOut"]["required"]
    assert {"type": "integer", "minimum": 0, "maximum": 100} in field["anyOf"]
    assert {"type": "null"} in field["anyOf"]
    assert "fewer than 20 players" in field["description"]
    assert "fewer than 20 players" in " ".join(lookup["description"].split())
