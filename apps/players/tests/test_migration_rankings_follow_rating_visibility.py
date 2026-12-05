"""The data migration that keeps rankings as they were (issue #459, ADR 0097).

Rankings no longer read ``rating_visibility``. So no player appears in a
ranking they are not in today, the migration sets ``ranking_visibility``
private on every row whose ``rating_visibility`` is private, and changes
nothing else. Each test runs inside the test transaction, which rolls
back, so the schema it migrates back and forward ends at the latest
migration again. Made-up data only.
"""

from collections.abc import Iterator

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.players.models import Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

BEFORE = [("players", "0020_signuphold")]
AFTER = [("players", "0021_rankings_follow_rating_visibility")]
COLUMNS = (
    "rating_visibility",
    "ranking_visibility",
    "area_ranking_visibility",
    "division_ranking_visibility",
    "search_visibility",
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


def _levels(player: Player) -> tuple[str, ...]:
    return tuple(PlayerPrivacy.objects.values_list(*COLUMNS).get(player=player))


def test_a_private_rating_visibility_leaves_every_ranking(
    executor: MigrationExecutor,
) -> None:
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).update(rating_visibility="private")
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(player) == (
        "private",
        "private",
        "signed_in",
        "signed_in",
        "signed_in",
    )


def test_a_signed_in_rating_visibility_changes_nothing(
    executor: MigrationExecutor,
) -> None:
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).update(
        area_ranking_visibility="private"
    )
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(player) == (
        "signed_in",
        "signed_in",
        "private",
        "signed_in",
        "signed_in",
    )


def test_a_minor_who_widened_rankings_leaves_them(
    executor: MigrationExecutor,
) -> None:
    # Before ADR 0097 a minor could widen the ranking settings.
    minor = PlayerFactory.create(minor=True)
    PlayerPrivacy.objects.filter(player=minor).update(ranking_visibility="signed_in")
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert _levels(minor) == ("private",) * 5


def test_a_player_without_a_privacy_row_gets_none(
    executor: MigrationExecutor,
) -> None:
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).delete()
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert not PlayerPrivacy.objects.filter(player=player).exists()


def test_the_reverse_changes_nothing(executor: MigrationExecutor) -> None:
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).update(rating_visibility="private")
    _migrate(executor, BEFORE)
    _migrate(executor, AFTER)

    _migrate(executor, BEFORE)

    assert _levels(player)[:2] == ("private", "private")
