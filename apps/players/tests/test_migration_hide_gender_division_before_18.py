"""The data migration that hides a minor's gender division (PR #487).

A player aged 13 to 17 can no longer widen ``gender_division_visibility``.
So no current minor keeps a division they could not set now, the
migration sets it private for each Player under 18 on the day it runs (at
UTC-12, the age limit date's rule), as migration 0018 judged age. It only
narrows, so running it again changes nothing more. A Player with no birth
year or month, or no privacy row, stays as it is, as in 0018. Each test
runs inside the test transaction, which rolls back, so the schema it
migrates back and forward ends at the latest migration again. Made-up data
only.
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

BEFORE = [("players", "0021_rankings_follow_rating_visibility")]
AFTER = [("players", "0022_hide_gender_division_before_18")]
COLUMNS = (
    "gender_division_visibility",
    "age_group_visibility",
    "search_visibility",
    "stats_visibility",
)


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


def _shown(player: Player) -> None:
    """A raw write standing in for a division the player showed before."""
    PlayerPrivacy.objects.filter(player=player).update(
        gender_division_visibility="signed_in",
        age_group_visibility="signed_in",
        stats_visibility="signed_in",
    )


def _levels(player: Player) -> tuple[str, ...]:
    return tuple(PlayerPrivacy.objects.values_list(*COLUMNS).get(player=player))


def test_a_minor_who_showed_the_division_ends_private(
    executor: MigrationExecutor,
) -> None:
    minor = PlayerFactory.create(minor=True)
    _shown(minor)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(minor) == ("private", "signed_in", "private", "signed_in")


def test_an_adult_is_untouched(executor: MigrationExecutor) -> None:
    adult = PlayerFactory.create()
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(adult) == ("signed_in",) * 4


def test_a_minor_already_private_is_untouched(executor: MigrationExecutor) -> None:
    minor = PlayerFactory.create(minor=True)
    before = _levels(minor)
    assert before[0] == "private"
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(minor) == before


def test_running_it_twice_changes_nothing_more(executor: MigrationExecutor) -> None:
    minor = PlayerFactory.create(minor=True)
    adult = PlayerFactory.create()
    _shown(minor)
    _migrate(executor, BEFORE)
    _migrate(executor, AFTER)
    once = (_levels(minor), _levels(adult))

    _migrate(executor, BEFORE)
    _migrate(executor, AFTER)

    assert (_levels(minor), _levels(adult)) == once


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        # Born June 2009: 18 on 30 June 2027 at UTC-12, that is 12:00 UTC.
        (datetime(2027, 6, 30, 11, 59, tzinfo=UTC), "private"),
        (datetime(2027, 6, 30, 12, 0, tzinfo=UTC), "signed_in"),
    ],
)
def test_the_run_date_is_judged_at_utc_minus_12(
    executor: MigrationExecutor,
    monkeypatch: pytest.MonkeyPatch,
    moment: datetime,
    expected: str,
) -> None:
    turning = PlayerFactory.create(birth_year=2009, birth_month=6)
    _shown(turning)
    _migrate(executor, BEFORE)
    monkeypatch.setattr(timezone, "now", lambda: moment)

    _migrate(executor, AFTER)

    assert _levels(turning)[0] == expected


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_removed_birth_year_or_month_changes_nothing(
    executor: MigrationExecutor, field: str
) -> None:
    removed = PlayerFactory.create(minor=True)
    Player.objects.filter(pk=removed.pk).update(**{field: None})
    _shown(removed)
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(removed)[0] == "signed_in"


def test_a_player_without_a_privacy_row_gets_none(
    executor: MigrationExecutor,
) -> None:
    minor = PlayerFactory.create(minor=True)
    PlayerPrivacy.objects.filter(player=minor).delete()
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert not PlayerPrivacy.objects.filter(player=minor).exists()
