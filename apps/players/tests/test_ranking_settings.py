"""The ranking privacy settings (issue #322, ADR 0077).

``ranking_visibility`` and ``area_ranking_visibility`` are ordinary
visibility settings: an
adult starts signed-in, a player created at 13 to 17 starts private,
nothing widens at 18, and the player may change any of them at any age,
except that ``ranking_visibility``, the main switch, cannot be widened
before 18 (ADR 0097, tested with the other locked settings in
``test_search_visibility``), with the usual ``privacy.change`` Audit
Event that records the old and new levels. Their model default is private, so a row
made outside ``create_player()`` fails closed, and the migration that
adds them leaves every existing row private: every existing player starts
out of every ranking. ``division_ranking_visibility`` was added with
them; since ADR 0103 it is deprecated (no men's or women's doubles ranking
is left), so the player can no longer change it, but its column, default,
and starting levels stay until a later release drops it. Made-up data
only.
"""

import importlib
from datetime import UTC, datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.players.models import GenderDivision, Player, PlayerPrivacy, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

NEW_SETTINGS = (
    "ranking_visibility",
    "area_ranking_visibility",
    "division_ranking_visibility",
)
# The ranking settings the player can still change (ADR 0103).
OFFERED = ("ranking_visibility", "area_ranking_visibility")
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


def test_the_settings_are_privacy_settings_after_search() -> None:
    # picture_visibility (#169) came after them.
    after_search = PlayerPrivacy.SETTINGS.index("search_visibility") + 1
    assert PlayerPrivacy.SETTINGS[after_search : after_search + 2] == OFFERED
    assert PlayerPrivacy.FIELDS[-1] == "name_format"


def test_the_migration_leaves_every_existing_row_out() -> None:
    migration = importlib.import_module(
        "apps.players.migrations.0019_playerprivacy_ranking_visibility"
    ).Migration
    added = {
        operation.name: operation.field.default
        for operation in migration.operations
        if getattr(operation, "name", None) in NEW_SETTINGS
    }

    # A plain column default and no data migration: every existing row,
    # adults included, starts out of every ranking (ADR 0077 decision 3).
    assert added == dict.fromkeys(NEW_SETTINGS, "private")
    assert all(
        type(operation).__name__ in {"AddField", "AddConstraint"}
        for operation in migration.operations
    )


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


# The one that has no effect while ranking_visibility is private.
UNLOCKED = ("area_ranking_visibility",)


@pytest.mark.parametrize("setting", UNLOCKED)
def test_a_minor_may_turn_the_unlocked_ones_on(setting: str) -> None:
    minor = PlayerFactory.create(minor=True)

    update_privacy(
        player=minor, actor=minor.account, changes={setting: Visibility.SIGNED_IN}
    )

    assert _levels(minor)[setting] == Visibility.SIGNED_IN
    [event] = _privacy_events()
    assert event.before == {setting: "private"}
    assert event.after == {setting: "signed_in"}


def test_an_adult_may_leave_both() -> None:
    adult = PlayerFactory.create()

    update_privacy(
        player=adult,
        actor=adult.account,
        changes=dict.fromkeys(OFFERED, Visibility.PRIVATE),
    )

    assert _levels(adult) == {
        **dict.fromkeys(OFFERED, Visibility.PRIVATE),
        "division_ranking_visibility": Visibility.SIGNED_IN,
    }
    [event] = _privacy_events()
    assert event.actor_user_id == adult.account.pk
    assert event.before == dict.fromkeys(OFFERED, "signed_in")
    assert event.after == dict.fromkeys(OFFERED, "private")


@pytest.mark.parametrize("setting", NEW_SETTINGS)
def test_another_account_cannot_change_any(setting: str) -> None:
    adult = PlayerFactory.create()

    with pytest.raises(PermissionError):
        update_privacy(
            player=adult,
            actor=UserFactory.create(),
            changes={setting: Visibility.PRIVATE},
        )

    assert _levels(adult)[setting] == Visibility.SIGNED_IN
    assert _privacy_events() == []


@pytest.mark.parametrize("setting", OFFERED)
def test_an_unknown_level_is_refused(setting: str) -> None:
    adult = PlayerFactory.create()

    with pytest.raises(ValidationError) as raised:
        update_privacy(player=adult, actor=adult.account, changes={setting: "zqxj"})

    assert setting in raised.value.message_dict
    assert _levels(adult)[setting] == Visibility.SIGNED_IN


def test_the_api_reads_and_changes_them() -> None:
    adult = PlayerFactory.create()
    client = Client()
    client.force_login(adult.account)

    response = client.patch(
        "/api/v1/me/player",
        {"privacy": dict.fromkeys(OFFERED, "private")},
        content_type="application/json",
    )

    assert response.status_code == 200
    privacy = response.json()["privacy"]
    assert {name: privacy[name] for name in OFFERED} == dict.fromkeys(
        OFFERED, "private"
    )
    assert "division_ranking_visibility" not in privacy
    assert _levels(adult)["area_ranking_visibility"] == Visibility.PRIVATE
