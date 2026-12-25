"""The age, age group, and gender division on a player's profile (issues
#404 and #563).

``GET /api/v1/players/{code}`` shows the gender division while
``gender_division_visibility`` lets the viewer, and the age in whole years
and the age group (``50+`` from 50, else null) while
``age_group_visibility`` does. Neither is ever shown before 18, not even
to the player, whatever the setting. A player aged 13 to 17 cannot turn the gender
division on (PR #487). A Player whose birth year and month or gender
division were removed shows none of them. Hidden and missing look alike
(null). ``PATCH /api/v1/me/player`` changes both settings. Made-up data
only.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import chain, repeat
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.players.models import Player, Visibility
from apps.players.schemas import player_profile_out
from apps.players.services import GENDER_DIVISION_FROM_18_MESSAGE, update_privacy
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
# 30 June 2026 at UTC-12 begins at 12:00 UTC.
BEFORE_JUNE_30 = datetime(2026, 6, 30, 11, 59, tzinfo=UTC)
JUNE_30 = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _now(monkeypatch: pytest.MonkeyPatch) -> None:
    _at(monkeypatch, NOW)


def _at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def profile(client: Client, player: Player) -> Any:
    return client.get(f"/api/v1/players/{player.public_code}")


def shown(client: Client, player: Player) -> tuple[int | None, str | None, str | None]:
    """The age, the age group, and the gender division of the answer."""
    response = profile(client, player)
    assert response.status_code == 200
    body = response.json()
    return body["age"], body["age_group"], body["gender_division"]


def _hide(player: Player, *names: str) -> None:
    update_privacy(
        player=player,
        actor=player.account,
        changes=dict.fromkeys(names, Visibility.PRIVATE),
    )


@pytest.fixture
def adult() -> Player:
    # 46 on the fixed date.
    return PlayerFactory.create(
        birth_year=1980, birth_month=3, gender_division="womens"
    )


@pytest.fixture
def senior() -> Player:
    # 52 on the fixed date.
    return PlayerFactory.create(birth_year=1974, birth_month=3, gender_division="mens")


@pytest.fixture
def viewer() -> Client:
    return signed_in(UserFactory.create())


def test_another_account_sees_the_age_and_division_while_signed_in(
    adult: Player, senior: Player, viewer: Client
) -> None:
    assert shown(viewer, adult) == (46, None, "womens")
    assert shown(viewer, senior) == (52, "50+", "mens")


def test_the_profile_shows_the_age_and_no_birth_date(
    senior: Player, viewer: Client
) -> None:
    body = profile(viewer, senior).json()

    assert set(body) == {
        "code",
        "display_name",
        "city",
        "region",
        "home_club",
        "age",
        "age_group",
        "gender_division",
        "picture",
    }
    # Only the values that are not random: the OPEN Code, the display name,
    # the city, and the region come from the factory and may hold digits.
    fixed = {
        key: value
        for key, value in body.items()
        if key not in {"code", "display_name", "city", "region"}
    }
    assert fixed == {
        "home_club": None,
        "age": 52,
        "age_group": "50+",
        "gender_division": "mens",
        "picture": None,
    }
    assert "1974" not in str(fixed)


def test_a_private_gender_division_is_null(adult: Player, viewer: Client) -> None:
    _hide(adult, "gender_division_visibility")

    assert shown(viewer, adult) == (46, None, None)


def test_a_private_age_is_null_with_its_group(senior: Player, viewer: Client) -> None:
    _hide(senior, "age_group_visibility")

    assert shown(viewer, senior) == (None, None, "mens")


def test_the_player_sees_them_all_while_private(senior: Player) -> None:
    _hide(senior, "gender_division_visibility", "age_group_visibility")

    assert shown(signed_in(senior.account), senior) == (52, "50+", "mens")


def test_the_preview_shows_the_age_another_account_sees(
    senior: Player, viewer: Client
) -> None:
    owner = signed_in(senior.account)
    path = f"/api/v1/players/{senior.public_code}"
    assert owner.get(f"{path}?view_as=signed_in").json()["age"] == 52

    _hide(senior, "age_group_visibility")

    body = owner.get(f"{path}?view_as=signed_in").json()
    assert (body["age"], body["age_group"]) == (None, None)
    assert body == viewer.get(path).json()


def test_a_minor_starts_with_none(viewer: Client) -> None:
    minor = PlayerFactory.create(minor=True, gender_division="mens")

    assert shown(viewer, minor) == (None, None, None)


def test_a_minor_who_turns_the_age_on_shows_nothing_yet(viewer: Client) -> None:
    minor = PlayerFactory.create(minor=True, gender_division="mens")
    update_privacy(
        player=minor,
        actor=minor.account,
        changes={"age_group_visibility": Visibility.SIGNED_IN},
    )

    assert shown(viewer, minor) == (None, None, None)
    # Not even the player gets an age before 18.
    assert shown(signed_in(minor.account), minor) == (None, None, "mens")


@pytest.mark.parametrize(
    ("birth_year", "before", "after"),
    [
        (2008, (None, None), (18, None)),
        (1991, (34, None), (35, None)),
        (1976, (49, None), (50, "50+")),
        (1961, (64, "50+"), (65, "50+")),
    ],
)
def test_the_age_changes_on_the_last_day_of_the_birth_month(
    monkeypatch: pytest.MonkeyPatch,
    viewer: Client,
    birth_year: int,
    before: tuple[int | None, str | None],
    after: tuple[int | None, str | None],
) -> None:
    player = PlayerFactory.create(
        birth_year=birth_year, birth_month=6, gender_division="womens"
    )

    _at(monkeypatch, BEFORE_JUNE_30)
    assert shown(viewer, player) == (*before, "womens")

    _at(monkeypatch, JUNE_30)
    assert shown(viewer, player) == (*after, "womens")


def test_a_player_who_joined_at_17_stays_hidden_at_18(
    monkeypatch: pytest.MonkeyPatch, viewer: Client
) -> None:
    # Nothing widens at 18 (ADR 0031): only the player turns the age on.
    _at(monkeypatch, BEFORE_JUNE_30)
    player = PlayerFactory.create(birth_year=2008, birth_month=6)

    _at(monkeypatch, JUNE_30)

    assert shown(viewer, player)[:2] == (None, None)
    assert shown(signed_in(player.account), player)[:2] == (18, None)


def test_one_answer_never_straddles_a_birthday(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = PlayerFactory.create(birth_year=1976, birth_month=6)
    loaded = Player.objects.select_related("account", "privacy").get(pk=player.pk)
    # The birthday begins just after the clock is first read.
    moments = chain([BEFORE_JUNE_30], repeat(JUNE_30))
    monkeypatch.setattr(timezone, "now", lambda: next(moments))

    answer = player_profile_out(loaded, player.account)

    assert (answer.age, answer.age_group) == (49, None)


def test_the_profile_takes_four_queries(
    senior: Player, viewer: Client, django_assert_num_queries: Any
) -> None:
    profile(viewer, senior)

    with django_assert_num_queries(4):
        assert profile(viewer, senior).status_code == 200


@pytest.mark.parametrize("index", [0, 1], ids=["committed", "live"])
def test_the_document_names_no_dropped_age_group(index: int) -> None:
    committed = (settings.BASE_DIR / "openapi" / "openapi.json").read_text()
    text = [committed, json.dumps(api.get_openapi_schema())][index]

    assert "50+" in text
    for dropped in ("18+", "35+", "65+", "before 19", "Never the age"):
        assert dropped not in text


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_removed_birth_year_or_month_shows_none(
    adult: Player, viewer: Client, field: str
) -> None:
    Player.objects.filter(pk=adult.pk).update(**{field: None})

    assert shown(viewer, adult) == (None, None, None)
    assert shown(signed_in(adult.account), adult) == (None, None, None)


def test_a_removed_gender_division_shows_none(adult: Player, viewer: Client) -> None:
    Player.objects.filter(pk=adult.pk).update(gender_division="")

    assert shown(viewer, adult) == (None, None, None)
    assert shown(signed_in(adult.account), adult) == (None, None, None)


def test_an_inactive_player_gets_404(adult: Player, viewer: Client) -> None:
    adult.account.is_active = False
    adult.account.save(update_fields=["is_active"])

    assert profile(viewer, adult).status_code == 404


def test_a_signed_out_request_gets_401(adult: Player) -> None:
    response = profile(Client(), adult)

    assert response.status_code == 401
    assert "gender_division" not in response.json()


# The settings through /api/v1/me/player


def test_patch_changes_both_settings(adult: Player, viewer: Client) -> None:
    owner = signed_in(adult.account)

    response = owner.patch(
        ME_PLAYER,
        {
            "privacy": {
                "gender_division_visibility": "private",
                "age_group_visibility": "private",
            }
        },
        content_type="application/json",
    )

    assert response.status_code == 200
    privacy = response.json()["privacy"]
    assert privacy["gender_division_visibility"] == "private"
    assert privacy["age_group_visibility"] == "private"
    assert owner.get(ME_PLAYER).json()["privacy"] == privacy
    [event] = AuditEvent.objects.filter(action=AuditAction.PRIVACY_CHANGE)
    assert event.before == {
        "gender_division_visibility": "signed_in",
        "age_group_visibility": "signed_in",
    }
    assert event.after == {
        "gender_division_visibility": "private",
        "age_group_visibility": "private",
    }
    assert shown(viewer, adult) == (None, None, None)


def test_a_minor_may_not_turn_the_gender_division_on(viewer: Client) -> None:
    minor = PlayerFactory.create(minor=True, gender_division="womens")

    response = signed_in(minor.account).patch(
        ME_PLAYER,
        {"privacy": {"gender_division_visibility": "signed_in"}},
        content_type="application/json",
    )

    assert response.status_code == 422
    assert [
        (error["field"], error["code"], error["message"])
        for error in response.json()["errors"]
    ] == [
        (
            "body.privacy.gender_division_visibility",
            "invalid",
            GENDER_DIVISION_FROM_18_MESSAGE,
        )
    ]
    assert shown(viewer, minor) == (None, None, None)


@pytest.mark.parametrize(
    "setting", ["gender_division_visibility", "age_group_visibility"]
)
def test_patch_refuses_an_unknown_level(adult: Player, setting: str) -> None:
    response = signed_in(adult.account).patch(
        ME_PLAYER,
        {"privacy": {setting: "zqxj"}},
        content_type="application/json",
    )

    assert response.status_code == 422
    assert "zqxj" not in str(response.json())
