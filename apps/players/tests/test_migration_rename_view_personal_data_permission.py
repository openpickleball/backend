"""The data migration renames the stored ``view_personal_data`` permission.

``AlterModelOptions`` (0026) changes only the model state, and Django never
renames a stored permission, so migration 0027 renames the row (#507, ADR
0119). The test runs inside the test transaction, which rolls back, and
leaves the schema at the latest migration again.
"""

from collections.abc import Iterator

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.players.models import Player

pytestmark = pytest.mark.django_db

BEFORE_RENAME = [("players", "0026_view_personal_data_names")]
AFTER_RENAME = [("players", "0027_rename_view_personal_data_permission")]
OLD_NAME = "Can view a player's legal name, birth year and month, and gender division"


def _new_name() -> str:
    name: str = dict(Player._meta.permissions)["view_personal_data"]
    return name


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def _permission() -> Permission:
    return Permission.objects.get(
        content_type__app_label="players", codename="view_personal_data"
    )


def test_the_new_name_names_the_first_and_last_name() -> None:
    assert "first and last name" in _new_name()
    assert "legal name" not in _new_name()


def test_the_migrated_test_database_has_the_new_name() -> None:
    assert _permission().name == _new_name()


def test_the_migration_renames_an_old_row_and_reverses(
    executor: MigrationExecutor,
) -> None:
    executor.migrate(BEFORE_RENAME)
    Permission.objects.filter(pk=_permission().pk).update(name=OLD_NAME)

    executor.loader.build_graph()
    executor.migrate(AFTER_RENAME)
    assert _permission().name == _new_name()

    executor.loader.build_graph()
    executor.migrate(BEFORE_RENAME)
    assert _permission().name == OLD_NAME


def test_the_migration_does_nothing_without_the_row(
    executor: MigrationExecutor,
) -> None:
    """A row deleted by hand stays missing: the rename creates nothing."""
    executor.migrate(BEFORE_RENAME)
    Permission.objects.filter(pk=_permission().pk).delete()

    executor.loader.build_graph()
    executor.migrate(AFTER_RENAME)

    assert not Permission.objects.filter(
        content_type__app_label="players", codename="view_personal_data"
    ).exists()
