"""Player rankings at /api/v1/rankings (issue #259, ADR 0074) and leaving
them (issue #322, ADR 0077).

Sign-in is required. A ranking lists the established ratings in one of
the two official OPEN ratings, singles or doubles (ADR 0103), best first,
optionally in one region and city, through
the one eligibility function (``apps.ratings.rankings.ranking_candidates``).
A player appears only while their ``ranking_visibility`` is
``signed_in``, their Account is active, and they have a birth year and
month; an area ranking also needs ``city_region_visibility`` and
``area_ranking_visibility``. The deprecated ``division_ranking_visibility``
is not read (ADR 0103), and no current ratings setting is (ADR 0097). No age is read: ``ranking_visibility`` starts private for a player
aged 13 to 17 and cannot be widened before 18, so they never appear and
nothing changes at 18. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import RatingFormat
from apps.players import age
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import make_replay, make_state
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

RANKINGS = "/api/v1/rankings"
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
PINNED_NOW = float(20_833 * 86_400 + 8 * 3_600 + 30)
REGION, CITY = "Made-up Region", "Testville"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def viewer() -> Client:
    client = Client()
    client.force_login(UserFactory.create())
    return client


def ranked(
    rating: float,
    *,
    reliability: float = 70.0,
    rating_format: str = RatingFormat.DOUBLES,
    established: bool = True,
    **player: Any,
) -> Player:
    """An adult with one rating, in ``REGION`` and ``CITY`` unless given."""
    player.setdefault("region", REGION)
    player.setdefault("city", CITY)
    made: Player = PlayerFactory.create(**player)
    make_state(
        made,
        rating_format=rating_format,
        rating=rating,
        reliability=reliability,
        established=established,
    )
    return made


def get(client: Client, **params: Any) -> Any:
    params.setdefault("rating_format", "doubles")
    return client.get(RANKINGS, params)


def codes(response: Any) -> list[str]:
    assert response.status_code == 200, response.json()
    return [entry["code"] for entry in response.json()["entries"]]


def set_privacy(player: Player, **changes: str) -> None:
    update_privacy(player=player, actor=player.account, changes=changes)


# Sign-in and the answer's shape


def test_sign_in_is_required() -> None:
    response = Client().get(RANKINGS, {"rating_format": "doubles"})

    assert response.status_code == 401


def test_each_entry_shows_the_rating_with_its_reliability_and_labels(
    viewer: Client,
) -> None:
    player = ranked(4.25, reliability=81.5)

    response = get(viewer)

    assert response.status_code == 200
    assert response["Cache-Control"] is not None
    assert "no-store" in response["Cache-Control"]
    assert response.json() == {
        "rating_format": "doubles",
        "region": None,
        "city": None,
        "demonstration": True,
        "as_of": None,
        "area_too_small": False,
        "has_more": False,
        "entries": [
            {
                "rank": 1,
                "code": player.public_code,
                "display_name": player.display_name,
                "rating": 4.25,
                "reliability": 81.5,
                "reliability_level": "reliable",
                "imported_reliability": None,
                "established": True,
                "provisional": True,
                "demonstration": True,
            }
        ],
    }


def test_an_established_rating_below_60_is_still_building(viewer: Client) -> None:
    # 59.6 would round to 60, but the level reads the stored value.
    ranked(4.5, reliability=60.0)
    ranked(4.25, reliability=59.6)

    entries = get(viewer).json()["entries"]

    assert [entry["reliability_level"] for entry in entries] == [
        "reliable",
        "building",
    ]


def test_as_of_is_the_latest_replays(viewer: Client) -> None:
    make_replay(as_of=date(2026, 3, 1))
    make_replay(as_of=date(2026, 4, 1))

    assert get(viewer).json()["as_of"] == "2026-04-01"


def test_order_is_rating_then_reliability_then_code(viewer: Client) -> None:
    low = ranked(3.0)
    tied_less_reliable = ranked(4.0, reliability=60.0)
    tied_more_reliable = ranked(4.0, reliability=90.0)
    top = ranked(5.0)

    response = get(viewer)

    assert codes(response) == [
        top.public_code,
        tied_more_reliable.public_code,
        tied_less_reliable.public_code,
        low.public_code,
    ]
    # Exactly equal ratings share a rank, whatever their reliability.
    assert [entry["rank"] for entry in response.json()["entries"]] == [1, 2, 2, 4]


def test_equal_ratings_and_reliability_order_by_code(viewer: Client) -> None:
    players = [ranked(4.0, reliability=70.0) for _ in range(3)]

    response = get(viewer)

    assert codes(response) == sorted(player.public_code for player in players)
    assert [entry["rank"] for entry in response.json()["entries"]] == [1, 1, 1]


def test_one_rating_format_per_ranking(viewer: Client) -> None:
    doubles = ranked(4.0)
    singles = ranked(4.5, rating_format=RatingFormat.SINGLES)

    assert codes(get(viewer)) == [doubles.public_code]
    assert codes(get(viewer, rating_format="singles")) == [singles.public_code]


@pytest.mark.parametrize("rating_format", ["singles", "doubles"])
def test_both_official_ratings_are_offered(viewer: Client, rating_format: str) -> None:
    player = ranked(4.0, rating_format=rating_format)

    assert codes(get(viewer, rating_format=rating_format)) == [player.public_code]


@pytest.mark.parametrize(
    "rating_format", ["mixed_doubles", "doubles_men", "doubles_women"]
)
def test_no_category_ranking_is_offered(viewer: Client, rating_format: str) -> None:
    ranked(4.0, rating_format=rating_format)

    assert get(viewer, rating_format=rating_format).status_code == 422


def test_an_unknown_rating_format_is_refused(viewer: Client) -> None:
    assert get(viewer, rating_format="doubles_seniors").status_code == 422


def test_an_unknown_rating_format_is_invalid_choice_in_the_query(
    viewer: Client,
) -> None:
    response = get(viewer, rating_format="doubles_seniors")

    (item,) = response.json()["errors"]
    assert (item["field"], item["code"]) == ("query.rating_format", "invalid_choice")
    assert "doubles_seniors" not in response.content.decode()


# Who appears (ADR 0074 decision 1)


def test_only_established_ratings_appear(viewer: Client) -> None:
    ranked(5.0, established=False)
    shown = ranked(3.0)

    assert codes(get(viewer)) == [shown.public_code]


def test_the_deprecated_rating_column_is_not_read(viewer: Client) -> None:
    # ADR 0097: rankings follow ranking_visibility only.
    shown = ranked(5.0)
    PlayerPrivacy.objects.filter(player=shown).update(
        rating_visibility=Visibility.PRIVATE
    )

    assert codes(get(viewer)) == [shown.public_code]


def test_an_inactive_account_never_appears(viewer: Client) -> None:
    gone = ranked(5.0)
    get_user_model().objects.filter(pk=gone.account_id).update(is_active=False)

    assert codes(get(viewer)) == []


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_removed_birth_year_or_month_never_appears(
    viewer: Client, field: str
) -> None:
    removed = ranked(5.0)
    Player.objects.filter(pk=removed.pk).update(**{field: None})

    assert codes(get(viewer)) == []


def test_a_player_with_no_privacy_row_never_appears(viewer: Client) -> None:
    player = ranked(5.0)
    PlayerPrivacy.objects.filter(player=player).delete()

    assert codes(get(viewer)) == []


def test_a_player_aged_13_to_17_never_appears(viewer: Client) -> None:
    minor = ranked(5.0, minor=True)
    # The area setting may be widened; the main switch cannot be before 18.
    set_privacy(minor, area_ranking_visibility="signed_in")
    with pytest.raises(ValidationError):
        set_privacy(minor, ranking_visibility="signed_in")

    assert codes(get(viewer)) == []
    assert codes(get(viewer, region=REGION)) == []


def test_nothing_widens_at_18(viewer: Client) -> None:
    former_minor = ranked(5.0, minor=True)
    # The player is now an adult: their birth year moves back.
    former_minor.birth_year = 1990
    former_minor.save(update_fields=["birth_year"])

    assert codes(get(viewer)) == []

    # They appear only once they choose to join rankings.
    set_privacy(former_minor, ranking_visibility="signed_in")

    assert codes(get(viewer)) == [former_minor.public_code]


def test_no_age_is_read(viewer: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    shown = ranked(5.0)
    ranked(4.0, minor=True)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("A ranking must not read an age.")

    monkeypatch.setattr(age, "age_limit_date", refuse)
    monkeypatch.setattr(age, "is_minor", refuse)
    monkeypatch.setattr(age, "age_on", refuse, raising=False)

    assert codes(get(viewer)) == [shown.public_code]
    assert codes(get(viewer, region=REGION)) == []


def test_the_viewers_own_hidden_entry_does_not_appear() -> None:
    mine = ranked(5.0)
    other = ranked(4.0)
    set_privacy(mine, ranking_visibility="private")
    client = Client()
    client.force_login(mine.account)

    assert codes(get(client)) == [other.public_code]
    assert "my_position" not in get(client).json()


def test_the_viewers_own_entry_appears_like_anyone_elses() -> None:
    mine = ranked(5.0)
    client = Client()
    client.force_login(mine.account)

    assert codes(get(client)) == [mine.public_code]


# Leaving rankings (issue #322, ADR 0077)


def test_leaving_all_rankings_leaves_every_kind(viewer: Client) -> None:
    left = ranked(5.0)
    make_state(left, rating_format=RatingFormat.SINGLES, established=True)
    stays = [ranked(4.0) for _ in range(5)]

    set_privacy(left, ranking_visibility="private")

    assert left.public_code not in codes(get(viewer))
    assert left.public_code not in codes(get(viewer, region=REGION))
    assert left.public_code not in codes(get(viewer, rating_format="singles"))
    assert {player.public_code for player in stays} == set(codes(get(viewer)))


def test_the_main_switch_wins_over_the_area_setting(viewer: Client) -> None:
    left = ranked(5.0)
    set_privacy(
        left,
        ranking_visibility="private",
        area_ranking_visibility="signed_in",
    )

    assert codes(get(viewer)) == []


def test_leaving_again_keeps_the_per_kind_choices(viewer: Client) -> None:
    player = ranked(5.0)
    set_privacy(player, area_ranking_visibility="private")
    set_privacy(player, ranking_visibility="private")
    set_privacy(player, ranking_visibility="signed_in")

    assert player.public_code in codes(get(viewer))
    assert PlayerPrivacy.objects.get(player=player).area_ranking_visibility == (
        Visibility.PRIVATE
    )


def test_leaving_area_rankings_keeps_the_ranking_with_no_area(
    viewer: Client,
) -> None:
    left = ranked(5.0)
    others = [ranked(4.0) for _ in range(5)]
    set_privacy(left, area_ranking_visibility="private")

    assert left.public_code in codes(get(viewer))
    area = codes(get(viewer, region=REGION))
    assert left.public_code not in area
    assert set(area) == {player.public_code for player in others}


@pytest.mark.parametrize("division", ["mens", "womens"])
def test_the_deprecated_division_setting_keeps_nobody_out(
    viewer: Client, division: str
) -> None:
    # ADR 0103: no men's or women's doubles ranking is left, so the old
    # setting is read by nothing.
    player = ranked(5.0, gender_division=division)
    make_state(player, rating_format=RatingFormat.SINGLES, established=True)
    PlayerPrivacy.objects.filter(player=player).update(
        division_ranking_visibility=Visibility.PRIVATE
    )

    for kept in ("singles", "doubles"):
        assert codes(get(viewer, rating_format=kept)) == [player.public_code]


def test_a_change_takes_effect_on_the_next_request(viewer: Client) -> None:
    player = ranked(5.0)
    assert codes(get(viewer)) == [player.public_code]

    set_privacy(player, ranking_visibility="private")

    assert codes(get(viewer)) == []


def test_leaving_changes_no_rating(viewer: Client) -> None:
    player = ranked(5.0)
    before = list(RatingState.objects.filter(player=player).values())

    set_privacy(player, ranking_visibility="private")

    assert list(RatingState.objects.filter(player=player).values()) == before


def test_others_move_up_when_a_player_leaves(viewer: Client) -> None:
    left = ranked(5.0)
    second = ranked(4.0)
    set_privacy(left, ranking_visibility="private")

    assert get(viewer).json()["entries"][0] == {
        **get(viewer).json()["entries"][0],
        "code": second.public_code,
        "rank": 1,
    }


# Area rankings (ADR 0074 decision 3)


def test_the_area_matches_ignoring_case_and_spaces(viewer: Client) -> None:
    here = [ranked(4.0 + i / 10) for i in range(5)]
    ranked(5.0, region="Another Region")

    response = get(viewer, region="  made-UP region ")

    assert set(codes(response)) == {player.public_code for player in here}
    assert response.json()["region"] == "made-UP region"


def test_a_city_narrows_the_region(viewer: Client) -> None:
    town = [ranked(4.0, city="Smalltown") for _ in range(5)]
    [ranked(4.0) for _ in range(5)]
    ranked(4.0, city="Smalltown", region="Another Region")

    response = get(viewer, region=REGION, city="smalltown")

    assert set(codes(response)) == {player.public_code for player in town}
    assert response.json()["city"] == "smalltown"


def test_a_hidden_city_and_region_keep_the_player_out_of_area_rankings(
    viewer: Client,
) -> None:
    hidden = ranked(5.0)
    others = [ranked(4.0) for _ in range(5)]
    set_privacy(hidden, city_region_visibility="private")

    assert hidden.public_code in codes(get(viewer))
    assert set(codes(get(viewer, region=REGION))) == {p.public_code for p in others}
    assert set(codes(get(viewer, region=REGION, city=CITY))) == {
        p.public_code for p in others
    }


def test_an_area_with_too_few_players_lists_nobody(viewer: Client) -> None:
    for _ in range(4):
        ranked(4.0)

    response = get(viewer, region=REGION)

    assert response.json()["entries"] == []
    assert response.json()["area_too_small"] is True
    assert response.json()["has_more"] is False
    # The ranking with no area lists them.
    assert len(codes(get(viewer))) == 4
    assert get(viewer).json()["area_too_small"] is False


def test_hidden_players_do_not_count_toward_the_minimum(viewer: Client) -> None:
    players = [ranked(4.0) for _ in range(5)]
    set_privacy(players[0], city_region_visibility="private")

    assert get(viewer, region=REGION).json()["area_too_small"] is True


def test_an_area_with_the_minimum_lists_them(viewer: Client) -> None:
    players = [ranked(4.0) for _ in range(5)]

    response = get(viewer, region=REGION)

    assert response.json()["area_too_small"] is False
    assert set(codes(response)) == {player.public_code for player in players}


@override_settings(RANKING_AREA_MINIMUM=2)
def test_the_minimum_comes_from_settings(viewer: Client) -> None:
    ranked(4.0)
    ranked(4.0)

    assert get(viewer, region=REGION).json()["area_too_small"] is False


@pytest.mark.parametrize(
    "params",
    [
        {"city": CITY},
        {"region": "   "},
        {"region": REGION, "city": ""},
        {"region": "x" * 101},
        {"region": "a\x00b"},
        {"region": REGION, "city": "a\x00b"},
    ],
    ids=[
        "city_without_region",
        "blank_region",
        "blank_city",
        "long_region",
        "nul_region",
        "nul_city",
    ],
)
def test_bad_area_filters_are_refused(viewer: Client, params: dict[str, str]) -> None:
    response = get(viewer, **params)

    assert response.status_code == 422
    # Fixed text, never the value sent.
    for value in params.values():
        if value.strip():
            assert value not in response.content.decode()


# Paging, depth, and limits (ADR 0074 decision 6)


def test_pages_follow_the_order_without_overlap(viewer: Client) -> None:
    players = [ranked(5.0 - i / 10) for i in range(7)]

    first = get(viewer, limit=3)
    second = get(viewer, limit=3, offset=3)
    last = get(viewer, limit=3, offset=6)

    assert codes(first) + codes(second) + codes(last) == [
        p.public_code for p in players
    ]
    assert [first.json()["has_more"], second.json()["has_more"]] == [True, True]
    assert last.json()["has_more"] is False
    assert [e["rank"] for e in second.json()["entries"]] == [4, 5, 6]


def test_the_default_page_is_the_page_size(viewer: Client) -> None:
    for i in range(26):
        ranked(5.0 - i / 100)

    response = get(viewer)

    assert len(codes(response)) == 25
    assert response.json()["has_more"] is True


@override_settings(RANKING_DEPTH=4)
def test_no_ranking_goes_past_the_depth(viewer: Client) -> None:
    for i in range(6):
        ranked(5.0 - i / 10)

    last = get(viewer, limit=2, offset=2)

    assert len(codes(last)) == 2
    assert last.json()["has_more"] is False
    assert get(viewer, limit=2, offset=3).status_code == 422
    # The default limit is the page size, which passes the depth here.
    assert get(viewer).status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 26},
        {"offset": -1},
        {"offset": 76, "limit": 25},
        {"offset": 100},
    ],
)
def test_page_limits_are_refused(viewer: Client, params: dict[str, int]) -> None:
    assert get(viewer, **params).status_code == 422


def test_the_deepest_page_is_allowed(viewer: Client) -> None:
    assert get(viewer, offset=75).status_code == 200
    assert get(viewer, offset=80).status_code == 422
    assert get(viewer, offset=99, limit=1).status_code == 200


def test_no_count_is_returned(viewer: Client) -> None:
    ranked(4.0)

    body = get(viewer).json()

    assert not {"count", "total"} & set(body)


def test_the_query_count_does_not_grow_with_the_page(viewer: Client) -> None:
    ranked(4.0)
    with CaptureQueriesContext(connection) as one:
        get(viewer)
    for _ in range(10):
        ranked(4.0)
    with CaptureQueriesContext(connection) as eleven:
        get(viewer)

    assert len(eleven) == len(one)


# The throttle (ADR 0074 decision 6)


@override_settings(API_RANKING_THROTTLE_PER_MINUTE=2)
def test_rankings_have_their_own_throttle(
    viewer: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: PINNED_NOW))

    statuses = [get(viewer).status_code for _ in range(3)]
    refused = get(viewer)

    assert statuses == [200, 200, 429]
    assert refused.json() == THROTTLED
    assert "Retry-After" in refused
    # The Account throttle still allows other operations.
    assert viewer.get("/api/v1/accounts/me").status_code == 200


@override_settings(API_RANKING_THROTTLE_PER_MINUTE=100, API_RANKING_THROTTLE_PER_DAY=2)
def test_the_day_window_comes_from_settings(
    viewer: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: PINNED_NOW))

    assert [get(viewer).status_code for _ in range(3)] == [200, 200, 429]
