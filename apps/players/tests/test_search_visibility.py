"""Leaving player search, and the under-18 search and city locks (#323).

``search_visibility`` decides whether a player appears in player search:
``signed_in`` for found, ``private`` for left out, to every viewer, the
player included. A player created as an adult starts in search; one
created at 13 to 17 starts out of it, with the city and region private
too. While a player is 13 to 17 (or has no birth year and month), neither
``search_visibility`` nor ``city_region_visibility`` can be widened, nor
``ranking_visibility`` (ADR 0097), ``gender_division_visibility``
(PR #487), or ``club_visibility`` (#884).
Narrowing and an unchanged value are always accepted, and nothing changes
at 18. Leaving search hides nothing else: the player can still be named
in a match by OPEN Code. Made-up data only.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.matches.models import Match, MatchParticipant
from apps.players.models import (
    PRIVACY_SETTINGS,
    GenderDivision,
    Player,
    PlayerPrivacy,
    Visibility,
)
from apps.players.services import (
    CITY_REGION_FROM_18_MESSAGE,
    CLUBS_FROM_18_MESSAGE,
    GENDER_DIVISION_FROM_18_MESSAGE,
    RANKINGS_FROM_18_MESSAGE,
    SEARCH_FROM_18_MESSAGE,
    update_privacy,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
SEARCH = "/api/v1/players/search"
MATCHES = "/api/v1/matches/"
SEARCH_SETTING = "search_visibility"
CITY_SETTING = "city_region_visibility"
# The main ranking switch is locked the same way (ADR 0097).
RANKING_SETTING = "ranking_visibility"
# So is the gender division, which a doubles category rating also names
# (PR #487).
GENDER_SETTING = "gender_division_visibility"
CLUB_SETTING = "club_visibility"
LOCKED = (SEARCH_SETTING, CITY_SETTING, RANKING_SETTING, GENDER_SETTING, CLUB_SETTING)
MESSAGES = {
    SEARCH_SETTING: SEARCH_FROM_18_MESSAGE,
    CITY_SETTING: CITY_REGION_FROM_18_MESSAGE,
    RANKING_SETTING: RANKINGS_FROM_18_MESSAGE,
    GENDER_SETTING: GENDER_DIVISION_FROM_18_MESSAGE,
    CLUB_SETTING: CLUBS_FROM_18_MESSAGE,
}
# Born June 2008: 18 from 2026-06-30 at UTC-12, that is 12:00 UTC.
BEFORE_18 = datetime(2026, 6, 30, 11, 59, tzinfo=UTC)
AT_18 = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The search throttle counts in the cache.
    cache.clear()
    yield
    cache.clear()


def _at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment)


def _stored(player: Player, setting: str) -> str:
    return str(getattr(PlayerPrivacy.objects.get(player=player), setting))


def _privacy_events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.PRIVACY_CHANGE))


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def patch(client: Client, data: Any) -> Any:
    return client.patch(ME_PLAYER, data, content_type="application/json")


def fields(response: Any) -> dict[str, tuple[str, str]]:
    return {
        error["field"]: (error["code"], error["message"])
        for error in response.json()["errors"]
    }


def found(client: Client, q: str) -> list[str]:
    response = client.get(SEARCH, {"q": q})
    assert response.status_code == 200
    return [item["code"] for item in response.json()["items"]]


def leave_search(player: Player) -> None:
    update_privacy(
        player=player,
        actor=player.account,
        changes={SEARCH_SETTING: Visibility.PRIVATE},
    )


@pytest.fixture
def minor_turning_18(monkeypatch: pytest.MonkeyPatch) -> Player:
    """A player created at 17, the minute before their 18th birthday."""
    _at(monkeypatch, BEFORE_18)
    player: Player = PlayerFactory.create(birth_year=2008, birth_month=6)
    return player


# The setting


def test_the_setting_comes_after_the_earlier_settings() -> None:
    # The ranking settings (#322) come after it. ADR 0097 retired three
    # earlier settings, which left the tuple.
    assert PRIVACY_SETTINGS[5] == SEARCH_SETTING
    assert PlayerPrivacy.SETTINGS[5] == SEARCH_SETTING
    assert PRIVACY_SETTINGS[:5] == (
        "city_region_visibility",
        "stats_visibility",
        "club_visibility",
        "gender_division_visibility",
        "age_group_visibility",
    )


def test_the_model_default_is_private() -> None:
    player = Player.objects.create(
        account=UserFactory.create(),
        display_name="Raw M.",
        birth_year=1990,
        birth_month=1,
        gender_division=GenderDivision.MENS,
    )

    privacy = PlayerPrivacy.objects.create(player=player)

    privacy.refresh_from_db()
    assert privacy.search_visibility == Visibility.PRIVATE


def test_an_adult_starts_in_search() -> None:
    adult = PlayerFactory.create()

    assert _stored(adult, SEARCH_SETTING) == Visibility.SIGNED_IN
    assert _stored(adult, CITY_SETTING) == Visibility.SIGNED_IN


def test_a_minor_starts_out_of_search_with_the_city_private() -> None:
    minor = PlayerFactory.create(minor=True)

    assert _stored(minor, SEARCH_SETTING) == Visibility.PRIVATE
    assert _stored(minor, CITY_SETTING) == Visibility.PRIVATE


# The under-18 lock


@pytest.mark.parametrize("setting", LOCKED)
def test_a_minor_cannot_widen(setting: str) -> None:
    minor = PlayerFactory.create(minor=True)

    with pytest.raises(ValidationError) as refused:
        update_privacy(
            player=minor,
            actor=minor.account,
            changes={setting: Visibility.SIGNED_IN},
        )

    assert refused.value.message_dict == {setting: [MESSAGES[setting]]}
    assert refused.value.error_dict[setting][0].code == "invalid"
    assert _stored(minor, setting) == Visibility.PRIVATE
    assert _privacy_events() == []


def test_a_refused_widen_changes_no_other_setting() -> None:
    minor = PlayerFactory.create(minor=True)

    with pytest.raises(ValidationError):
        update_privacy(
            player=minor,
            actor=minor.account,
            changes={
                "stats_visibility": Visibility.SIGNED_IN,
                SEARCH_SETTING: Visibility.SIGNED_IN,
            },
        )

    assert _stored(minor, "stats_visibility") == Visibility.PRIVATE
    assert _privacy_events() == []


@pytest.mark.parametrize("setting", LOCKED)
def test_a_minor_sending_the_stored_value_is_accepted(setting: str) -> None:
    minor = PlayerFactory.create(minor=True)

    update_privacy(
        player=minor, actor=minor.account, changes={setting: Visibility.PRIVATE}
    )

    assert _stored(minor, setting) == Visibility.PRIVATE
    assert _privacy_events() == []


@pytest.mark.parametrize("setting", LOCKED)
def test_a_minor_with_a_stored_wider_value_may_narrow_and_resend_it(
    setting: str,
) -> None:
    # A row widened before the lock (a raw write here): resending it is
    # accepted, and narrowing it is too.
    minor = PlayerFactory.create(minor=True)
    PlayerPrivacy.objects.filter(player=minor).update(**{setting: "signed_in"})

    update_privacy(
        player=minor, actor=minor.account, changes={setting: Visibility.SIGNED_IN}
    )
    update_privacy(
        player=minor, actor=minor.account, changes={setting: Visibility.PRIVATE}
    )

    assert _stored(minor, setting) == Visibility.PRIVATE
    [event] = _privacy_events()
    assert event.before == {setting: "signed_in"}
    assert event.after == {setting: "private"}


@pytest.mark.parametrize("setting", LOCKED)
@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_no_birth_year_or_month_cannot_widen(setting: str, field: str) -> None:
    # Fails closed, as the name format lock does.
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).update(**{setting: "private"})
    Player.objects.filter(pk=player.pk).update(**{field: None})
    player.refresh_from_db()

    with pytest.raises(ValidationError) as refused:
        update_privacy(
            player=player, actor=player.account, changes={setting: Visibility.SIGNED_IN}
        )

    assert refused.value.message_dict == {setting: [MESSAGES[setting]]}


@pytest.mark.parametrize("setting", LOCKED)
def test_an_adult_may_narrow_and_widen(setting: str) -> None:
    adult = PlayerFactory.create()

    update_privacy(
        player=adult, actor=adult.account, changes={setting: Visibility.PRIVATE}
    )
    assert _stored(adult, setting) == Visibility.PRIVATE
    update_privacy(
        player=adult, actor=adult.account, changes={setting: Visibility.SIGNED_IN}
    )

    assert _stored(adult, setting) == Visibility.SIGNED_IN
    assert len(_privacy_events()) == 2


@pytest.mark.parametrize("setting", LOCKED)
def test_nothing_changes_at_18_but_the_player_may_then_widen(
    monkeypatch: pytest.MonkeyPatch, minor_turning_18: Player, setting: str
) -> None:
    player = minor_turning_18
    with pytest.raises(ValidationError):
        update_privacy(
            player=player, actor=player.account, changes={setting: Visibility.SIGNED_IN}
        )

    _at(monkeypatch, AT_18)
    assert _stored(player, setting) == Visibility.PRIVATE
    update_privacy(
        player=player, actor=player.account, changes={setting: Visibility.SIGNED_IN}
    )

    assert _stored(player, setting) == Visibility.SIGNED_IN


# Player search


def test_a_player_who_left_search_is_not_found() -> None:
    stays = PlayerFactory.create(display_name="Quillon Stays")
    leaves = PlayerFactory.create(display_name="Quillon Leaves")
    leave_search(leaves)

    assert found(signed_in(UserFactory.create()), "quillon") == [stays.public_code]


def test_a_player_who_left_search_does_not_find_themselves() -> None:
    leaves = PlayerFactory.create(display_name="Quillon Leaves")
    leave_search(leaves)

    assert found(signed_in(leaves.account), "quillon") == []


def test_a_minor_is_not_found_by_default() -> None:
    PlayerFactory.create(minor=True, display_name="Quillon M.")

    assert found(signed_in(UserFactory.create()), "quillon") == []


def test_a_player_back_in_search_is_found() -> None:
    adult = PlayerFactory.create(display_name="Quillon Back")
    leave_search(adult)
    update_privacy(
        player=adult,
        actor=adult.account,
        changes={SEARCH_SETTING: Visibility.SIGNED_IN},
    )

    assert found(signed_in(UserFactory.create()), "quillon") == [adult.public_code]


def test_a_player_without_a_privacy_row_is_not_found() -> None:
    Player.objects.create(
        account=UserFactory.create(),
        display_name="Quillon Raw",
        birth_year=1990,
        birth_month=1,
        gender_division=GenderDivision.MENS,
    )

    assert found(signed_in(UserFactory.create()), "quillon") == []


def test_a_player_who_left_search_can_still_be_named_in_a_match() -> None:
    players = [PlayerFactory.create() for _ in range(4)]
    leave_search(players[3])
    body = {
        "format": "doubles",
        "played_on": "2026-06-01",
        "team_a": [p.public_code for p in players[:2]],
        "team_b": [p.public_code for p in players[2:]],
        "games": [{"team_a": 11, "team_b": 7}],
        "best_of": 1,
    }

    response = signed_in(players[0].account).post(
        MATCHES, body, content_type="application/json"
    )

    assert response.status_code == 201, response.json()
    match = Match.objects.get()
    assert MatchParticipant.objects.filter(match=match, player=players[3]).exists()


# PATCH /api/v1/me/player


def test_get_shows_the_setting() -> None:
    adult = PlayerFactory.create()

    body = signed_in(adult.account).get(ME_PLAYER).json()

    assert body["privacy"][SEARCH_SETTING] == "signed_in"


def test_an_adult_leaves_search_through_patch() -> None:
    adult = PlayerFactory.create(display_name="Quillon Patch")
    client = signed_in(adult.account)

    response = patch(client, {"privacy": {SEARCH_SETTING: "private"}})

    assert response.status_code == 200
    assert response.json()["privacy"][SEARCH_SETTING] == "private"
    assert found(client, "quillon") == []
    [event] = _privacy_events()
    assert event.after == {SEARCH_SETTING: "private"}


@pytest.mark.parametrize("setting", LOCKED)
def test_a_minor_widening_through_patch_gets_422(setting: str) -> None:
    minor = PlayerFactory.create(minor=True, city="Springfield")

    response = patch(
        signed_in(minor.account),
        {"city": "Shelbyville", "privacy": {setting: "signed_in"}},
    )

    assert response.status_code == 422
    assert fields(response) == {
        f"body.privacy.{setting}": ("invalid", MESSAGES[setting])
    }
    assert _stored(minor, setting) == Visibility.PRIVATE
    minor.refresh_from_db()
    assert minor.city == "Springfield"
    assert AuditEvent.objects.count() == 0


@pytest.mark.parametrize("setting", LOCKED)
def test_a_minor_narrowing_through_patch_is_accepted(setting: str) -> None:
    minor = PlayerFactory.create(minor=True)

    response = patch(signed_in(minor.account), {"privacy": {setting: "private"}})

    assert response.status_code == 200
    assert response.json()["privacy"][setting] == "private"
