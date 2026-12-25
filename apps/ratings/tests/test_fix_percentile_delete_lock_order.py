"""Percentile row deletes lock their rows in row id order (#57, ADR 0109).

Account deletion (``delete_percentiles_for_player``) and the refresh both
delete a player's rows. A plain ``DELETE`` locks rows in whatever order
its scan visits them: by the (player, format) index for one, by row id
or heap order for the other. When a player's singles row has the lower
id, the two can each lock one row and wait on the other. So each path
first locks every row it deletes in one ``SELECT ... ORDER BY id FOR
UPDATE``, and the refresh takes all of its deleted rows in one such
statement, never split across two.

A reproducing test on two connections is not practical: each side's
rows go in one statement, and Postgres queues row lock waiters in
arrival order, so any gate a third connection holds serializes the two
statements instead of interleaving them. These tests pin the order.
Made-up data only.
"""

from datetime import date
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingPercentile
from apps.ratings.percentiles import delete_percentiles_for_player, refresh_percentiles
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

TABLE = RatingPercentile._meta.db_table


def _rated(value: float) -> Player:
    player: Player = PlayerFactory.create()
    for rating_format in (RatingFormat.SINGLES, RatingFormat.DOUBLES):
        make_state(
            player,
            rating_format=rating_format,
            rating=value,
            established=True,
            calculated_as_of=date(2026, 3, 31),
        )
    return player


def _on_table(queries: list[dict[str, Any]]) -> list[str]:
    return [q["sql"] for q in queries if f'"{TABLE}"' in q["sql"]]


def _is_row_lock(sql: str) -> bool:
    return (
        sql.lstrip().startswith("SELECT")
        and f'ORDER BY "{TABLE}"."id" ASC' in sql
        and sql.rstrip().endswith("FOR UPDATE")
    )


def test_account_deletions_rows_are_locked_by_id_before_the_delete() -> None:
    players = [_rated(float(value)) for value in range(21)]
    refresh_percentiles()
    target = players[2]

    with CaptureQueriesContext(connection) as captured:
        delete_percentiles_for_player(target.pk)

    sql = _on_table(captured.captured_queries)
    deletes = [i for i, text in enumerate(sql) if text.lstrip().startswith("DELETE")]
    locks = [i for i, text in enumerate(sql) if _is_row_lock(text)]
    assert deletes, "nothing deleted"
    assert len(locks) == 1
    assert locks[0] < deletes[0]
    assert not RatingPercentile.objects.filter(player=target).exists()


def test_the_refresh_locks_every_row_it_deletes_by_id_in_one_statement() -> None:
    players = [_rated(float(value)) for value in range(22)]
    refresh_percentiles()
    # One player leaves rankings, so both of their rows are removed.
    update_privacy(
        player=players[1],
        actor=players[1].account,
        changes={"ranking_visibility": "private"},
    )

    with CaptureQueriesContext(connection) as captured:
        refresh_percentiles()

    sql = _on_table(captured.captured_queries)
    deletes = [i for i, text in enumerate(sql) if text.lstrip().startswith("DELETE")]
    locks = [i for i, text in enumerate(sql) if _is_row_lock(text)]
    assert deletes, "nothing deleted"
    assert len(locks) == 1
    assert all(locks[0] < index for index in deletes)
    assert not RatingPercentile.objects.filter(player=players[1]).exists()
