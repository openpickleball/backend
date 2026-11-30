"""The data migration that starts the age group and gender division
settings (issue #404).

The schema migration adds both settings private. The data migration sets
both to signed-in for each Player who was an adult when created (the
``issued_at`` of the Player's issued code, at UTC-12), and leaves everyone
else private: a player who joined at 13 to 17 stays private at 18, as
``create_player()`` would have started them. Missing data fails closed.
Each test runs inside the test transaction, which rolls back, so the
schema it migrates back and forward ends at the latest migration again.
Made-up data only.
"""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.players.models import Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

BEFORE = [("players", "0015_playerprivacy_age_group_visibility_and_more")]
AFTER = [("players", "0016_fill_age_group_gender_visibility")]
NEW_SETTINGS = ("gender_division_visibility", "age_group_visibility")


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
    # The ORM refuses to change an issued code, so set it in SQL.
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE public_ids_issuedcode SET issued_at = %s WHERE code = %s",
            [moment, player.public_code],
        )


def _as_added(player: Player) -> None:
    """Both settings as the schema migration adds them: private."""
    PlayerPrivacy.objects.filter(player=player).update(
        **dict.fromkeys(NEW_SETTINGS, "private")
    )


def _levels(player: Player) -> tuple[str, str]:
    return tuple(PlayerPrivacy.objects.values_list(*NEW_SETTINGS).get(player=player))


SHOWN = ("signed_in", "signed_in")
HIDDEN = ("private", "private")


def test_a_player_created_as_an_adult_starts_signed_in(
    executor: MigrationExecutor,
) -> None:
    adult = PlayerFactory.create(birth_year=1980, birth_month=3)
    _as_added(adult)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(adult) == SHOWN


def test_a_player_created_as_a_minor_stays_private_after_18(
    executor: MigrationExecutor,
) -> None:
    # Born June 2008: 18 from 30 June 2026 at UTC-12. Created in January
    # 2026 at 17, an adult today.
    grown = PlayerFactory.create(birth_year=2008, birth_month=6)
    _issued_at(grown, datetime(2026, 1, 15, 12, tzinfo=UTC))
    _as_added(grown)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(grown) == HIDDEN


def test_creation_is_judged_at_utc_minus_12(executor: MigrationExecutor) -> None:
    # Born June 2008: 18 on 30 June 2026. At 11:59 UTC it is still 29 June
    # at UTC-12; at 12:00 UTC it is 30 June.
    before = PlayerFactory.create(birth_year=2008, birth_month=6)
    at = PlayerFactory.create(birth_year=2008, birth_month=6)
    _issued_at(before, datetime(2026, 6, 30, 11, 59, tzinfo=UTC))
    _issued_at(at, datetime(2026, 6, 30, 12, 0, tzinfo=UTC))
    _as_added(before)
    _as_added(at)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(before) == HIDDEN
    assert _levels(at) == SHOWN


def test_a_minor_stays_private(executor: MigrationExecutor) -> None:
    minor = PlayerFactory.create(minor=True)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(minor) == HIDDEN


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_removed_birth_year_or_month_stays_private(
    executor: MigrationExecutor, field: str
) -> None:
    removed = PlayerFactory.create(birth_year=1980)
    Player.objects.filter(pk=removed.pk).update(**{field: None})
    _as_added(removed)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(removed) == HIDDEN


def test_a_player_without_an_issued_code_stays_private(
    executor: MigrationExecutor,
) -> None:
    lost = PlayerFactory.create(birth_year=1980)
    with connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM public_ids_issuedcode WHERE code = %s", [lost.public_code]
        )
    _as_added(lost)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(lost) == HIDDEN


def test_a_player_without_a_privacy_row_gets_none(
    executor: MigrationExecutor,
) -> None:
    adult = PlayerFactory.create(birth_year=1980)
    PlayerPrivacy.objects.filter(player=adult).delete()
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert not PlayerPrivacy.objects.filter(player=adult).exists()


def test_no_other_setting_changes(executor: MigrationExecutor) -> None:
    adult = PlayerFactory.create(birth_year=1980)
    PlayerPrivacy.objects.filter(player=adult).update(
        stats_visibility="private", name_format="first_last_initial"
    )
    _as_added(adult)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    # Only these columns: a later migration adds more (#323), and the
    # schema here stops at this migration.
    assert PlayerPrivacy.objects.values_list(
        "stats_visibility", "name_format", "city_region_visibility"
    ).get(player=adult) == ("private", "first_last_initial", "signed_in")
