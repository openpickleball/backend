"""The stored match updates of the current ledger (#55, ADR 0162).

Every full replay replaces all ``MatchUpdate`` rows with what the engine
reported, in its own transaction. A live update adds the rows of its
Match, marked as not from a replay. Made-up data only.
"""

from collections.abc import Callable
from dataclasses import asdict
from datetime import date, timedelta
from typing import Any

import pytest
from django.db import IntegrityError, connection, models, transaction

from apps.accounts.deletion import delete_account
from apps.matches.models import Match, MatchFormat, MatchStatus, RatingFormat, Team
from apps.matches.tests.factories import raw_update, void_for_test
from apps.ratings import services
from apps.ratings.engine_adapter import (
    MatchUpdateValues,
    counted_engine_matches,
    run_replay,
)
from apps.ratings.models import (
    MatchUpdate,
    MatchUpdateWriteRefused,
    RatingReplay,
    RatingReplayRequest,
    RatingState,
    ReplayReason,
)
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    recompute_ratings,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import (
    MENS_SINGLES,
    PLAYED_ON,
    saved_match,
    varied_ledger,
)
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

AS_OF = date(2026, 4, 30)


def _replay() -> RatingReplay:
    RatingReplayRequest.objects.create(
        earliest_date=PLAYED_ON, reason=ReplayReason.VOID
    )
    assert replay_ratings(as_of=AS_OF) == ReplayOutcome.REPLAYED
    replay: RatingReplay = RatingReplay.objects.latest("pk")
    return replay


def _stored() -> dict[tuple[str, str], dict[str, Any]]:
    """Every row's engine values, by Match OPEN Code and rating format."""
    return {
        (str(row.match.public_code), row.rating_format): {
            "expected_a": row.expected_a,
            "actual_a": row.actual_a,
            "win_probability_a": row.win_probability_a,
            "players": row.players,
        }
        for row in MatchUpdate.objects.select_related("match")
    }


def _reported(updates: tuple[MatchUpdateValues, ...]) -> dict[Any, dict[str, Any]]:
    found: dict[Any, dict[str, Any]] = {}
    for update in updates:
        values = asdict(update)
        found[values.pop("match_code"), values.pop("rating_format")] = values
    return found


def _expected() -> dict[Any, dict[str, Any]]:
    return _reported(run_replay(counted_engine_matches(), AS_OF).updates)


# Replays


def test_a_replay_stores_every_update_and_names_itself() -> None:
    varied_ledger()

    replay = _replay()

    assert len(_stored()) == 9
    assert _stored() == _expected()
    assert set(MatchUpdate.objects.values_list("replay", flat=True)) == {replay.pk}
    assert not any(row.provisional for row in MatchUpdate.objects.all())


def test_a_recompute_replaces_every_row() -> None:
    varied_ledger()
    _replay()
    old = set(MatchUpdate.objects.values_list("pk", flat=True))

    recompute_ratings(as_of=AS_OF)

    assert _stored() == _expected()
    assert not old & set(MatchUpdate.objects.values_list("pk", flat=True))
    assert set(MatchUpdate.objects.values_list("replay", flat=True)) == {
        RatingReplay.objects.latest("pk").pk
    }


def test_a_dry_run_writes_no_row() -> None:
    varied_ledger()

    recompute_ratings(as_of=AS_OF, dry_run=True)

    assert not MatchUpdate.objects.exists()


def test_a_failed_replay_changes_no_row(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = varied_ledger()
    _replay()
    before = list(MatchUpdate.objects.order_by("pk").values())
    raw_update(ledger[0], status=MatchStatus.VOIDED)
    RatingReplayRequest.objects.create(
        earliest_date=PLAYED_ON, reason=ReplayReason.VOID
    )

    def fail(*args: object) -> None:
        raise RuntimeError("Made-up failure.")

    monkeypatch.setattr(services, "_save_engine_snapshot", fail)
    with pytest.raises(RuntimeError):
        replay_ratings(as_of=AS_OF)

    assert list(MatchUpdate.objects.order_by("pk").values()) == before


def test_a_voided_match_leaves_no_row_and_later_matches_are_rated_again() -> None:
    ledger = varied_ledger()
    _replay()
    before = _stored()

    void_for_test(ledger[0])
    _replay()

    after = _stored()
    code = str(ledger[0].public_code)
    assert not [key for key in after if key[0] == code]
    assert after == _expected()
    later = (str(ledger[1].public_code), "doubles")
    assert after[later]["expected_a"] != before[later]["expected_a"]


def test_a_replay_of_an_empty_ledger_leaves_no_row() -> None:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        confirm=[(Team.A, 0), (Team.B, 0)],
    )
    _replay()
    assert MatchUpdate.objects.count() == 1

    void_for_test(match)
    _replay()

    assert not MatchUpdate.objects.exists()


def test_a_deleted_account_changes_no_row() -> None:
    ledger = varied_ledger()
    _replay()
    before = _stored()
    first = ledger[0].participants.select_related("player__account").first()
    assert first is not None

    delete_account(first.player.account, actor=first.player.account)
    assert _stored() == before
    _replay()

    assert _stored() == before


# Live updates


def test_live_updates_add_the_rows_a_replay_then_replaces() -> None:
    ledger = varied_ledger()

    for match in ledger:
        assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    live = _stored()
    assert live == _expected()
    assert all(row.provisional for row in MatchUpdate.objects.all())
    replay = _replay()
    assert _stored() == live
    assert set(MatchUpdate.objects.values_list("replay", flat=True)) == {replay.pk}


def test_a_live_update_after_a_replay_keeps_the_replayed_rows() -> None:
    ledger = varied_ledger()
    last = ledger[-1]
    raw_update(last, status=MatchStatus.PENDING)
    replay = _replay()
    raw_update(last, status=MatchStatus.CONFIRMED)

    assert update_ratings_for_match(last.pk) == LiveUpdateOutcome.UPDATED

    assert _stored() == _expected()
    provisional = {row.match_id for row in MatchUpdate.objects.all() if row.provisional}
    assert provisional == {last.pk}
    assert MatchUpdate.objects.filter(replay=replay).count() == 7


def test_a_redelivered_live_update_adds_no_row() -> None:
    match = varied_ledger()[0]
    update_ratings_for_match(match.pk)
    before = list(MatchUpdate.objects.order_by("pk").values())

    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UNCHANGED

    assert list(MatchUpdate.objects.order_by("pk").values()) == before


def test_a_rejected_live_update_writes_no_row() -> None:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        confirm=[(Team.A, 0)],
    )

    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.REJECTED

    assert not MatchUpdate.objects.exists()


def test_a_late_live_update_writes_no_row() -> None:
    later, players = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        confirm=[(Team.A, 0), (Team.B, 0)],
    )
    earlier, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players=players,
        confirm=[(Team.A, 0), (Team.B, 0)],
        played_on=PLAYED_ON - timedelta(days=5),
    )
    update_ratings_for_match(later.pk)

    assert update_ratings_for_match(earlier.pk) == LiveUpdateOutcome.LATE

    assert {row.match_id for row in MatchUpdate.objects.all()} == {later.pk}


def test_a_failed_live_update_writes_no_row(monkeypatch: pytest.MonkeyPatch) -> None:
    match = varied_ledger()[0]

    def fail(*args: object) -> None:
        raise RuntimeError("Made-up failure.")

    monkeypatch.setattr(services, "_save_engine_snapshot", fail)
    with pytest.raises(RuntimeError):
        update_ratings_for_match(match.pk)

    assert not MatchUpdate.objects.exists()
    assert not RatingState.objects.exists()


# The replay locks no Match row


@pytest.mark.django_db(transaction=True)
def test_a_replay_does_not_wait_for_a_locked_match() -> None:
    # Self-reported, so nothing here writes an Audit Event that stays: the
    # audit table refuses the teardown's flush once it has a row.
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        confirm=[(Team.A, 0), (Team.B, 0)],
    )
    other = connection.copy()
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute(
                f"SELECT 1 FROM {Match._meta.db_table} "  # noqa: S608 - table name from the model, id is a parameter
                "WHERE id = %s FOR UPDATE",
                [match.pk],
            )
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '2s'")
            _replay()
            # The deferred foreign key checks, which a commit would run.
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            assert MatchUpdate.objects.count() == 1
            transaction.set_rollback(True)
    finally:
        other.rollback()
        other.close()


# The model


def _row(**overrides: Any) -> MatchUpdate:
    values: dict[str, Any] = {
        "rating_format": RatingFormat.SINGLES,
        "expected_a": 0.5,
        "actual_a": 0.6,
        "win_probability_a": 0.5,
        "players": {},
    }
    values.update(overrides)
    if "match" not in values:
        values["match"], _ = saved_match(
            match_format=MatchFormat.SINGLES, divisions=MENS_SINGLES
        )
    return MatchUpdate(**values)


def test_a_row_gives_one_players_values() -> None:
    match = varied_ledger()[0]
    update_ratings_for_match(match.pk)
    row = MatchUpdate.objects.get(match=match, rating_format=RatingFormat.DOUBLES)
    reported = {
        update.rating_format: update
        for update in run_replay(counted_engine_matches(), AS_OF).updates
        if update.match_code == str(match.public_code)
    }["doubles"]

    for code, values in reported.players.items():
        assert row.values_for(code) == values


def test_a_row_shows_its_match_code_and_format() -> None:
    row = _row()

    assert str(row) == f"{row.match.public_code} singles"


def test_one_row_per_match_and_format() -> None:
    row = _row()
    row.save()

    with pytest.raises(IntegrityError), transaction.atomic():
        _row(match=row.match).save()


@pytest.mark.parametrize(
    "values",
    [
        {"rating_format": "triples"},
        {"expected_a": -0.1},
        {"expected_a": 1.1},
        {"expected_a": float("nan")},
        {"actual_a": -0.1},
        {"actual_a": 1.1},
        {"actual_a": float("nan")},
        {"win_probability_a": -0.1},
        {"win_probability_a": 1.1},
        {"win_probability_a": float("nan")},
    ],
)
def test_the_database_refuses_a_value_out_of_range(values: dict[str, Any]) -> None:
    row = _row(**values)

    with pytest.raises(IntegrityError), transaction.atomic():
        row.save()


def test_the_ends_of_each_range_and_no_chance_are_allowed() -> None:
    _row(expected_a=0.0, actual_a=1.0, win_probability_a=None).save()
    _row(expected_a=1.0, actual_a=0.0, win_probability_a=1.0).save()

    assert MatchUpdate.objects.count() == 2


def test_a_stored_row_cannot_be_saved_again_or_deleted() -> None:
    row = _row(replay=make_replay())
    row.save()

    with pytest.raises(MatchUpdateWriteRefused):
        row.save()
    with pytest.raises(MatchUpdateWriteRefused):
        row.save(update_fields=["expected_a"])
    with pytest.raises(MatchUpdateWriteRefused) as caught:
        row.delete()

    assert str(caught.value) == MatchUpdateWriteRefused.message
    assert MatchUpdate.objects.count() == 1


BULK_CALLS: dict[str, Callable[[models.QuerySet[Any]], object]] = {
    "update": lambda rows: rows.update(expected_a=0.1),
    "delete": lambda rows: rows.delete(),
    "bulk_update": lambda rows: rows.bulk_update(list(rows), ["expected_a"]),
    "upsert": lambda rows: rows.bulk_create(
        list(rows),
        update_conflicts=True,
        update_fields=["expected_a"],
        unique_fields=["match", "rating_format"],
    ),
}


@pytest.mark.parametrize("manager", ["_default_manager", "_base_manager"])
@pytest.mark.parametrize("call", sorted(BULK_CALLS))
def test_bulk_changes_are_refused(manager: str, call: str) -> None:
    _row().save()

    with pytest.raises(MatchUpdateWriteRefused):
        BULK_CALLS[call](getattr(MatchUpdate, manager).all())

    assert MatchUpdate.objects.get().expected_a == 0.5
