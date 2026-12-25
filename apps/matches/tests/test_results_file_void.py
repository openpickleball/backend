"""An Organizer voids every match of one of its results files (#761).

``start_results_file_void`` checks the member and stores a
``BulkVoidRun`` with scope ``organizer``; ``run_bulk_void`` voids each
match in its own transaction through ``void_match``, so every rule of the
single void is asked again for each one, under its locks. Made-up data
only.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any
from unittest import mock

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    end_trial_for_test,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import results_files, tasks, workflow
from apps.matches.models import (
    BulkVoidRun,
    BulkVoidScope,
    Match,
    MatchFormat,
    MatchStatus,
    ResultsFile,
    ResultsFileStatus,
)
from apps.matches.permissions import MatchActionDenied
from apps.matches.results_files import ChangeWindowClosed, process_results_file
from apps.matches.tests.clock import PINNED_TODAY, pin_today
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.results_file_builders import (
    moderator,
    organizer_member,
    row,
    upload,
)
from apps.matches.tests.results_file_void_builders import (
    AUTHORITY_LOSSES,
    REASON,
    confirm_by_players,
    matches_of,
    pairs,
    start,
    statuses,
    take_away,
    uploaded,
)
from apps.matches.tests.void_dispute_builders import event_match, events_of, member_of
from apps.matches.workflow import (
    BulkVoidResult,
    BulkVoidRunning,
    MatchStateError,
    ReasonRequired,
    corrected_versions,
    dispute_match,
    dispute_void,
    edit_match,
    resolve_dispute,
    restore_voided_match,
    run_bulk_void,
    start_results_file_void,
    start_submission_batch_void,
    void_match,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
V, C, P, D = (
    MatchStatus.VOIDED,
    MatchStatus.CONFIRMED,
    MatchStatus.PENDING,
    MatchStatus.DISPUTED,
)


@pytest.fixture
def owned() -> tuple[Event, User]:
    return organizer_member()


@pytest.fixture
def trial() -> tuple[Event, User]:
    event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    return event, member_of(event)


def _players(match: Match) -> list[Player]:
    return [p.player for p in match.participants.order_by("pk")]


def _correct(match: Match, member: User, loser: int) -> Match:
    a, b = _players(match)
    return edit_match(
        match,
        actor=member,
        reason=REASON,
        format=MatchFormat.SINGLES,
        team_a=[a],
        team_b=[b],
        games=((11, loser),),
        played_on=WORKFLOW_PLAYED_ON,
        as_organizer=True,
    )


def _clock_after(calls: int) -> Callable[[], float]:
    readings = count()
    return lambda: 0.0 if next(readings) < calls else 1e12


# The whole upload


def test_any_member_voids_an_upload_and_the_fixed_file_is_recorded(
    owned: tuple[Event, User],
) -> None:
    event, uploader = owned
    other = member_of(event)
    players = pairs(3)
    wrong = uploaded(uploader, event, players)
    assert statuses(wrong) == [C, C, C]

    run = start(wrong, other)
    result = run_bulk_void(run.pk)

    assert result == BulkVoidResult(voided=3, skipped=0, refused=0)
    assert statuses(wrong) == [V, V, V]
    fixed = uploaded(uploader, event, players, loser=4)
    assert [r["result"] for r in fixed.report] == ["recorded"] * 3
    assert statuses(fixed) == [C, C, C]
    assert all(match.is_counted() for match in matches_of(fixed))


@pytest.mark.match_age_limit
def test_a_match_too_old_to_upload_again_is_voided_all_the_same(
    owned: tuple[Event, User],
) -> None:
    """The members are told to correct such a match instead."""
    event, member = owned
    today = datetime.now(UTC).date()
    old, recent = today - timedelta(days=40), today - timedelta(days=25)
    a, b, c, d = pairs(2)

    def rows(loser: int) -> list[list[str]]:
        made = [row(a, b, loser), row(c, d, loser)]
        made[0][3], made[1][3] = old.isoformat(), recent.isoformat()
        return made

    with mock.patch.object(tasks.process_results_file, "delay"):
        wrong = upload(member, event, rows(7))
        # Uploaded 20 days ago, when both matches were in time.
        ResultsFile.objects.filter(pk=wrong.pk).update(
            created_at=timezone.now() - timedelta(days=20)
        )
        process_results_file(wrong.pk)
        assert statuses(wrong) == [C, C]
        assert run_bulk_void(start(wrong, member).pk) == BulkVoidResult(2, 0, 0)

        fixed = upload(member, event, rows(4))
        process_results_file(fixed.pk)

    report = ResultsFile.objects.get(pk=fixed.pk).report
    assert [line["result"] for line in report] == ["failed", "recorded"]
    assert [issue["code"] for issue in report[0]["issues"]] == ["too_old"]
    assert statuses(fixed) == [C]


def test_the_stored_run_names_the_member_the_batch_and_the_reason(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2))

    run = start(results_file, member)

    stored = BulkVoidRun.objects.get(pk=run.pk)
    assert stored.scope == BulkVoidScope.ORGANIZER
    assert stored.submission_batch_id == results_file.submission_batch_id
    assert stored.requested_by_id == member.pk
    assert stored.reason == REASON
    assert stored.last_match_id == max(m.pk for m in matches_of(results_file))
    assert statuses(results_file) == [C, C]


def test_each_void_is_an_organizers_void_and_the_run_has_one_event(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2))

    run_bulk_void(start(results_file, member).pk)

    for match in matches_of(results_file):
        [voided] = events_of(match, AuditAction.MATCH_VOID)
        assert voided.actor_user_id == member.pk
        assert voided.reason == REASON
        assert voided.after == {"status": "voided", "rule": "organizer_void"}
    [bulk] = AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_VOID)
    assert bulk.actor_user_id == member.pk
    assert bulk.target_object_id == str(results_file.submission_batch_id)
    assert bulk.after == {
        "scope": "organizer",
        "recorded_since": None,
        "voided": 2,
        "skipped": 0,
        "refused": 0,
    }


def test_a_player_can_dispute_the_void(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    run_bulk_void(start(results_file, member).pk)
    [match] = matches_of(results_file)

    dispute_void(match, actor=_players(match)[0].account)

    assert match.void_disputes.count() == 1


def test_a_disputed_match_is_settled_as_voided(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    [match] = matches_of(results_file)
    dispute_match(match, actor=_players(match)[0].account)

    assert run_bulk_void(start(results_file, member).pk) == BulkVoidResult(1, 0, 0)

    [outcome] = events_of(match, AuditAction.DISPUTE_OUTCOME)
    assert outcome.after == {"status": "voided"}
    assert outcome.reason == REASON
    assert events_of(match, AuditAction.MATCH_VOID) == []


def test_only_the_files_own_matches_are_voided(owned: tuple[Event, User]) -> None:
    event, member = owned
    wrong = uploaded(member, event, pairs(1))
    other = uploaded(member, event, pairs(1))
    alone = event_match(event, pairs(2), member)

    run_bulk_void(start(wrong, member).pk)

    assert statuses(wrong) == [V]
    assert statuses(other) == [C]
    assert Match.objects.get(pk=alone.pk).status == C


# A file still pending


def _stopped_partway(member: User, event: Event, players: list[Player]) -> ResultsFile:
    """A file with every row recorded whose run stopped before its end."""
    results_file = uploaded(member, event, players, process=False)
    with mock.patch.object(results_files, "_finish"):
        process_results_file(results_file.pk)
    return results_file


def test_a_pending_file_is_failed_first(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = _stopped_partway(member, event, pairs(2))

    run = start(results_file, member)

    stored = ResultsFile.objects.get(pk=results_file.pk)
    assert stored.status == ResultsFileStatus.FAILED
    assert stored.error_code == "voided"
    assert bytes(stored.content) == b""
    assert run.notice_batch_ids == [results_file.submission_batch_id]
    assert run_bulk_void(run.pk) == BulkVoidResult(2, 0, 0)
    before = Match.objects.count()
    process_results_file(results_file.pk)
    assert Match.objects.count() == before


def test_a_file_voided_between_two_rows_records_no_later_row(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2), process=False)
    record_row = results_files._record_row

    def stop_at_the_second(row: Any, *args: Any, **kwargs: Any) -> Any:
        if row.sequence == 2:
            raise RuntimeError("Made-up crash of the worker.")
        return record_row(row, *args, **kwargs)

    with (
        mock.patch.object(results_files, "_record_row", stop_at_the_second),
        pytest.raises(RuntimeError, match="Made-up crash"),
    ):
        process_results_file(results_file.pk)
    assert statuses(results_file) == [C]
    stored = ResultsFile.objects.get(pk=results_file.pk)
    assert stored.status == ResultsFileStatus.PENDING

    assert run_bulk_void(start(results_file, member).pk) == BulkVoidResult(1, 0, 0)

    process_results_file(results_file.pk)
    assert statuses(results_file) == [V]


def test_a_file_with_no_match_yet_records_none_later(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2), process=False)

    assert run_bulk_void(start(results_file, member).pk) == BulkVoidResult(0, 0, 0)

    process_results_file(results_file.pk)
    assert matches_of(results_file) == []


def test_the_players_of_a_match_left_counting_still_hear_it_was_recorded(
    owned: tuple[Event, User], django_capture_on_commit_callbacks: Capture
) -> None:
    event, member = owned
    results_file = _stopped_partway(member, event, pairs(1))
    run = start(results_file, member)
    take_away("membership removed", event, member)

    with (
        mock.patch.object(tasks.send_batch_notices, "delay") as delay,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert run_bulk_void(run.pk) == BulkVoidResult(0, 0, 1)

    delay.assert_called_once_with(results_file.submission_batch_id)


# Who may


@pytest.mark.parametrize("loss", AUTHORITY_LOSSES)
def test_a_member_without_authority_starts_nothing(
    owned: tuple[Event, User], loss: str
) -> None:
    event, member = owned
    results_file = _stopped_partway(member, event, pairs(1))
    take_away(loss, event, member)

    with pytest.raises(MatchActionDenied):
        start(results_file, member)

    assert not BulkVoidRun.objects.exists()
    stored = ResultsFile.objects.get(pk=results_file.pk)
    assert stored.status == ResultsFileStatus.PENDING


@pytest.mark.parametrize("who", ["stranger", "moderator", "another organizer"])
def test_anyone_else_starts_nothing(owned: tuple[Event, User], who: str) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    actor: User
    if who == "stranger":
        actor = UserFactory.create()
    elif who == "moderator":
        actor = moderator()
    else:
        _other_event, actor = organizer_member()

    with pytest.raises(MatchActionDenied):
        start(results_file, actor)

    assert not BulkVoidRun.objects.exists()


def test_a_reason_is_required(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))

    with pytest.raises(ReasonRequired):
        start_results_file_void(results_file, actor=member, reason=" \n")

    assert not BulkVoidRun.objects.exists()


@pytest.mark.parametrize("loss", AUTHORITY_LOSSES)
def test_authority_lost_before_the_run_refuses_every_match(
    owned: tuple[Event, User], loss: str
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2))
    assert statuses(results_file) == [C, C]
    run = start(results_file, member)
    take_away(loss, event, member)

    assert run_bulk_void(run.pk) == BulkVoidResult(0, 0, 2)

    assert statuses(results_file) == [C, C]
    assert BulkVoidRun.objects.get(pk=run.pk).finished_at is not None


def test_a_club_that_withdrew_its_consent_does_not_keep_wrong_matches() -> None:
    """A void puts nothing under the Club's name, so, as in the single
    void, it does not need the Club's grant."""
    organizer = verified_organizer()
    club = ClubFactory.create()
    grant = ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    event: Event = EventFactory.create(organizer=organizer, club=club)
    member = member_of(event)
    results_file = uploaded(member, event, pairs(2))
    assert statuses(results_file) == [C, C]
    grant.delete()

    first, _second = matches_of(results_file)
    void_match(first, actor=member, reason=REASON, as_organizer=True)

    assert run_bulk_void(start(results_file, member).pk) == BulkVoidResult(1, 1, 0)


def test_authority_lost_partway_refuses_the_rest(
    owned: tuple[Event, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(3))
    run = start(results_file, member)
    monkeypatch.setattr(workflow, "monotonic", _clock_after(1))
    assert run_bulk_void(run.pk, deadline=1.0) is None
    monkeypatch.undo()
    take_away("membership removed", event, member)

    assert run_bulk_void(run.pk) == BulkVoidResult(1, 0, 2)
    assert statuses(results_file) == [V, C, C]


def _ending(days_ago: int) -> tuple[Event, User]:
    event: Event = EventFactory.create(
        organizer=verified_organizer(), end_date=PINNED_TODAY - timedelta(days=days_ago)
    )
    return event, member_of(event)


def test_a_closed_window_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    event, member = _ending(31)
    results_file = uploaded_before_the_window_closed(event, member, monkeypatch)
    pin_today(monkeypatch)

    with pytest.raises(ChangeWindowClosed):
        start(results_file, member)
    with pytest.raises(MatchActionDenied):
        start(results_file, UserFactory.create())

    assert not BulkVoidRun.objects.exists()


def test_a_window_that_closes_before_the_run_refuses_every_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event, member = _ending(30)
    results_file = uploaded_before_the_window_closed(event, member, monkeypatch)
    pin_today(monkeypatch)
    run = start(results_file, member)
    pin_today(monkeypatch, PINNED_TODAY + timedelta(days=1))

    assert run_bulk_void(run.pk) == BulkVoidResult(0, 0, 1)
    assert statuses(results_file) == [C]


def uploaded_before_the_window_closed(
    event: Event, member: User, monkeypatch: pytest.MonkeyPatch
) -> ResultsFile:
    pin_today(monkeypatch, event.end_date)
    return uploaded(member, event, pairs(1))


@pytest.mark.parametrize("settled", [False, True])
def test_a_refused_match_in_the_middle_leaves_its_neighbors_voided(
    owned: tuple[Event, User], settled: bool
) -> None:
    """The member plays the second match, which was disputed."""
    event, uploader = owned
    players = pairs(3)
    playing = member_of(event, players[2].account)
    results_file = uploaded(uploader, event, players)
    middle = matches_of(results_file)[1]
    dispute_match(middle, actor=players[3].account)
    if settled:
        resolve_dispute(middle, actor=uploader, outcome="confirmed", reason=REASON)

    result = run_bulk_void(start(results_file, playing).pk)

    assert result == BulkVoidResult(voided=2, skipped=0, refused=1)
    assert statuses(results_file) == [V, C if settled else D, V]


def test_a_member_voids_a_match_they_played_in(owned: tuple[Event, User]) -> None:
    event, uploader = owned
    players = pairs(1)
    playing = member_of(event, players[0].account)
    results_file = uploaded(uploader, event, players)

    assert run_bulk_void(start(results_file, playing).pk) == BulkVoidResult(1, 0, 0)


# The Organizer's trial


@pytest.mark.parametrize("ended", [False, True])
def test_a_trial_upload_loses_only_its_pending_matches(
    trial: tuple[Event, User], ended: bool
) -> None:
    event, member = trial
    results_file = uploaded(member, event, pairs(3))
    first, second, third = matches_of(results_file)
    assert statuses(results_file) == [P, P, P]
    confirm_by_players(first)
    confirm_by_players(third)
    dispute_match(third, actor=_players(third)[0].account)
    if ended:
        end_trial_for_test(event.organizer)

    result = run_bulk_void(start(results_file, member).pk)

    assert result == BulkVoidResult(voided=1, skipped=0, refused=2)
    assert statuses(results_file) == [C, V, D]
    [voided] = events_of(second, AuditAction.MATCH_VOID)
    assert voided.after == {"status": "voided", "rule": "organizer_void"}


def test_a_confirmed_match_of_an_organizer_back_in_its_trial_is_refused(
    owned: tuple[Event, User],
) -> None:
    from apps.matches.tests.void_dispute_builders import back_to_trial

    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    back_to_trial(event.organizer)

    assert run_bulk_void(start(results_file, member).pk) == BulkVoidResult(0, 0, 1)
    assert statuses(results_file) == [C]


# Races


def _before_the_lock(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], object]
) -> None:
    """Run ``change`` once, after ``void_match`` read the status and before
    it takes a lock."""
    original = workflow._check_reason

    def changed(settles: bool, reason: str) -> None:
        monkeypatch.setattr(workflow, "_check_reason", original)
        change()
        original(settles, reason)

    monkeypatch.setattr(workflow, "_check_reason", changed)


def test_a_match_disputed_meanwhile_is_tried_again_and_voided(
    owned: tuple[Event, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    [match] = matches_of(results_file)
    run = start(results_file, member)
    _before_the_lock(
        monkeypatch, lambda: dispute_match(match, actor=_players(match)[0].account)
    )

    assert run_bulk_void(run.pk) == BulkVoidResult(1, 0, 0)

    assert len(events_of(match, AuditAction.DISPUTE_OUTCOME)) == 1


def test_a_pending_trial_match_confirmed_meanwhile_is_refused(
    trial: tuple[Event, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    event, member = trial
    results_file = uploaded(member, event, pairs(1))
    [match] = matches_of(results_file)
    run = start(results_file, member)
    _before_the_lock(monkeypatch, lambda: confirm_by_players(match))

    assert run_bulk_void(run.pk) == BulkVoidResult(0, 0, 1)
    assert statuses(results_file) == [C]


def test_a_match_voided_meanwhile_counts_as_already_voided(
    owned: tuple[Event, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    [match] = matches_of(results_file)
    run = start(results_file, member)
    _before_the_lock(
        monkeypatch,
        lambda: void_match(match, actor=member, reason=REASON, as_organizer=True),
    )

    assert run_bulk_void(run.pk) == BulkVoidResult(0, 1, 0)
    assert BulkVoidRun.objects.get(pk=run.pk).notice_match_ids == []


def test_a_match_that_keeps_changing_is_refused_never_called_voided(
    owned: tuple[Event, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    run = start(results_file, member)
    void = mock.Mock(side_effect=MatchStateError)
    monkeypatch.setattr(workflow, "void_match", void)

    assert run_bulk_void(run.pk) == BulkVoidResult(0, 0, 1)
    assert void.call_count == 3


# Resuming and running again


def test_a_run_that_stopped_resumes_where_it_stopped(
    owned: tuple[Event, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(3))
    run = start(results_file, member)
    monkeypatch.setattr(workflow, "monotonic", _clock_after(2))
    assert run_bulk_void(run.pk, deadline=1.0) is None
    stored = BulkVoidRun.objects.get(pk=run.pk)
    ids = [match.pk for match in matches_of(results_file)]
    assert stored.notice_match_ids == ids[:2]
    monkeypatch.undo()

    assert run_bulk_void(run.pk) == BulkVoidResult(3, 0, 0)
    assert run_bulk_void(run.pk) == BulkVoidResult(3, 0, 0)

    assert BulkVoidRun.objects.get(pk=run.pk).notice_match_ids == ids
    for match in matches_of(results_file):
        assert len(events_of(match, AuditAction.MATCH_VOID)) == 1
    assert AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_VOID).count() == 1


def test_a_second_void_waits_for_the_first(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2))
    first = start(results_file, member)

    with pytest.raises(BulkVoidRunning):
        start(results_file, member_of(event))

    run_bulk_void(first.pk)
    again = start(results_file, member)
    assert run_bulk_void(again.pk) == BulkVoidResult(0, 2, 0)
    assert BulkVoidRun.objects.get(pk=again.pk).notice_match_ids == []


def test_a_moderators_unfinished_run_does_not_block_it(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2))
    moderators = start_submission_batch_void(
        results_file.submission_batch, actor=moderator(), reason=REASON
    )
    assert moderators.finished_at is None

    organizers = start(results_file, member)

    assert run_bulk_void(moderators.pk) == BulkVoidResult(2, 0, 0)
    assert run_bulk_void(organizers.pk) == BulkVoidResult(0, 2, 0)
    for run in (moderators, organizers):
        assert BulkVoidRun.objects.get(pk=run.pk).notice_match_ids == []


# Corrected versions


def _corrected(results_file: ResultsFile) -> list[int]:
    batch = results_file.submission_batch
    assert batch.event_id is not None
    return [match.pk for match in corrected_versions(batch.pk, batch.event_id)]


def test_the_version_that_corrected_a_match_keeps_counting_and_is_listed(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(4))
    once, twice, gone, _plain = matches_of(results_file)
    # Made out of order, so the list's order is the file's.
    newest = _correct(_correct(twice, member, 3), member, 2)
    replaced = _correct(once, member, 5)
    void_match(
        _correct(gone, member, 6), actor=member, reason=REASON, as_organizer=True
    )

    assert run_bulk_void(start(results_file, member).pk) == BulkVoidResult(1, 3, 0)

    assert _corrected(results_file) == [replaced.pk, newest.pk]
    assert Match.objects.get(pk=replaced.pk).status == C
    assert Match.objects.get(pk=newest.pk).status == C


def test_a_match_that_restored_a_disputed_void_is_listed(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    run_bulk_void(start(results_file, member).pk)
    [match] = matches_of(results_file)
    assert _corrected(results_file) == []
    dispute_void(match, actor=_players(match)[0].account)

    restored = restore_voided_match(match, actor=member, reason=REASON)

    assert _corrected(results_file) == [restored.pk]


def test_the_corrected_versions_need_one_query_per_level(
    owned: tuple[Event, User], django_assert_num_queries: Any
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(3))
    for match in matches_of(results_file):
        _correct(match, member, 5)
    batch = results_file.submission_batch
    assert batch.event_id is not None

    # The file's voided matches, their corrections, and nothing further.
    with django_assert_num_queries(3):
        found = corrected_versions(batch.pk, batch.event_id)

    assert len(found) == 3
