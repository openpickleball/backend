"""The data migration that starts ``picture_visibility`` (#169, ADR 0107).

The schema migration adds the setting private. The data migration sets it
to signed-in for each Player who was an adult when created (the rule of
``players.0016``), only where the row is still private and no
``privacy.change`` event names the setting, so it never undoes a choice
the player made and is safe to run again. Made-up data only.
"""

import importlib
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.apps import apps as live_apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.players.models import Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

BEFORE = [("players", "0023_profile_pictures")]
AFTER = [("players", "0024_fill_picture_visibility")]
fill = importlib.import_module("apps.players.migrations.0024_fill_picture_visibility")


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def _migrate(executor: MigrationExecutor, target: list[tuple[str, str]]) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor.loader.build_graph()
    executor.migrate(target)


def _issued_at(player: Player, moment: datetime) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE public_ids_issuedcode SET issued_at = %s WHERE code = %s",
            [moment, player.public_code],
        )


def _as_added(player: Player) -> None:
    PlayerPrivacy.objects.filter(player=player).update(picture_visibility="private")


def _level(player: Player) -> str:
    return str(
        PlayerPrivacy.objects.values_list("picture_visibility", flat=True).get(
            player=player
        )
    )


def test_a_player_created_as_an_adult_starts_signed_in(
    executor: MigrationExecutor,
) -> None:
    adult = PlayerFactory.create(birth_year=1980, birth_month=3)
    _as_added(adult)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _level(adult) == "signed_in"


def test_a_player_created_as_a_minor_stays_private_after_18(
    executor: MigrationExecutor,
) -> None:
    grown = PlayerFactory.create(birth_year=2008, birth_month=6)
    _issued_at(grown, datetime(2026, 1, 15, 12, tzinfo=UTC))
    _as_added(grown)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _level(grown) == "private"


def test_a_minor_stays_private(executor: MigrationExecutor) -> None:
    minor = PlayerFactory.create(minor=True)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _level(minor) == "private"


def test_a_player_with_removed_birth_data_stays_private(
    executor: MigrationExecutor,
) -> None:
    removed = PlayerFactory.create(birth_year=1980, birth_month=3)
    Player.objects.filter(pk=removed.pk).update(birth_year=None, birth_month=None)
    _as_added(removed)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _level(removed) == "private"


def test_a_player_who_chose_private_is_skipped() -> None:
    # The migration ran once already; the player then chose private.
    adult = PlayerFactory.create(birth_year=1980, birth_month=3)
    _as_added(adult)
    record_event(
        action=AuditAction.PRIVACY_CHANGE,
        target=adult,
        actor=adult.account,
        before={"picture_visibility": "signed_in"},
        after={"picture_visibility": "private"},
    )

    fill.fill_picture_visibility(live_apps, connection.schema_editor())

    assert _level(adult) == "private"


def test_another_settings_change_does_not_skip_the_player() -> None:
    adult = PlayerFactory.create(birth_year=1980, birth_month=3)
    _as_added(adult)
    record_event(
        action=AuditAction.PRIVACY_CHANGE,
        target=adult,
        actor=adult.account,
        before={"stats_visibility": "signed_in"},
        after={"stats_visibility": "private"},
    )

    fill.fill_picture_visibility(live_apps, connection.schema_editor())

    assert _level(adult) == "signed_in"


def test_running_twice_changes_nothing_more() -> None:
    adult = PlayerFactory.create(birth_year=1980, birth_month=3)
    minor = PlayerFactory.create(minor=True)
    _as_added(adult)

    fill.fill_picture_visibility(live_apps, connection.schema_editor())
    fill.fill_picture_visibility(live_apps, connection.schema_editor())

    assert _level(adult) == "signed_in"
    assert _level(minor) == "private"
