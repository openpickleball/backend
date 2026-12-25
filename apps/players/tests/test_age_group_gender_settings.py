"""The age group and gender division privacy settings (issue #404).

``gender_division_visibility`` and ``age_group_visibility`` are ordinary
visibility settings: an adult starts signed-in, a player created at 13 to
17 starts private, nothing widens at 18, and the player may change either
with the usual ``privacy.change`` Audit Event. A player aged 13 to 17 may
turn the age group on, never the gender division (PR #487), which a
doubles category rating also names. Their model
default is private, so a row made outside ``create_player()`` fails
closed. Made-up data only.
"""

from datetime import UTC, datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.players.models import GenderDivision, Player, PlayerPrivacy, Visibility
from apps.players.services import GENDER_DIVISION_FROM_18_MESSAGE, update_privacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

NEW_SETTINGS = ("gender_division_visibility", "age_group_visibility")
# Born June 2008: 18 from 2026-06-30 at UTC-12, that is 12:00 UTC.
BEFORE_18 = datetime(2026, 6, 30, 11, 59, tzinfo=UTC)
AT_18 = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


def _at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment)


def _levels(player: Player) -> dict[str, str]:
    privacy = PlayerPrivacy.objects.get(player=player)
    return {name: getattr(privacy, name) for name in NEW_SETTINGS}


def _privacy_events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.PRIVACY_CHANGE))


def test_both_settings_are_privacy_settings() -> None:
    # search_visibility (#323) comes after them.
    # ADR 0097 retired three earlier settings, which left the tuple.
    assert PlayerPrivacy.SETTINGS[3:5] == NEW_SETTINGS
    assert PlayerPrivacy.FIELDS[3:5] == NEW_SETTINGS
    assert PlayerPrivacy.FIELDS[-1] == "name_format"


@pytest.mark.parametrize("setting", NEW_SETTINGS)
def test_the_model_default_is_private(setting: str) -> None:
    player = Player.objects.create(
        account=UserFactory.create(),
        display_name="Raw M.",
        birth_year=1990,
        birth_month=1,
        gender_division=GenderDivision.MENS,
    )

    privacy = PlayerPrivacy.objects.create(player=player)

    privacy.refresh_from_db()
    assert getattr(privacy, setting) == Visibility.PRIVATE


@pytest.mark.parametrize("setting", NEW_SETTINGS)
def test_the_database_refuses_an_unknown_level(setting: str) -> None:
    player = PlayerFactory.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        PlayerPrivacy.objects.filter(player=player).update(**{setting: "zqxj"})


def test_an_adult_starts_signed_in() -> None:
    adult = PlayerFactory.create()

    assert _levels(adult) == dict.fromkeys(NEW_SETTINGS, Visibility.SIGNED_IN)


def test_a_minor_starts_private() -> None:
    minor = PlayerFactory.create(minor=True)

    assert _levels(minor) == dict.fromkeys(NEW_SETTINGS, Visibility.PRIVATE)


def test_nothing_widens_at_18(monkeypatch: pytest.MonkeyPatch) -> None:
    _at(monkeypatch, BEFORE_18)
    player = PlayerFactory.create(birth_year=2008, birth_month=6)

    _at(monkeypatch, AT_18)
    player.refresh_from_db()

    assert _levels(player) == dict.fromkeys(NEW_SETTINGS, Visibility.PRIVATE)


def test_a_minor_may_turn_the_age_group_on() -> None:
    setting = "age_group_visibility"
    minor = PlayerFactory.create(minor=True)

    update_privacy(
        player=minor, actor=minor.account, changes={setting: Visibility.SIGNED_IN}
    )

    assert _levels(minor)[setting] == Visibility.SIGNED_IN
    [event] = _privacy_events()
    assert event.before == {setting: "private"}
    assert event.after == {setting: "signed_in"}


def test_a_minor_may_not_turn_the_gender_division_on() -> None:
    setting = "gender_division_visibility"
    minor = PlayerFactory.create(minor=True)

    with pytest.raises(ValidationError) as refused:
        update_privacy(
            player=minor,
            actor=minor.account,
            changes={setting: Visibility.SIGNED_IN},
        )

    assert refused.value.message_dict == {setting: [GENDER_DIVISION_FROM_18_MESSAGE]}
    assert _levels(minor)[setting] == Visibility.PRIVATE
    assert _privacy_events() == []


def test_an_adult_may_hide_both() -> None:
    adult = PlayerFactory.create()

    update_privacy(
        player=adult,
        actor=adult.account,
        changes=dict.fromkeys(NEW_SETTINGS, Visibility.PRIVATE),
    )

    assert _levels(adult) == dict.fromkeys(NEW_SETTINGS, Visibility.PRIVATE)
    [event] = _privacy_events()
    assert event.actor_user_id == adult.account.pk
    assert event.before == dict.fromkeys(NEW_SETTINGS, "signed_in")
    assert event.after == dict.fromkeys(NEW_SETTINGS, "private")


@pytest.mark.parametrize("setting", NEW_SETTINGS)
def test_another_account_cannot_change_either(setting: str) -> None:
    adult = PlayerFactory.create()

    with pytest.raises(PermissionError):
        update_privacy(
            player=adult,
            actor=UserFactory.create(),
            changes={setting: Visibility.PRIVATE},
        )

    assert _levels(adult)[setting] == Visibility.SIGNED_IN
    assert _privacy_events() == []


@pytest.mark.parametrize("setting", NEW_SETTINGS)
def test_an_unknown_level_is_refused(setting: str) -> None:
    adult = PlayerFactory.create()

    with pytest.raises(ValidationError) as raised:
        update_privacy(player=adult, actor=adult.account, changes={setting: "zqxj"})

    assert setting in raised.value.message_dict
    assert _levels(adult)[setting] == Visibility.SIGNED_IN
