"""A percentile refresh and Account deletion never deadlock (#57, ADR 0109).

Account deletion locks the Player ``FOR UPDATE`` and then deletes the
Player's ``RatingPercentile`` rows. A refresh must never hold one of
those rows locked while it waits for the Player lock, or the two wait on
each other and Postgres aborts one, usually the deletion. The case: the
refresh updates the Player's doubles row (a value that changed) and
inserts a new singles row, whose foreign key check waits for the Player.

Runs in real transactions on two connections. The deletion step stands
in for ``delete_account``'s own (Player lock, then the row delete), which
records Audit Events a transactional test cannot flush. Made-up data only.
"""

import threading
import time
from collections.abc import Callable
from datetime import date

import pytest
from django.db import connection, transaction

from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingPercentile
from apps.ratings.percentiles import delete_percentiles_for_player, refresh_percentiles
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db(transaction=True)

WAIT_SECONDS = 20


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


def _lock_waiters(own_pids: set[int]) -> int:
    """How many other backends wait on a heavyweight lock now."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pid FROM pg_stat_activity "
            "WHERE wait_event_type = 'Lock' AND datname = current_database()"
        )
        return len({row[0] for row in cursor.fetchall()} - own_pids)


def test_a_refresh_racing_account_deletion_does_not_deadlock() -> None:
    players = [_rated(float(value)) for value in range(21)]
    target = players[3]
    refresh_percentiles()
    # The next refresh changes the target's doubles value and inserts its
    # singles row again: doubles sorts before singles.
    RatingPercentile.objects.filter(
        player=target, rating_format=RatingFormat.DOUBLES
    ).update(percentile=99)
    RatingPercentile.objects.filter(
        player=target, rating_format=RatingFormat.SINGLES
    ).delete()

    locked, go = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    pids: set[int] = set()

    def run(work: Callable[[], None]) -> None:
        try:
            work()
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    def deletion() -> None:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pids.add(cursor.fetchone()[0])
            Player.objects.select_for_update().get(pk=target.pk)
            locked.set()
            assert go.wait(timeout=WAIT_SECONDS)
            delete_percentiles_for_player(target.pk)

    deleting = threading.Thread(target=run, args=(deletion,))
    refreshing = threading.Thread(target=run, args=(refresh_percentiles,))
    deleting.start()
    try:
        assert locked.wait(timeout=WAIT_SECONDS)
        refreshing.start()
        # Let the refresh run until it waits for the Player lock.
        deadline = time.monotonic() + WAIT_SECONDS
        while _lock_waiters(pids) == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _lock_waiters(pids) == 1
    finally:
        go.set()
        deleting.join(timeout=WAIT_SECONDS * 2)
        if refreshing.ident is not None:
            refreshing.join(timeout=WAIT_SECONDS * 2)

    assert errors == []
    assert set(
        RatingPercentile.objects.filter(player=target).values_list(
            "rating_format", "percentile"
        )
    ) == {("singles", 15), ("doubles", 15)}
