"""The migrations that encrypt Player personal data (issue #115, ADR 0046).

Each test runs inside the test transaction, which rolls back, so the
schema it migrates back and forward ends at the latest migration again.
Postgres runs schema changes inside a transaction.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings

from apps.encryption.keys import MISSING_KEYS_MESSAGE, encrypt_text, is_token
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAIN = [("players", "0003_playerprivacy_rating_visibility_and_more")]
ENCRYPTED = [("players", "0005_encrypt_personal_data")]
# The last migration with the legal name column, dropped after it (ADR 0070).
WITH_LEGAL_NAME = [("players", "0013_player_home_club")]
LEGAL_NAME = "Qorvath Made-up Legal"
# The columns these migrations encrypt. Later migrations add others
# (ADR 0062), which do not exist at these migrations, so reads load these
# only.
COLUMNS = ("legal_name", "birth_year", "birth_month", "gender_division")
RESTORED_CHECKS = {
    "players_player_birth_month_range",
    "players_player_birth_year_min",
    "players_player_gender_division_valid",
}


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def _raw() -> list[tuple[object, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT legal_name, birth_year, birth_month, gender_division "
            "FROM players_player ORDER BY id"
        )
        return [tuple(row) for row in cursor.fetchall()]


def _checks() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = 'players_player'::regclass AND contype = 'c'"
        )
        return {row[0] for row in cursor.fetchall()}


def _immediate() -> None:
    # Deferred foreign key checks would block the schema changes below.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def _migrate(executor: MigrationExecutor, target: list[tuple[str, str]]) -> None:
    executor.loader.build_graph()
    executor.migrate(target)


def _old_model(executor: MigrationExecutor, target: list[tuple[str, str]]) -> Any:
    """The Player model as it was at ``target``.

    Typed loosely: it still has ``legal_name``, which the current model
    has neither as a column (ADR 0070) nor as a property (ADR 0119).
    """
    return executor.loader.project_state(target).apps.get_model("players", "Player")


def _set_legal_names(
    executor: MigrationExecutor, legal_names: dict[Player, str]
) -> None:
    """Migrate back to the legal name column and store each Player's.

    The column is gone now (ADR 0070), so it is set through the model as it
    was then, which encrypts it as the column did.
    """
    _immediate()
    _migrate(executor, WITH_LEGAL_NAME)
    old = executor.loader.project_state(WITH_LEGAL_NAME).apps.get_model(
        "players", "Player"
    )
    for player, legal_name in legal_names.items():
        old.objects.filter(pk=player.pk).update(legal_name=legal_name)


def test_back_restores_plain_columns_and_forward_encrypts_again(
    executor: MigrationExecutor,
) -> None:
    first = PlayerFactory.create(birth_year=1979, birth_month=3, gender_division="mens")
    second = PlayerFactory.create(
        birth_year=1991, birth_month=12, gender_division="womens"
    )
    _set_legal_names(executor, {first: LEGAL_NAME, second: ""})

    _migrate(executor, PLAIN)

    assert _raw() == [(LEGAL_NAME, 1979, 3, "mens"), ("", 1991, 12, "womens")]
    assert _checks() >= RESTORED_CHECKS

    _migrate(executor, ENCRYPTED)

    for row in _raw():
        assert all(isinstance(value, str) and is_token(value) for value in row)
    assert not RESTORED_CHECKS & _checks()
    stored = {
        player.pk: (
            player.legal_name,
            player.birth_year,
            player.birth_month,
            player.gender_division,
        )
        for player in _old_model(executor, ENCRYPTED).objects.only(*COLUMNS)
    }
    assert stored == {
        first.pk: (LEGAL_NAME, 1979, 3, "mens"),
        second.pk: ("", 1991, 12, "womens"),
    }


def test_forward_leaves_a_value_already_encrypted(
    executor: MigrationExecutor,
) -> None:
    player = PlayerFactory.create(gender_division="mens")
    _set_legal_names(executor, {player: LEGAL_NAME})
    # Text columns, values decrypted by the data migration's reverse.
    _migrate(executor, [("players", "0004_alter_player_options_and_more")])
    token = encrypt_text(LEGAL_NAME)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE players_player SET legal_name = %s WHERE id = %s",
            [token, player.pk],
        )

    _migrate(executor, ENCRYPTED)

    [(legal_name, *others)] = _raw()
    assert legal_name == token
    assert all(isinstance(value, str) and is_token(value) for value in others)
    stored = _old_model(executor, ENCRYPTED).objects.only(*COLUMNS).get(pk=player.pk)
    assert (stored.legal_name, stored.gender_division) == (LEGAL_NAME, "mens")


def test_no_key_is_needed_when_there_are_no_players(
    executor: MigrationExecutor,
) -> None:
    _migrate(executor, PLAIN)

    with override_settings(FIELD_ENCRYPTION_KEYS=[]):
        _migrate(executor, ENCRYPTED)
        _migrate(executor, PLAIN)


def test_players_without_a_key_stop_the_migration_with_fixed_text(
    executor: MigrationExecutor,
) -> None:
    player = PlayerFactory.create()
    _set_legal_names(executor, {player: LEGAL_NAME})
    _migrate(executor, PLAIN)

    with (
        override_settings(FIELD_ENCRYPTION_KEYS=[]),
        pytest.raises(ImproperlyConfigured) as caught,
    ):
        _migrate(executor, ENCRYPTED)

    assert str(caught.value) == MISSING_KEYS_MESSAGE
