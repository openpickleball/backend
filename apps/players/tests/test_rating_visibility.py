"""The deprecated ``rating_visibility`` column (issue #53, ADR 0097).

Current Ratings are shown to every signed-in Account (ADR 0097), so
``rating_visibility`` is no longer a privacy setting: the API does not
offer it and ``update_privacy`` refuses it as unknown. The column stays
until a later migration drops it, and only partner sharing reads it, as
the value ``create_player`` wrote: private for a player aged 13 to 17,
signed-in for an adult. Nobody changes it, so nothing changes at 18. The
model default is private, so a row made outside ``create_player()``
fails closed. Made-up data only.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.players.models import (
    PRIVACY_FIELDS,
    PRIVACY_SETTINGS,
    GenderDivision,
    Player,
    PlayerPrivacy,
    Visibility,
)
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
SETTING = "rating_visibility"
FIELD = "body.privacy.rating_visibility"
# Born June 2008: 18 from 2026-06-30 at UTC-12, that is 12:00 UTC.
BEFORE_18 = datetime(2026, 6, 30, 11, 59, tzinfo=UTC)
AT_18 = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


def _at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment)


def _stored(player: Player) -> str:
    return str(PlayerPrivacy.objects.get(player=player).rating_visibility)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def patch(client: Client, data: Any) -> Any:
    return client.patch(ME_PLAYER, data, content_type="application/json")


def fields(response: Any) -> set[str]:
    return {error["field"] for error in response.json()["errors"]}


@pytest.fixture
def adult() -> Player:
    return PlayerFactory.create()


# The column


def test_it_is_no_longer_a_privacy_setting() -> None:
    assert SETTING not in PRIVACY_SETTINGS
    assert SETTING not in PRIVACY_FIELDS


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
    assert privacy.rating_visibility == Visibility.PRIVATE


def test_an_adult_starts_signed_in(adult: Player) -> None:
    assert _stored(adult) == Visibility.SIGNED_IN


def test_a_minor_starts_private() -> None:
    minor = PlayerFactory.create(minor=True)

    assert _stored(minor) == Visibility.PRIVATE


# Nobody changes it


@pytest.mark.parametrize("level", [Visibility.PRIVATE, Visibility.SIGNED_IN])
def test_update_privacy_refuses_it(adult: Player, level: str) -> None:
    with pytest.raises(ValueError, match="Not a field that can be changed"):
        update_privacy(player=adult, actor=adult.account, changes={SETTING: level})

    assert _stored(adult) == Visibility.SIGNED_IN
    assert AuditEvent.objects.count() == 0


def test_a_minor_widening_through_patch_gets_422() -> None:
    minor = PlayerFactory.create(minor=True)

    response = patch(signed_in(minor.account), {"privacy": {SETTING: "signed_in"}})

    assert response.status_code == 422
    assert fields(response) == {FIELD}
    assert _stored(minor) == Visibility.PRIVATE
    assert AuditEvent.objects.count() == 0


def test_an_adult_hiding_through_patch_gets_422() -> None:
    adult = PlayerFactory.create(region="Ohio")

    response = patch(
        signed_in(adult.account),
        {"region": "Iowa", "privacy": {SETTING: "private"}},
    )

    assert response.status_code == 422
    assert FIELD in fields(response)
    assert _stored(adult) == Visibility.SIGNED_IN
    adult.refresh_from_db()
    assert adult.region == "Ohio"
    assert AuditEvent.objects.count() == 0


def test_get_no_longer_shows_it(adult: Player) -> None:
    body = signed_in(adult.account).get(ME_PLAYER).json()

    assert SETTING not in body["privacy"]


def test_turning_18_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _at(monkeypatch, BEFORE_18)
    player = PlayerFactory.create(birth_year=2008, birth_month=6)
    client = signed_in(player.account)

    _at(monkeypatch, AT_18)
    response = patch(client, {"privacy": {SETTING: "signed_in"}})

    assert response.status_code == 422
    assert _stored(player) == Visibility.PRIVATE
