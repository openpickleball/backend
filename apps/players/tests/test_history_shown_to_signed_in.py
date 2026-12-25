"""Match history is shown to every signed-in Account (issue #459, ADR 0097).

A player's confirmed matches are shown to every signed-in, active
Account while the player's Account is active, players aged 13 to 17
included. ``match_history_visibility``, ``rating_history_visibility``,
and ``rating_visibility`` are no longer offered: PATCH refuses them as
unknown keys, and ``update_privacy`` does too. Their columns stay, and
``create_player`` still writes them as before, for code running during
the deploy. Pending and disputed matches stay with the players in them,
signed-out requests still get 401, and a player whose Account is
inactive still gets the unknown-code 404. A player aged 13 to 17 keeps
"First L.". Made-up data only.
"""

from datetime import date
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.matches.models import Match, MatchFormat
from apps.matches.services import record_match
from apps.matches.workflow import confirm_match, dispute_match
from apps.players.models import (
    DEPRECATED_PRIVACY_SETTINGS,
    Player,
    PlayerPrivacy,
    Visibility,
)
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
ME_PLAYER = "/api/v1/me/player"
DEPRECATED = (
    "match_history_visibility",
    "rating_history_visibility",
    "rating_visibility",
    # Deprecated by ADR 0103: no men's or women's doubles ranking is left.
    "division_ranking_visibility",
)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def history(client: Client, code: str) -> Any:
    return client.get(f"/api/v1/players/{code}/matches")


def play(a: Player, b: Player, day: int) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=[a],
        team_b=[b],
        games=[(11, day)],
        played_on=date(2026, 3, day),
        submitted_by_user=a.account,
    ).match


@pytest.fixture
def minor() -> Player:
    return PlayerFactory.create(minor=True, first_name="Robin", last_name="Quill")


@pytest.fixture
def opponent() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def matches(minor: Player, opponent: Player) -> dict[str, Match]:
    """A confirmed, a pending, and a disputed match of the minor."""
    confirmed = play(minor, opponent, 2)
    confirm_match(confirmed, actor=minor.account)
    confirm_match(confirmed, actor=opponent.account)
    pending = play(minor, opponent, 3)
    disputed = play(minor, opponent, 4)
    dispute_match(disputed, actor=opponent.account)
    return {"confirmed": confirmed, "pending": pending, "disputed": disputed}


# Match history


def test_another_account_sees_a_minors_confirmed_matches_only(
    minor: Player, matches: dict[str, Match]
) -> None:
    response = history(signed_in(UserFactory.create()), minor.public_code)

    assert response.status_code == 200
    codes = [item["code"] for item in response.json()["items"]]
    assert codes == [matches["confirmed"].public_code]


def test_a_minor_still_sees_every_status(
    minor: Player, matches: dict[str, Match]
) -> None:
    response = history(signed_in(minor.account), minor.public_code)

    assert response.json()["count"] == 3


def test_a_minors_name_in_the_history_is_first_last_initial(
    minor: Player, matches: dict[str, Match]
) -> None:
    response = history(signed_in(UserFactory.create()), minor.public_code)

    (item,) = response.json()["items"]
    assert item["team_a"] == [{"code": minor.public_code, "display_name": "Robin Q."}]
    assert "Quill" not in response.content.decode()


def test_the_deprecated_column_no_longer_hides_the_history(
    opponent: Player, minor: Player, matches: dict[str, Match]
) -> None:
    PlayerPrivacy.objects.filter(player=opponent).update(
        match_history_visibility=Visibility.PRIVATE
    )

    response = history(signed_in(UserFactory.create()), opponent.public_code)

    assert response.status_code == 200
    assert response.json()["count"] == 1


def test_signed_out_gets_401_for_a_minor(
    minor: Player, matches: dict[str, Match]
) -> None:
    assert history(Client(), minor.public_code).status_code == 401


def test_a_minor_whose_account_is_inactive_is_the_unknown_404(
    minor: Player, matches: dict[str, Match]
) -> None:
    get_user_model().objects.filter(pk=minor.account_id).update(is_active=False)

    response = history(signed_in(UserFactory.create()), minor.public_code)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_an_inactive_viewer_is_refused(
    minor: Player, matches: dict[str, Match]
) -> None:
    viewer = UserFactory.create()
    client = signed_in(viewer)
    get_user_model().objects.filter(pk=viewer.pk).update(is_active=False)

    assert history(client, minor.public_code).status_code in (401, 404)


# The model helper


def _privacy(player: Player) -> PlayerPrivacy:
    return PlayerPrivacy.objects.select_related("player__account").get(player=player)


def test_shown_to_signed_in_needs_a_signed_in_active_viewer(minor: Player) -> None:
    privacy = _privacy(minor)
    inactive = UserFactory.create(is_active=False)

    assert privacy.shown_to_signed_in(None) is False
    assert privacy.shown_to_signed_in(AnonymousUser()) is False
    assert privacy.shown_to_signed_in(inactive) is False
    assert privacy.shown_to_signed_in(UserFactory.create()) is True
    assert privacy.shown_to_signed_in(minor.account) is True


def test_shown_to_signed_in_needs_the_players_account_active(minor: Player) -> None:
    get_user_model().objects.filter(pk=minor.account_id).update(is_active=False)
    privacy = _privacy(minor)

    assert privacy.shown_to_signed_in(UserFactory.create()) is False


# The deprecated settings are gone from the API and the service


def test_the_deprecated_settings_are_not_privacy_settings() -> None:
    assert DEPRECATED_PRIVACY_SETTINGS == DEPRECATED
    for name in DEPRECATED:
        assert name not in PlayerPrivacy.SETTINGS
        assert name not in PlayerPrivacy.FIELDS


@pytest.mark.parametrize("setting", DEPRECATED)
def test_visible_to_refuses_a_deprecated_setting(minor: Player, setting: str) -> None:
    with pytest.raises(ValueError, match="is not a privacy setting"):
        _privacy(minor).visible_to(setting, minor.account)


@pytest.mark.parametrize("setting", DEPRECATED)
@pytest.mark.parametrize("level", ["signed_in", "private"])
def test_patch_refuses_a_deprecated_setting(
    opponent: Player, setting: str, level: str
) -> None:
    before = {name: getattr(_privacy(opponent), name) for name in DEPRECATED}

    response = signed_in(opponent.account).patch(
        ME_PLAYER, {"privacy": {setting: level}}, content_type="application/json"
    )

    assert response.status_code == 422
    fields = {error["field"] for error in response.json()["errors"]}
    assert fields == {f"body.privacy.{setting}"}
    assert {name: getattr(_privacy(opponent), name) for name in DEPRECATED} == before
    assert AuditEvent.objects.count() == 0


@pytest.mark.parametrize("setting", DEPRECATED)
def test_a_deprecated_setting_beside_a_valid_one_writes_nothing(
    opponent: Player, setting: str
) -> None:
    before = _privacy(opponent).stats_visibility

    response = signed_in(opponent.account).patch(
        ME_PLAYER,
        {"privacy": {setting: "private", "stats_visibility": "private"}},
        content_type="application/json",
    )

    assert response.status_code == 422
    fields = {error["field"] for error in response.json()["errors"]}
    assert fields == {f"body.privacy.{setting}"}
    assert before == Visibility.SIGNED_IN
    assert _privacy(opponent).stats_visibility == before
    assert AuditEvent.objects.count() == 0


def test_another_account_sees_a_minors_profile_as_first_last_initial(
    minor: Player, opponent: Player
) -> None:
    response = signed_in(opponent.account).get(f"/api/v1/players/{minor.public_code}")

    assert response.status_code == 200
    assert response.json()["display_name"] == "Robin Q."


@pytest.mark.parametrize("setting", DEPRECATED)
def test_update_privacy_refuses_a_deprecated_setting(
    opponent: Player, setting: str
) -> None:
    with pytest.raises(ValueError, match="Not a field that can be changed"):
        update_privacy(
            player=opponent,
            actor=opponent.account,
            changes={setting: Visibility.SIGNED_IN},
        )


@pytest.mark.parametrize("setting", DEPRECATED)
def test_get_no_longer_shows_a_deprecated_setting(
    opponent: Player, setting: str
) -> None:
    body = signed_in(opponent.account).get(ME_PLAYER).json()

    assert setting not in body["privacy"]


# create_player still writes the deprecated columns as before


def test_a_new_adult_gets_the_deprecated_columns_signed_in(opponent: Player) -> None:
    privacy = _privacy(opponent)

    for name in DEPRECATED:
        assert getattr(privacy, name) == Visibility.SIGNED_IN


def test_a_new_minor_gets_the_deprecated_columns_private(minor: Player) -> None:
    privacy = _privacy(minor)

    for name in DEPRECATED:
        assert getattr(privacy, name) == Visibility.PRIVATE
