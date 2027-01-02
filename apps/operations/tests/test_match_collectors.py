"""What OPEN samples about matches, uploads, and disputes (#813, ADR 0165: OD2,
OD3, OD6, OD8, OD21, OD26). Made-up data only."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from django.db.models import Model, QuerySet
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import ClubFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches import csv_format, results_files
from apps.matches.models import (
    BulkVoidRun,
    BulkVoidScope,
    ConfirmationDecision,
    FlagReason,
    FlagRule,
    Match,
    MatchConfirmation,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    ResultsFile,
    ResultsFileStatus,
    SubmissionBatch,
    Team,
    VoidDispute,
    VoidDisputeOutcome,
)
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.matches.workflow import held_condition
from apps.operations import match_records, registry, services
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Collector, Combine
from apps.operations.tests.registering import restored_registry
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.players.tests.factories import PlayerFactory
from config.task_counters import WAIT_LABELS

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 3, tzinfo=UTC)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
TICK = timedelta(microseconds=1)
# A day that ended.
MIDNIGHT = datetime(2026, 12, 25, tzinfo=UTC)
NOON = MIDNIGHT + DAY / 2

DAILY = (
    *("matches_recorded", "counted_matches_by_source", "match_confirm_times"),
    *("unusual_flags", "results_files", "results_file_errors", "results_file_rows"),
    *("results_file_times", "bulk_voids_finished"),
)
HOURLY = (
    *("matches_by_state", "open_disputes", "oldest_dispute_age", "held_matches"),
    *("oldest_hold_age", "open_void_disputes", "oldest_void_dispute_age"),
    *("bulk_voids_open", "matches_recorded_by_hour"),
)


def _collector(name: str) -> Collector:
    [found] = [
        one for one in registry.collectors() if name in {m.name for m in one.metrics}
    ]
    return found


def _read(name: str, at: datetime) -> dict[str, float]:
    """The readings of one metric that are not zero, by label."""
    readings = [one for one in _collector(name).read(at) if one.metric == name]
    labels = [one.label for one in readings]
    assert sorted(labels) == sorted(registry.get_metric(name).labels)
    return {one.label: one.value for one in readings if one.value}


def _values(name: str, at: datetime = NOW) -> dict[str, float]:
    return {one.metric: one.value for one in _collector(name).read(at)}


def _match(at: datetime = NOON, **values: Any) -> Match:
    """A match without players or games, recorded at a time."""
    values = {"participants": False, "games": False, **values}
    match: Match = MatchFactory.create(**values)
    raw_update(match, created_at=at)
    match.refresh_from_db()
    return match


def _set_time(row: Model, **times: datetime) -> None:
    """As a raw write would: a ledger row refuses an update."""
    QuerySet(model=type(row)).filter(pk=row.pk).update(**times)


def _batch(**values: Any) -> SubmissionBatch:
    return SubmissionBatch.objects.create(
        submitted_by_user=UserFactory.create(), **values
    )


def _file(received: datetime = NOON, **values: Any) -> ResultsFile:
    made = ResultsFile.objects.create(submission_batch=_batch(), **values)
    _set_time(made, created_at=received)
    return made


def _done(took: timedelta, at: datetime = NOON, **values: Any) -> ResultsFile:
    return _file(at - took, status=ResultsFileStatus.DONE, processed_at=at, **values)


def _failed(code: str, at: datetime = NOON, **values: Any) -> ResultsFile:
    return _file(
        at, status=ResultsFileStatus.FAILED, error_code=code, processed_at=at, **values
    )


# Who sees what, how often (OD8, OD14, OD26)


def test_od26_every_metric_needs_the_permission_of_the_match_list() -> None:
    for name in (*DAILY, *HOURLY):
        assert registry.get_metric(name).seen_by == "matches.view_match", name


def test_od8_nothing_is_finer_than_the_hour() -> None:
    assert {registry.get_metric(name).cadence for name in DAILY} == {Cadence.DAY}
    assert {registry.get_metric(name).cadence for name in HOURLY} == {Cadence.HOUR}
    finished = {
        name for name in (*DAILY, *HOURLY) if registry.get_metric(name).finished
    }
    assert finished == {*DAILY, "matches_recorded_by_hour"} - {
        "counted_matches_by_source"
    }


def test_the_way_each_metric_combines() -> None:
    by_way: dict[Combine, set[str]] = {}
    for name in (*DAILY, *HOURLY):
        by_way.setdefault(registry.get_metric(name).combine, set()).add(name)
    assert by_way[Combine.LAST] == {"counted_matches_by_source", "matches_by_state"}
    assert by_way[Combine.HIGHEST] == set(HOURLY) - {
        *("matches_by_state", "matches_recorded_by_hour")
    }


def test_the_series_that_the_matches_add() -> None:
    def count(names: tuple[str, ...]) -> int:
        return sum(len(registry.get_metric(name).labels) for name in names)

    assert (count(HOURLY), count(DAILY)) == (12, 58)


def test_od2_the_labels_are_those_of_the_records() -> None:
    assert tuple(MatchFormat.values) == match_records.FORMATS
    assert tuple(FlagRule.values) == match_records.FLAG_RULES
    assert tuple(results_files.ResultRow) == match_records.ROW_RESULTS
    assert {*match_records.OTHER_STATES, "disputed"} == set(MatchStatus.values)
    assert registry.get_metric("results_file_times").labels == WAIT_LABELS


def test_od2_every_error_code_of_a_file_has_a_label() -> None:
    source = Path(csv_format.__file__).read_text()
    codes = set(re.findall(r'CsvFileError\(\s*"(\w+)"', source))
    assert len(codes) >= 4
    codes |= {results_files.EXPIRED, results_files.VOIDED}
    assert {*codes, "other"} == set(match_records.FILE_ERRORS)


# Matches recorded


@pytest.fixture
def one_of_each() -> dict[str, Match]:
    """A confirmed match of each source."""
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    with_file = _batch()
    ResultsFile.objects.create(submission_batch=with_file)
    confirmed: dict[str, Any] = {"status": MatchStatus.CONFIRMED}
    return {
        "player": _match(**confirmed),
        "organizer": _match(event=event, **confirmed),
        "results_file": _match(event=event, submission_batch=with_file, **confirmed),
        "partner_app": _match(by_application=True, event=event, **confirmed),
    }


@pytest.mark.usefixtures("one_of_each")
def test_the_matches_of_a_day_by_source_and_format() -> None:
    _match(format=MatchFormat.DOUBLES)
    # An upload without a results file, and one of an application.
    _match(event=EventFactory.create(), submission_batch=_batch())
    app = PartnerApplicationFactory.create()
    app_batch = SubmissionBatch.objects.create(submitted_by_application=app)
    _match(
        direct=True,
        submitted_by_application=app,
        submission_batch=app_batch,
        format=MatchFormat.DOUBLES,
    )
    _match(club=ClubFactory.create())

    assert _read("matches_recorded", MIDNIGHT) == {
        "player.singles": 2,
        "player.doubles": 1,
        "organizer.singles": 2,
        "results_file.singles": 1,
        "partner_app.singles": 1,
        "partner_app.doubles": 1,
    }


def test_the_day_is_the_utc_day_of_the_recording_in_every_state() -> None:
    for at in (MIDNIGHT - TICK, MIDNIGHT + DAY):
        _match(at)
    for at, status in zip(
        (MIDNIGHT, NOON, NOON, MIDNIGHT + DAY - TICK), MatchStatus, strict=True
    ):
        _match(at, status=status)

    assert _read("matches_recorded", MIDNIGHT) == {"player.singles": 4}


def test_a_correction_is_not_recorded_again() -> None:
    old = _match(status=MatchStatus.VOIDED)
    _match(corrects=old, status=MatchStatus.CONFIRMED)

    assert _read("matches_recorded", MIDNIGHT) == {"player.singles": 1}
    assert _values("matches_recorded_by_hour", NOON) == {"matches_recorded_by_hour": 1}
    # It is the one that counts.
    assert _read("counted_matches_by_source", NOW) == {"player.singles": 1}


def test_the_matches_of_an_hour() -> None:
    for at in (NOON - TICK, NOON, NOON + HOUR - TICK, NOON + HOUR):
        _match(at)

    assert _values("matches_recorded_by_hour", NOON) == {"matches_recorded_by_hour": 2}


def test_the_matches_of_a_time_fit_an_index() -> None:
    """The index starts with the state, so the query has to name every one. The
    plan itself depends on what Postgres knows of the table."""
    with CaptureQueriesContext(connection) as queries:
        _read("matches_recorded", MIDNIGHT)

    assert ["status", "created_at"] in [index.fields for index in Match._meta.indexes]
    [query] = queries
    where = query["sql"].partition(" WHERE ")[2]
    [states] = re.findall(r'"matches_match"\."status" IN \(([^)]*)\)', where)
    assert set(re.findall(r"\w+", states)) == set(MatchStatus.values)
    assert '"matches_match"."created_at" >= ' in where
    assert '"matches_match"."created_at" < ' in where


# Counted matches


def _hold(match: Match, earlier: Match, at: datetime = NOON) -> MatchFlag:
    flag = MatchFlag.objects.create(
        match=match, duplicate_of=earlier, reason=FlagReason.POSSIBLE_DUPLICATE
    )
    _set_time(flag, created_at=at)
    return flag


def test_the_counted_matches_add_up_to_their_total(
    one_of_each: dict[str, Match],
) -> None:
    _match(format=MatchFormat.DOUBLES, status=MatchStatus.CONFIRMED)
    # A hold on two of them, and matches in the other states.
    _hold(one_of_each["results_file"], one_of_each["organizer"])
    for status in (MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED):
        _match(status=status)

    with CaptureQueriesContext(connection) as queries:
        readings = list(_collector("counted_matches").read(NOW))

    assert len(queries) == 1
    found = {(one.metric, one.label): one.value for one in readings if one.value}
    assert found == {
        ("counted_matches", ""): 3,
        ("counted_matches_by_source", "player.singles"): 1,
        ("counted_matches_by_source", "player.doubles"): 1,
        ("counted_matches_by_source", "partner_app.singles"): 1,
    }
    assert Match.objects.counted().count() == 3


# Time to confirm


def _confirmed(
    took: tuple[timedelta | None, timedelta | None],
    *,
    recorded: datetime = MIDNIGHT - DAY,
    decision: ConfirmationDecision = ConfirmationDecision.CONFIRM,
    **values: Any,
) -> Match:
    """A match that the first player of each team confirmed after a time."""
    match = _match(recorded, participants=True, games=True, **values)
    for team, after in zip(Team, took, strict=True):
        if after is None:
            continue
        player = match.participants.filter(team=team).order_by("pk")[0].player
        row = MatchConfirmation.objects.create(
            match=match, player=player, decision=decision
        )
        _set_time(row, created_at=recorded + after)
    return match


def test_the_time_until_a_player_on_each_team_confirmed() -> None:
    # The one who recorded it confirms at once, and the day is that of the other.
    _confirmed((timedelta(0), DAY + HOUR))
    _confirmed((DAY + 4 * HOUR, timedelta(0)))
    # Recorded on the same day.
    _confirmed((timedelta(0), HOUR / 2), recorded=NOON)

    assert _read("match_confirm_times", MIDNIGHT) == {
        "to_3600000ms": 1,
        "to_172800000ms": 2,
    }


def test_a_second_player_of_a_team_changes_nothing() -> None:
    match = _confirmed((timedelta(0), DAY + HOUR), format=MatchFormat.DOUBLES)
    late = match.participants.filter(team=Team.B).order_by("-pk")[0].player
    row = MatchConfirmation.objects.create(
        match=match, player=late, decision=ConfirmationDecision.CONFIRM
    )
    _set_time(row, created_at=MIDNIGHT + DAY)

    assert _read("match_confirm_times", MIDNIGHT) == {"to_172800000ms": 1}
    assert _read("match_confirm_times", MIDNIGHT + DAY) == {}


def test_a_match_that_one_team_confirmed_still_waits() -> None:
    _confirmed((DAY, None))
    _confirmed((DAY, DAY), decision=ConfirmationDecision.DISPUTE)

    assert _read("match_confirm_times", MIDNIGHT) == {}


def test_only_matches_that_wait_for_their_players_have_a_time() -> None:
    both = (timedelta(0), DAY)
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    _confirmed(both, event=event)
    _confirmed(both, direct=True)
    assert _read("match_confirm_times", MIDNIGHT) == {}

    _confirmed(both)
    _confirmed(both, event=event, organizer_trial=True)
    _confirmed(both, direct=True, application_trial=True)
    assert _read("match_confirm_times", MIDNIGHT) == {"to_86400000ms": 3}


# Unusual submission flags


def test_the_unusual_flags_of_a_day_by_rule() -> None:
    first, second = _match(), _match()
    for match, rule, at in (
        (first, FlagRule.LARGE_BATCH, MIDNIGHT),
        (second, FlagRule.LARGE_BATCH, NOON),
        (first, FlagRule.SAME_SCORES, NOON),
        (first, FlagRule.DAILY_VOLUME, MIDNIGHT + DAY),
    ):
        flag = MatchFlag.objects.create(
            match=match, reason=FlagReason.UNUSUAL_SUBMISSION, rule=rule
        )
        _set_time(flag, created_at=at)
    # A hold is no unusual flag.
    _hold(second, first)

    assert _read("unusual_flags", MIDNIGHT) == {"large_batch": 2, "same_scores": 1}


# Results files


def _rows(*results: str) -> list[dict[str, Any]]:
    return [
        {"row": n, "sequence": n, "result": result, "match": None}
        for n, result in enumerate(results, start=1)
    ]


def test_the_files_of_a_day_by_what_became_of_them() -> None:
    _file()
    _done(HOUR, at=MIDNIGHT)
    _done(HOUR, at=MIDNIGHT + DAY - TICK)
    _done(HOUR, at=MIDNIGHT + DAY)
    _failed("no_rows")
    _failed("malformed", at=MIDNIGHT - TICK)

    # One was received the day before, and one of these ended the day after.
    assert _read("results_files", MIDNIGHT) == {
        "received": 4,
        "processed": 2,
        "failed": 1,
    }


def test_od2_a_code_that_open_does_not_know_is_other() -> None:
    for code in ("no_rows", "no_rows", "voided", "made_up_code", "another"):
        _failed(code)

    assert _read("results_file_errors", MIDNIGHT) == {
        "no_rows": 2,
        "voided": 1,
        "other": 2,
    }


def test_the_rows_of_a_day_by_result() -> None:
    _done(HOUR, report=_rows("recorded", "recorded", "failed"))
    # What a file recorded before it was voided is in the ledger.
    _failed("voided", report=_rows("recorded", "duplicate"))
    _done(HOUR, report=[*_rows("made_up"), {"row": 2}])
    _done(HOUR, at=MIDNIGHT + DAY, report=_rows("failed"))
    _file(report=_rows("recorded"))

    assert _read("results_file_rows", MIDNIGHT) == {
        "recorded": 3,
        "duplicate": 1,
        "failed": 1,
    }


def test_the_time_to_process_a_file() -> None:
    _done(timedelta(seconds=4))
    _done(timedelta(seconds=20))
    _done(timedelta(seconds=30))
    # A file that failed or expired says nothing about the speed.
    _failed("expired")

    assert _read("results_file_times", MIDNIGHT) == {
        "to_5000ms": 1,
        "to_30000ms": 2,
    }


# Bulk voids


def _run(created: datetime, finished: datetime | None = None) -> BulkVoidRun:
    return BulkVoidRun.objects.create(
        scope=BulkVoidScope.BATCH,
        submission_batch=_batch(),
        requested_by=UserFactory.create(),
        reason="made-up reason",
        created_at=created,
        # What the sweep does with a run that makes no progress.
        progressed_at=NOW,
        finished_at=finished,
    )


def test_a_bulk_void_that_is_unfinished_after_an_hour_is_late() -> None:
    assert _read("bulk_voids_open", NOW) == {}
    _run(NOW - HOUR)
    _run(NOW)
    _run(NOW - HOUR - TICK)
    _run(NOW - DAY, finished=NOW - HOUR)

    assert _read("bulk_voids_open", NOW) == {"running": 2, "late": 1}


def test_the_bulk_voids_that_finished_on_a_day() -> None:
    for at in (MIDNIGHT - TICK, MIDNIGHT, NOON, MIDNIGHT + DAY):
        _run(MIDNIGHT - DAY, finished=at)
    _run(NOON)

    assert _values("bulk_voids_finished", MIDNIGHT) == {"bulk_voids_finished": 2}


# States, disputes, and holds


def _dispute(match: Match, at: datetime, *, withdrawn: bool = False) -> None:
    player = PlayerFactory.create()
    decisions = [ConfirmationDecision.DISPUTE]
    if withdrawn:
        decisions.append(ConfirmationDecision.WITHDRAW)
    for decision in decisions:
        row = MatchConfirmation.objects.create(
            match=match, player=player, decision=decision
        )
        _set_time(row, created_at=at)


def test_the_matches_in_each_state() -> None:
    for status, count in zip(MatchStatus, (1, 2, 3, 4), strict=True):
        for _ in range(count):
            _match(status=status)

    assert _read("matches_by_state", NOW) == {
        "pending": 1,
        "confirmed": 2,
        "voided": 4,
    }
    assert _values("open_disputes")["open_disputes"] == 3


def test_the_age_of_the_oldest_dispute() -> None:
    found = _values("open_disputes")
    assert (found["open_disputes"], found["oldest_dispute_age"]) == (0, 0)

    match = _match(status=MatchStatus.DISPUTED)
    _dispute(match, NOW - 3 * DAY)
    _dispute(match, NOW - 2 * DAY)
    # Neither a dispute that was withdrawn nor one that is over.
    _dispute(match, NOW - 5 * DAY, withdrawn=True)
    _dispute(_match(status=MatchStatus.VOIDED), NOW - 9 * DAY)

    found = _values("open_disputes")
    assert (found["open_disputes"], found["oldest_dispute_age"]) == (1, 3 * 86400)


def test_od21_an_age_that_nobody_knows_is_a_gap() -> None:
    _match(status=MatchStatus.DISPUTED)

    found = _values("open_disputes")

    assert found["open_disputes"] == 1
    assert "oldest_dispute_age" not in found


def test_the_held_matches_are_those_of_the_hold_rule() -> None:
    assert _values("held_matches") == {"held_matches": 0, "oldest_hold_age": 0}
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    states = {name: _match(status=MatchStatus(name)) for name in MatchStatus.values}
    trusted = _match(event=event, status=MatchStatus.CONFIRMED)
    twin = _match(event=event, status=MatchStatus.CONFIRMED, fingerprint="a" * 64)
    report = _match(status=MatchStatus.CONFIRMED, fingerprint="a" * 64, repeat=1)
    third = _match(status=MatchStatus.CONFIRMED)
    # Holds both. The same match is held by two flags.
    _hold(states["confirmed"], states["pending"], NOW - 2 * DAY)
    _hold(states["disputed"], states["pending"], NOW - 3 * DAY)
    # The older flags hold nothing: a voided match, and one that was resolved.
    _hold(states["voided"], third, NOW - 20 * DAY)
    resolved = _hold(third, states["confirmed"], NOW - 21 * DAY)
    MatchFlag.objects.filter(pk=resolved.pk).update(
        resolution="approved", resolved_at=NOW
    )
    # A report that is not confirmed holds no trusted match, but is held.
    _hold(trusted, _match(), NOW - 4 * DAY)
    # A match told twice: the report is held, and holds nothing.
    _hold(twin, report, NOW - 5 * DAY)
    _hold(third, report, NOW - 6 * DAY)

    held = Match.objects.filter(held_condition())

    assert _values("held_matches") == {
        "held_matches": held.count(),
        "oldest_hold_age": 6 * 86400,
    }
    assert held.count() == 5


def test_the_open_void_disputes_are_counted_by_match() -> None:
    assert _values("open_void_disputes") == {
        "open_void_disputes": 0,
        "oldest_void_dispute_age": 0,
    }
    voided = _match(status=MatchStatus.VOIDED)
    for match, at, outcome in (
        (voided, NOW - 2 * DAY, ""),
        (voided, NOW - DAY, ""),
        (voided, NOW - 8 * DAY, VoidDisputeOutcome.WITHDRAWN),
        (_match(status=MatchStatus.VOIDED), NOW - 9 * DAY, VoidDisputeOutcome.UPHELD),
    ):
        row = VoidDispute.objects.create(
            match=match,
            player=PlayerFactory.create(),
            outcome=outcome,
            closed_at=NOW if outcome else None,
        )
        _set_time(row, created_at=at)

    assert _values("open_void_disputes") == {
        "open_void_disputes": 1,
        "oldest_void_dispute_age": 2 * 86400,
    }


# All of them


@pytest.fixture
def only_ours() -> Iterator[None]:
    """No other collector runs."""
    names = {*DAILY, *HOURLY}
    kept = [
        one
        for one in registry.collectors()
        if names & {metric.name for metric in one.metrics}
    ]
    with restored_registry(empty=True):
        registry._collectors.extend(kept)
        yield


@pytest.mark.usefixtures("only_ours")
def test_od21_a_quiet_day_is_zero_in_every_series() -> None:
    services.take_samples(NOW)

    for name in HOURLY:
        assert Sample.objects.filter(metric=name).exists(), name
    # A ranking stores no zeros.
    for name in set(DAILY) - {"results_file_errors"}:
        rows = DailySample.objects.filter(metric=name)
        expected = 1 if name == "counted_matches_by_source" else 397
        assert rows.values("day").distinct().count() == expected, name
        assert not rows.exclude(last=0).exists(), name


@pytest.mark.usefixtures("only_ours")
def test_od17_each_kind_of_record_has_a_collector_of_its_own() -> None:
    groups = [{m.name for m in one.metrics} for one in registry.collectors()]

    assert sorted(map(sorted, groups)) == sorted(
        map(
            sorted,
            [
                {"matches_recorded"},
                {"counted_matches", "counted_matches_by_source"},
                {"match_confirm_times"},
                {"unusual_flags"},
                {
                    *("results_files", "results_file_errors"),
                    *("results_file_rows", "results_file_times"),
                },
                {"bulk_voids_finished"},
                {"matches_by_state", "open_disputes", "oldest_dispute_age"},
                {"held_matches", "oldest_hold_age"},
                {"open_void_disputes", "oldest_void_dispute_age"},
                {"bulk_voids_open"},
                {"matches_recorded_by_hour"},
            ],
        )
    )


@pytest.mark.usefixtures("only_ours", "one_of_each")
def test_od3_no_text_leaves_the_database() -> None:
    """A stored report is only counted in, and no query returns it, the file, a
    typed reason, or who sent anything."""
    _done(HOUR, report=_rows("recorded"))
    _run(NOW - DAY)
    with CaptureQueriesContext(connection) as queries:
        for one in registry.collectors():
            list(one.read(MIDNIGHT))

    assert len(queries) >= 12
    sql = "\n".join(query["sql"] for query in queries)
    for column in ("content", "reason", "public_code", "location", "external_id"):
        assert f'"matches_resultsfile"."{column}"' not in sql
        assert f'"matches_bulkvoidrun"."{column}"' not in sql
        assert f'"matches_match"."{column}"' not in sql
    # The report shows up only inside the function that counts.
    mentions = re.findall(r'(\w+)\("matches_resultsfile"\."report"', sql)
    assert set(mentions) == {"jsonb_path_query_array"}
    assert sql.count('"report"') == len(mentions)
