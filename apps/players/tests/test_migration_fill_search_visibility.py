"""The data migration that starts the player search setting (issue #323).

The schema migration adds ``search_visibility`` private. The data
migration sets it to signed-in for each Player who was an adult when
created (the ``issued_at`` of the Player's issued code, at UTC-12), so
existing adults stay findable, and leaves a player who joined at 13 to 17
out of search. It also sets ``search_visibility`` and
``city_region_visibility`` private for each Player under 18 on the day it
runs (at UTC-12). Missing data fails closed. Each test runs inside the
test transaction, which rolls back, so the schema it migrates back and
forward ends at the latest migration again. Made-up data only.
"""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.players.models import Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

BEFORE = [("players", "0017_playerprivacy_search_visibility_and_more")]
AFTER = [("players", "0018_fill_search_visibility")]
SETTINGS = ("search_visibility", "city_region_visibility")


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


def _run_on(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment)


def _issued_at(player: Player, moment: datetime) -> None:
    # The ORM refuses to change an issued code, so set it in SQL.
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE public_ids_issuedcode SET issued_at = %s WHERE code = %s",
            [moment, player.public_code],
        )


def _as_added(player: Player, city: str = "signed_in") -> None:
    """Search as the schema migration adds it (private), the city as given."""
    PlayerPrivacy.objects.filter(player=player).update(
        search_visibility="private", city_region_visibility=city
    )


def _levels(player: Player) -> tuple[str, str]:
    return tuple(PlayerPrivacy.objects.values_list(*SETTINGS).get(player=player))


def test_a_player_created_as_an_adult_is_back_in_search(
    executor: MigrationExecutor,
) -> None:
    adult = PlayerFactory.create(birth_year=1980, birth_month=3)
    _as_added(adult)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(adult) == ("signed_in", "signed_in")


def test_an_adult_keeps_a_private_city(executor: MigrationExecutor) -> None:
    adult = PlayerFactory.create(birth_year=1980, birth_month=3)
    _as_added(adult, city="private")
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(adult) == ("signed_in", "private")


def test_a_current_minor_gets_both_private(executor: MigrationExecutor) -> None:
    # A minor whose city was shown (a raw write standing in for a setting
    # widened before the lock) gets it hidden.
    minor = PlayerFactory.create(minor=True)
    _as_added(minor, city="signed_in")
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(minor) == ("private", "private")


def test_a_player_created_as_a_minor_stays_out_of_search_after_18(
    executor: MigrationExecutor,
) -> None:
    # Born June 2008: 18 from 30 June 2026 at UTC-12. Created in January
    # 2026 at 17, an adult on the run date, so the city stays as it is.
    grown = PlayerFactory.create(birth_year=2008, birth_month=6)
    _issued_at(grown, datetime(2026, 1, 15, 12, tzinfo=UTC))
    _as_added(grown, city="signed_in")
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(grown) == ("private", "signed_in")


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

    assert _levels(before) == ("private", "signed_in")
    assert _levels(at) == ("signed_in", "signed_in")


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        # Born June 2009: 18 on 30 June 2027 at UTC-12, that is 12:00 UTC.
        (datetime(2027, 6, 30, 11, 59, tzinfo=UTC), ("private", "private")),
        (datetime(2027, 6, 30, 12, 0, tzinfo=UTC), ("private", "signed_in")),
    ],
)
def test_the_run_date_is_judged_at_utc_minus_12(
    executor: MigrationExecutor,
    monkeypatch: pytest.MonkeyPatch,
    moment: datetime,
    expected: tuple[str, str],
) -> None:
    turning = PlayerFactory.create(birth_year=2009, birth_month=6)
    _as_added(turning, city="signed_in")
    _migrate(executor, BEFORE)
    _run_on(monkeypatch, moment)

    _migrate(executor, AFTER)

    assert _levels(turning) == expected


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_removed_birth_year_or_month_changes_nothing(
    executor: MigrationExecutor, field: str
) -> None:
    removed = PlayerFactory.create(birth_year=1980)
    Player.objects.filter(pk=removed.pk).update(**{field: None})
    _as_added(removed, city="signed_in")
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(removed) == ("private", "signed_in")


def test_a_player_without_an_issued_code_stays_out_of_search(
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

    assert _levels(lost) == ("private", "signed_in")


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
    minor = PlayerFactory.create(minor=True)
    PlayerPrivacy.objects.filter(player=adult).update(
        stats_visibility="private", name_format="first_last_initial"
    )
    PlayerPrivacy.objects.filter(player=minor).update(stats_visibility="signed_in")
    _as_added(adult)
    _as_added(minor)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    # Only these columns: a later migration adds more (#322), and the
    # schema here stops at this migration.
    assert PlayerPrivacy.objects.values_list("stats_visibility", "name_format").get(
        player=adult
    ) == ("private", "first_last_initial")
    assert (
        PlayerPrivacy.objects.values_list("stats_visibility", flat=True).get(
            player=minor
        )
        == "signed_in"
    )
