"""Autovacuum and JIT stay out of the tests' way (issue #780)."""

import pytest
from django.db import connection

from config.tests.planner_statistics import turn_off_autovacuum


def _options(table: str) -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT coalesce(reloptions, '{}') FROM pg_class"
            " WHERE relname = %s AND relnamespace = current_schema()::regnamespace",
            [table],
        )
        (options,) = cursor.fetchone()
    found: list[str] = options
    return found


@pytest.mark.django_db
def test_turn_off_autovacuum_covers_a_table_whose_name_needs_quotes() -> None:
    with connection.cursor() as cursor:
        cursor.execute('CREATE TABLE "Made up" (number integer)')
        assert _options("Made up") == []
        turn_off_autovacuum(cursor)
    assert _options("Made up") == ["autovacuum_enabled=false"]


@pytest.mark.django_db
def test_the_test_database_has_autovacuum_off() -> None:
    assert _options("accounts_user") == ["autovacuum_enabled=false"]


@pytest.mark.django_db
def test_the_open_connection_has_jit_off() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SHOW jit")
        assert cursor.fetchone() == ("off",)


@pytest.mark.django_db
def test_a_new_connection_to_the_test_database_has_jit_off() -> None:
    fresh = connection.copy()
    try:
        with fresh.cursor() as cursor:
            cursor.execute("SELECT current_database(), current_setting('jit')")
            assert cursor.fetchone() == (connection.settings_dict["NAME"], "off")
    finally:
        fresh.close()
