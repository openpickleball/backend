"""City, region, and ratings in player search results (issue #383).

The project owner's decision (2026-11-30, ADR 0018 as amended): each
result carries the player's city, region, and current ratings, to
signed-in players only. The city and region follow the player's
``city_region_visibility`` exactly as the profile does
(``PlayerPrivacy.visible_to``); the ratings are shown as the rating lookup
shows them, with no setting (``PlayerPrivacy.shown_to_signed_in``, ADR
0097). A player who left search never appears, a player aged 13 to 17
never does by default, and nothing widens on the 18th birthday. Every rating carries its
reliability and ``demonstration: true``. Made-up data only.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

SEARCH = "/api/v1/players/search"
CITY, REGION = "Lakeview", "Made-up Region"
# Born June 2008: 18 from 2026-06-30 at UTC-12, that is 12:00 UTC.
BEFORE_18 = datetime(2026, 6, 30, 11, 59, tzinfo=UTC)
AT_18 = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The search throttle counts in the cache.
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.fixture
def viewer() -> Client:
    return signed_in(UserFactory.create())


def rated(name: str, **kwargs: Any) -> Player:
    """A player with a city and region and a singles and doubles rating."""
    player: Player = PlayerFactory.create(
        display_name=name, city=CITY, region=REGION, **kwargs
    )
    make_state(player, rating_format="singles", rating=3.75, reliability=0.5)
    make_state(player, rating_format="doubles", rating=4.25, reliability=0.75)
    return player


def results(client: Client, q: str, **params: Any) -> dict[str, dict[str, Any]]:
    response = client.get(SEARCH, {"q": q, **params})
    assert response.status_code == 200
    return {item["code"]: item for item in response.json()["items"]}


def without_percentile(rating: dict[str, Any]) -> dict[str, Any]:
    """A lookup rating without its percentile, which search never carries."""
    assert "percentile" not in rating or rating["percentile"] is None
    return {key: value for key, value in rating.items() if key != "percentile"}


def set_privacy(player: Player, **changes: str) -> None:
    update_privacy(player=player, actor=player.account, changes=changes)


def force_privacy(player: Player, **changes: str) -> None:
    """Store settings no service path would allow (a fail-closed check)."""
    PlayerPrivacy.objects.filter(player=player).update(**changes)


# What a result carries


def test_a_result_carries_city_region_and_ratings(viewer: Client) -> None:
    player = rated("Quillon Adair")

    item = results(viewer, "Quillon")[player.public_code]

    assert set(item) == {"code", "display_name", "city", "region", "ratings"}
    assert item["display_name"] == "Quillon Adair"
    assert (item["city"], item["region"]) == (CITY, REGION)
    assert set(item["ratings"]) == {"singles", "doubles"}
    assert item["ratings"]["singles"]["rating"] == 3.75
    assert item["ratings"]["singles"]["reliability"] == 0.5
    assert item["ratings"]["doubles"]["reliability"] == 0.75
    assert item["ratings"]["singles"]["reliability_level"] == "new"
    assert item["ratings"]["doubles"]["reliability_level"] == "new"


def test_every_rating_carries_reliability_and_the_demonstration_label(
    viewer: Client,
) -> None:
    player = rated("Quillon Adair")

    ratings = results(viewer, "Quillon")[player.public_code]["ratings"]

    for rating in ratings.values():
        assert rating["demonstration"] is True
        assert isinstance(rating["reliability"], float)
        assert {
            "reliability_level",
            "provisional",
            "established",
            "imported_reliability",
        } <= set(rating)


def test_ratings_match_the_rating_lookup(viewer: Client) -> None:
    player = rated("Quillon Adair")
    make_state(player, rating_format="mixed_doubles", rating=4.0, reliability=0.25)

    item = results(viewer, "Quillon")[player.public_code]
    lookup = viewer.get(f"/api/v1/players/{player.public_code}/ratings")

    assert lookup.status_code == 200
    # The lookup adds a percentile, which search never carries (#57).
    shared = {
        key: without_percentile(value)
        for key, value in lookup.json()["ratings"].items()
        if key in {"singles", "doubles"}
    }
    assert item["ratings"] == shared


def test_city_and_region_match_the_profile(viewer: Client) -> None:
    player = rated("Quillon Adair")

    item = results(viewer, "Quillon")[player.public_code]
    profile = viewer.get(f"/api/v1/players/{player.public_code}").json()

    assert (item["city"], item["region"]) == (profile["city"], profile["region"])


def test_a_player_with_no_city_or_ratings_gets_null_and_empty(
    viewer: Client,
) -> None:
    player = PlayerFactory.create(display_name="Quillon Bare", city="", region="")

    item = results(viewer, "Quillon")[player.public_code]

    assert (item["city"], item["region"]) == (None, None)
    assert item["ratings"] == {}


def test_signed_out_gets_401_and_no_details() -> None:
    rated("Quillon Adair")

    response = Client().get(SEARCH, {"q": "Quillon"})

    assert response.status_code == 401
    assert CITY not in response.content.decode()


# Each hidden setting hides its field, and only its field


def test_a_private_city_region_setting_hides_city_and_region(viewer: Client) -> None:
    player = rated("Quillon Adair")
    set_privacy(player, city_region_visibility=Visibility.PRIVATE)

    item = results(viewer, "Quillon")[player.public_code]

    assert (item["city"], item["region"]) == (None, None)
    assert set(item["ratings"]) == {"singles", "doubles"}
    profile = viewer.get(f"/api/v1/players/{player.public_code}").json()
    assert (profile["city"], profile["region"]) == (None, None)


def test_the_deprecated_rating_column_hides_nothing(viewer: Client) -> None:
    # ADR 0097: current ratings are shown to every signed-in Account, as
    # the rating lookup shows them.
    player = rated("Quillon Adair")
    force_privacy(player, rating_visibility=Visibility.PRIVATE)

    item = results(viewer, "Quillon")[player.public_code]

    assert set(item["ratings"]) == {"singles", "doubles"}
    assert (item["city"], item["region"]) == (CITY, REGION)
    lookup = viewer.get(f"/api/v1/players/{player.public_code}/ratings")
    assert lookup.status_code == 200


def test_other_settings_hide_nothing_in_search(viewer: Client) -> None:
    player = rated("Quillon Adair")
    set_privacy(player, stats_visibility=Visibility.PRIVATE)
    force_privacy(
        player,
        match_history_visibility=Visibility.PRIVATE,
        rating_history_visibility=Visibility.PRIVATE,
    )

    item = results(viewer, "Quillon")[player.public_code]

    assert item["city"] == CITY
    assert set(item["ratings"]) == {"singles", "doubles"}


def test_each_player_follows_their_own_settings(viewer: Client) -> None:
    open_player = rated("Quillon Adair")
    hidden = rated("Quillon Brook")
    set_privacy(hidden, city_region_visibility=Visibility.PRIVATE)

    found = results(viewer, "Quillon")

    assert found[open_player.public_code]["city"] == CITY
    assert found[open_player.public_code]["ratings"] != {}
    assert found[hidden.public_code]["city"] is None
    assert found[hidden.public_code]["region"] is None
    assert found[hidden.public_code]["ratings"] != {}


def test_the_player_sees_their_own_details_whatever_the_settings() -> None:
    player = rated("Quillon Adair")
    set_privacy(player, city_region_visibility=Visibility.PRIVATE)
    force_privacy(player, rating_visibility=Visibility.PRIVATE)

    item = results(signed_in(player.account), "Quillon")[player.public_code]

    assert (item["city"], item["region"]) == (CITY, REGION)
    assert set(item["ratings"]) == {"singles", "doubles"}


@pytest.mark.parametrize("category", ["mixed_doubles", "doubles_men"])
def test_another_viewer_gets_no_doubles_category(viewer: Client, category: str) -> None:
    # A doubles category names the player's gender division (ADR 0024).
    # Search lists players by name, so it shows another Account only the
    # singles and doubles ratings; listing divisions in bulk is left to the
    # division rankings and their own setting (ADR 0077).
    player = rated("Quillon Adair")
    make_state(player, rating_format=category, rating=4.0, reliability=0.25)

    response = viewer.get(SEARCH, {"q": "Quillon"})

    item = results(viewer, "Quillon")[player.public_code]
    ratings = item["ratings"]
    assert set(ratings) == {"singles", "doubles"}
    assert category not in response.content.decode()


def test_the_player_sees_their_own_doubles_categories() -> None:
    player = rated("Quillon Adair")
    make_state(player, rating_format="mixed_doubles", rating=4.0, reliability=0.25)

    item = results(signed_in(player.account), "Quillon")[player.public_code]
    lookup = signed_in(player.account).get(
        f"/api/v1/players/{player.public_code}/ratings"
    )

    assert set(item["ratings"]) == {"singles", "doubles", "mixed_doubles"}
    assert item["ratings"] == {
        key: without_percentile(value)
        for key, value in lookup.json()["ratings"].items()
    }


def test_own_and_other_results_on_one_page() -> None:
    own = rated("Quillon Adair")
    make_state(own, rating_format="mixed_doubles", rating=4.0, reliability=0.25)
    other = rated("Quillon Brook")
    make_state(other, rating_format="doubles_women", rating=4.0, reliability=0.25)

    found = results(signed_in(own.account), "Quillon")

    assert set(found[own.public_code]["ratings"]) == {
        "singles",
        "doubles",
        "mixed_doubles",
    }
    assert set(found[other.public_code]["ratings"]) == {"singles", "doubles"}


def test_another_viewer_gets_match_counts_on_singles_and_doubles(
    viewer: Client,
) -> None:
    player = rated("Quillon Adair")

    ratings = results(viewer, "Quillon")[player.public_code]["ratings"]

    assert ratings["singles"]["matches_played"] is not None
    assert ratings["doubles"]["last_played"] is not None


# Left out of search, and the age rule


def test_a_player_who_left_search_never_appears(viewer: Client) -> None:
    player = rated("Quillon Adair")
    set_privacy(player, search_visibility=Visibility.PRIVATE)

    response = viewer.get(SEARCH, {"q": "Quillon"})

    assert response.status_code == 200
    assert response.json() == {"items": []}
    assert player.public_code not in response.content.decode()
    assert CITY not in response.content.decode()


def test_a_player_aged_13_to_17_never_appears(viewer: Client) -> None:
    minor = PlayerFactory.create(
        minor=True, display_name="Quillon M.", city=CITY, region=REGION
    )
    make_state(minor, rating_format="singles")

    response = viewer.get(SEARCH, {"q": "Quillon"})

    assert response.json() == {"items": []}
    assert CITY not in response.content.decode()


def test_a_minor_forced_into_search_still_shows_no_city(
    viewer: Client,
) -> None:
    # Fail closed: even a stored search setting no path allows a minor
    # leaves the city and region behind their own setting, which starts
    # private for a player aged 13 to 17. The ratings are shown, as the
    # rating lookup shows them (ADR 0097), and the name stays "First L.".
    minor = PlayerFactory.create(
        minor=True, first_name="Quillon", last_name="Made", city=CITY, region=REGION
    )
    make_state(minor, rating_format="singles")
    force_privacy(minor, search_visibility=Visibility.SIGNED_IN)

    item = results(viewer, "Quillon")[minor.public_code]

    assert item["display_name"] == "Quillon M."
    assert (item["city"], item["region"]) == (None, None)
    assert set(item["ratings"]) == {"singles"}


def test_nothing_widens_on_the_18th_birthday(
    viewer: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timezone, "now", lambda: BEFORE_18)
    joined_at_17: Player = PlayerFactory.create(
        birth_year=2008,
        birth_month=6,
        display_name="Quillon Teen",
        city=CITY,
        region=REGION,
    )
    make_state(joined_at_17, rating_format="singles")
    monkeypatch.setattr(timezone, "now", lambda: AT_18)

    assert results(viewer, "Quillon") == {}

    # At 18 the player joins search, and only search. The ratings show
    # with no setting (ADR 0097).
    set_privacy(joined_at_17, search_visibility=Visibility.SIGNED_IN)
    item = results(viewer, "Quillon")[joined_at_17.public_code]
    assert (item["city"], item["region"]) == (None, None)
    assert set(item["ratings"]) == {"singles"}

    # The city shows once the player widens its own setting.
    set_privacy(joined_at_17, city_region_visibility=Visibility.SIGNED_IN)
    item = results(viewer, "Quillon")[joined_at_17.public_code]
    assert (item["city"], item["region"]) == (CITY, REGION)


def test_an_inactive_account_never_appears(viewer: Client) -> None:
    player = rated("Quillon Adair")
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])

    assert results(viewer, "Quillon") == {}


# A fixed number of queries


def _query_count(client: Client) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = client.get(SEARCH, {"q": "Quillon", "limit": "20"})
    assert response.status_code == 200
    return len(queries)


def test_query_count_does_not_grow_with_results(viewer: Client) -> None:
    rated("Quillon Zero")
    one = _query_count(viewer)
    for number in range(8):
        rated(f"Quillon Number{number}")
    for number in range(4):
        hidden = rated(f"Quillon Hidden{number}")
        set_privacy(hidden, city_region_visibility=Visibility.PRIVATE)
        force_privacy(hidden, rating_visibility=Visibility.PRIVATE)

    assert _query_count(viewer) == one
    assert len(results(viewer, "Quillon", limit=20)) == 13


def test_no_encrypted_field_is_read(viewer: Client) -> None:
    rated("Quillon Adair")

    with CaptureQueriesContext(connection) as queries:
        viewer.get(SEARCH, {"q": "Quillon"})

    player_queries = [
        query["sql"] for query in queries if '"players_player"' in query["sql"]
    ]
    assert player_queries
    for sql in player_queries:
        for column in ("first_name", "last_name", "birth_year", "birth_month"):
            assert f'"players_player"."{column}"' not in sql
        assert '"players_player"."gender_division"' not in sql
