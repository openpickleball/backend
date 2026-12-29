"""The migrations that add Club memberships and rename the home club
setting (#884, ADR 0173).

``0034`` renames ``home_club_visibility`` to ``club_visibility`` in Django's
state only: the column keeps its name, so the release before it works on the
same stored value. ``0035`` makes each player with a home club a member of
it, and hides the Clubs of players aged 13 to 17, judged as in ``0022``.
Each test runs inside the test transaction, as in
``test_migration_hide_gender_division_before_18``. Made-up data only.
"""

import io
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, taken_down_club
from apps.players.models import ClubMembership, Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

BEFORE = [("players", "0033_estimated_rating")]
RENAMED = [("players", "0034_club_memberships")]
AFTER = [("players", "0035_fill_club_memberships")]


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


def _set_column(player: Player, value: str) -> None:
    """What the release before the rename writes: raw SQL on its column."""
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE players_playerprivacy SET home_club_visibility = %s "
            "WHERE player_id = %s",
            [value, player.pk],
        )


def _member_codes(player: Player) -> set[str]:
    return set(
        ClubMembership.objects.filter(player=player).values_list(
            "club__public_code", flat=True
        )
    )


def _shown(player: Player) -> str:
    return PlayerPrivacy.objects.get(player=player).club_visibility


def _player(club: Club | None = None, **kwargs: Any) -> Player:
    """A Player whose home club was stored before memberships existed."""
    player: Player = PlayerFactory.create(**kwargs)
    Player.objects.filter(pk=player.pk).update(home_club=club)
    return player


# The rename


@pytest.mark.parametrize("value", ["signed_in", "private"])
def test_the_new_name_reads_the_old_column(value: str) -> None:
    player = PlayerFactory.create()

    _set_column(player, value)

    assert _shown(player) == value


def test_the_new_name_writes_the_old_column() -> None:
    player = PlayerFactory.create()

    PlayerPrivacy.objects.filter(player=player).update(club_visibility="private")

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT home_club_visibility FROM players_playerprivacy "
            "WHERE player_id = %s",
            [player.pk],
        )
        assert cursor.fetchone() == ("private",)


def test_the_rename_alters_no_column() -> None:
    out = io.StringIO()

    call_command("sqlmigrate", "players", "0034", stdout=out)

    sql = out.getvalue()
    statements = [
        line
        for line in sql.splitlines()
        if line.startswith('ALTER TABLE "players_playerprivacy"')
    ]
    assert "RENAME" not in sql
    assert "ALTER COLUMN" not in sql
    assert all(
        "DROP CONSTRAINT" in line or "ADD CONSTRAINT" in line for line in statements
    ), statements
    assert len(statements) == 2


@pytest.mark.parametrize("value", ["signed_in", "private"])
def test_an_adults_value_survives_both_ways(
    executor: MigrationExecutor, value: str
) -> None:
    adult = PlayerFactory.create()
    _set_column(adult, value)

    _migrate(executor, BEFORE)
    _migrate(executor, AFTER)

    assert _shown(adult) == value


# The memberships


def test_a_home_club_becomes_a_membership(executor: MigrationExecutor) -> None:
    club = ClubFactory.create()
    shown = _player(club)
    private = _player(club)
    inactive = _player(club)
    type(inactive.account).objects.filter(pk=inactive.account_id).update(
        is_active=False
    )
    down = taken_down_club()
    at_a_taken_down_club = _player(down)
    without = _player()
    _migrate(executor, BEFORE)
    _set_column(private, "private")

    _migrate(executor, AFTER)

    assert [_member_codes(player) for player in (shown, private, inactive)] == [
        {club.public_code}
    ] * 3
    assert _member_codes(at_a_taken_down_club) == {down.public_code}
    assert _member_codes(without) == set()
    assert [_shown(player) for player in (shown, private)] == ["signed_in", "private"]
    # Nobody's home club moved.
    assert Player.objects.get(pk=shown.pk).home_club_id == club.pk


def test_the_time_joined_is_the_migrations(
    executor: MigrationExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = _player(ClubFactory.create())
    _migrate(executor, BEFORE)
    moment = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: moment)

    _migrate(executor, AFTER)

    assert ClubMembership.objects.get(player=player).joined_at == moment


def test_a_membership_that_exists_is_kept(executor: MigrationExecutor) -> None:
    club = ClubFactory.create()
    player = _player(club)
    _migrate(executor, RENAMED)
    kept = ClubMembership.objects.create(player=player, club=club)

    _migrate(executor, AFTER)

    assert ClubMembership.objects.get(player=player).pk == kept.pk


# Players aged 13 to 17


def test_a_shown_minor_becomes_private(executor: MigrationExecutor) -> None:
    club = ClubFactory.create()
    minor = _player(club, minor=True)
    _migrate(executor, BEFORE)
    _set_column(minor, "signed_in")

    _migrate(executor, AFTER)

    assert _shown(minor) == "private"
    assert _member_codes(minor) == {club.public_code}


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
    _migrate(executor, BEFORE)
    _set_column(turning, "signed_in")
    monkeypatch.setattr(timezone, "now", lambda: moment)

    _migrate(executor, AFTER)

    assert _shown(turning) == expected


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_removed_birth_year_or_month_changes_nothing(
    executor: MigrationExecutor, field: str
) -> None:
    removed = PlayerFactory.create(minor=True)
    Player.objects.filter(pk=removed.pk).update(**{field: None})
    _migrate(executor, BEFORE)
    _set_column(removed, "signed_in")

    _migrate(executor, AFTER)

    assert _shown(removed) == "signed_in"


def test_a_player_without_a_privacy_row_gets_none(
    executor: MigrationExecutor,
) -> None:
    club = ClubFactory.create()
    minor = _player(club, minor=True)
    PlayerPrivacy.objects.filter(player=minor).delete()
    _migrate(executor, BEFORE)

    _migrate(executor, AFTER)

    assert not PlayerPrivacy.objects.filter(player=minor).exists()
    assert _member_codes(minor) == {club.public_code}
