"""CSV results uploads (#71): store a Results File, process it, report each row.

An organizer uploads a CSV results file for one Event
(``create_results_file``). The request stores the file with a new
Submission Batch (the uploader and the Event) and one Audit Event, and
queues ``apps.matches.tasks.process_results_file`` after commit.

The task (``process_results_file``) reads the file only through
``apps.matches.csv_format.parse_results_csv``, looks up every player ID,
and records each good row with ``record_match()`` as the uploader, each
call in its own transaction, so ``record_match()`` checks the
uploader's permission, the batch, and duplicates on every row. Only the
good rows are recorded: there is no all-or-nothing mode yet (ADR 0036).
The upload applies the change window of
``permissions.organizer_change_refusal`` (#566) through
``change_window_closed`` (#585): it is refused more than
``ORGANIZER_CHANGE_WINDOW_DAYS`` days after the Event's end date, checked
at upload only, not again per row. It does not apply the trial rule.
Organizers are vetted, so a member may upload matches they played in
(the user's decision on #585), as in the single-match operations since
#596.
A row is refused when it was played more than ``MATCH_MAX_AGE_DAYS`` days
before the UTC day the file was uploaded (``too_old``, #594, ADR 0133),
not the day it is processed, so a retry never refuses a row that was in
time.
A batch row never confirms a pending match: an exact duplicate of one is
reported as a duplicate (ADR 0036), except that a player's unconfirmed
report steps aside for the row (#712, ADR 0148). Each row is recorded with
its match number and every row of the file with its teams and date, which
tell two matches from one sent twice (``apps.matches.repeats``).

The report (``ResultsFile.report``) holds one result per match row: the
row number, the sequence, the result (``recorded``, ``duplicate``, or
``failed``), the Match's OPEN Code when there is one the uploader may
know, and issues and warnings as columns, code, and fixed message. It
never holds a name, a player ID, or any other cell value. The raw file
is emptied once processing ends (done or failed), and the sweep
(``sweep_results_files``) fails a file still pending after
``PENDING_EXPIRY``, once no run can still hold it, and empties it.

Each row runs in its own transaction, in this lock order: the Results
File row (``FOR UPDATE``), then, inside ``record_match()``, the Event row
(``FOR KEY SHARE``) and the advisory locks. Under the file lock the row
stops the whole run when the file is no longer pending, looks for a
Match of this batch with the row's sequence in any status (a voided one
included), calls ``record_match()`` only when there is none, and stores
the row's result in the file's report, keyed by sequence. So results
survive a run that stops, and a rerun never records a row twice: a row
whose match exists is reported as recorded, or as ``voided``, with the
voided match's code, when it was voided (by the Event's Organizer, a
moderator, or a correction).

A moderator's bulk void of the batch (``void_submission_batch``), and the
void of the file by a member of its Event's Organizer
(``workflow.start_results_file_void``, #761), first fails a pending file
as ``voided`` (``fail_for_void``) under the same file lock, keeping the
row results stored so far, and only then voids the matches. A void of
every match of the uploader (``void_submitter_matches``) does the same for
each of the uploader's pending files first (``fail_for_submitter_void``).
A run in flight either committed a row before that (the void sees its
match) or sees the file failed at its next row and stops.

A failed file's stored row results describe the state when processing
stopped. A bulk void fails the file and then voids the rows' matches, so
those rows still read ``recorded``: the file's ``voided`` error is what
tells the uploader.

Before the first row, under the file lock, processing sets the batch's
``expected_size`` to the file's number of match rows (#206), once: a
rerun keeps the size an earlier run stored. So when the upload is larger
than ``UNUSUAL_SUBMISSION_BATCH_SIZE``, every recorded match gets a
signal-only ``large_batch`` flag from the first row; the matches still
count (ADR 0049). The lock order is the file row, then the batch row.

Processing is safe to run twice, even at once: runs take the file lock
row by row, and the final report is stored only while the file is still
pending.

The preview (``preview_results_file``, #760, ADR 0155) answers with the
report the upload would give now, and records nothing. It shares the
upload's code: the option and access checks, the parser, the player
lookups, the mapping of each outcome to a row result (``_row_result``), and
the held-match warning (``_warn_held``). In place of ``record_match`` it
runs the same model rules (``draft_match``) and the same duplicate decision
(``check_file_row``) on each row, against what is stored and what the rows
before it would add (``repeats.DayLedger``). It runs in a read-only
transaction, takes no lock, and stores no file, so its answer may be stale
by the time the file is uploaded.

Nothing here reads payment status (CLAUDE.md, hard rule 7). Nothing is
logged but row ids and error classes: the file holds names and IDs.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, timedelta
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Any, ClassVar, Final

from django.db import transaction
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.events.models import Event
from apps.matches.csv_format import (
    MATCH_NUMBER_COLUMN,
    UNKNOWN_PLAYER_MESSAGE,
    CsvFileError,
    CsvIssue,
    CsvMatch,
    CsvPlayer,
    CsvRowError,
    match_issue_columns,
    name_column,
    parse_results_csv,
)
from apps.matches.models import (
    FlagReason,
    GameTarget,
    Match,
    MatchParticipant,
    MatchStatus,
    ResultsFile,
    ResultsFileStatus,
    SubmissionBatch,
    WinBy,
)
from apps.matches.notices import schedule_batch_notices
from apps.matches.permissions import (
    MatchPermissionDenied,
    MatchSubmission,
    can_create_match,
    can_manage_events,
    change_window_closed,
)
from apps.matches.read_only import read_only
from apps.matches.repeats import (
    Claim,
    DayLedger,
    FileRow,
    LineupDay,
    RepeatHint,
    restated_flags,
)
from apps.matches.services import (
    BATCH_REFUSED,
    DuplicateMatchError,
    KnownFacts,
    MatchValidationError,
    check_file_row,
    draft_match,
    earliest_played_on,
    event_counts_at_once,
    match_fingerprint,
    share_lock_event,
)
from apps.matches.services import (
    record_match as record_match,  # Patched by tests.
)
from apps.matches.start_time import offset_minutes
from apps.matches.workflow import held_condition, settle_restated
from apps.players.models import Player
from config.unicode_text import nfkc

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)

# The largest file the upload accepts, in bytes, and the most match rows.
MAX_FILE_BYTES: Final = 1_048_576
MAX_ROWS: Final = 1000
# A file still pending this long after upload fails as ``expired``.
PENDING_EXPIRY: Final = timedelta(days=3)
# A pending file queued this long ago is queued again by the sweep. Longer
# than the task's hard time limit, so a run that started when it was
# queued has ended. A run that waited in the queue first can still overlap
# a copy queued again; that is safe (see the module docstring).
REQUEUE_AFTER: Final = timedelta(minutes=35)

FILE_TOO_LARGE: Final = "The file is too large."
# The change window's refusal (#566, #585). The API answers it with the
# same text for the Organizer match operations and for the upload.
WINDOW_MESSAGE: Final = (
    "The Event ended more than 30 days ago, so its matches cannot change."
)

EXPIRED: Final = "expired"
VOIDED: Final = "voided"

VOIDED_MESSAGE: Final = "This row's match was voided."
MATCH_NUMBER_USED: Final = "match_number_used"
MATCH_NUMBER_USED_MESSAGE: Final = (
    "This matchNumber belongs to another match of these teams on this date. "
    "To change that match, correct it on OPEN. If this is another match, "
    "give it a new number."
)
_DUPLICATE_HINTS: Final[dict[RepeatHint, str]] = {
    RepeatHint.ADD_NUMBERS: (
        "If these teams played more than one match with these scores, give "
        "each its own matchNumber and upload the file again."
    ),
    RepeatHint.LIST_ALL: (
        "If this is another match, upload a file that lists every match of "
        "these teams with these scores, each with its own matchNumber."
    ),
}

NAME_MISMATCH_MESSAGE: Final = "This name does not match the player's display name."
POSSIBLE_DUPLICATE_MESSAGE: Final = (
    "This match may repeat an earlier match. It is held for review."
)

# What publishing a task raises when the broker cannot take it: kombu's
# connection error, or a socket error (ConnectionError is one).
_BROKER_ERRORS = (OperationalError, OSError)


class ChangeWindowClosed(Exception):
    """An upload for an Event that ended more than
    ``ORGANIZER_CHANGE_WINDOW_DAYS`` days ago (UTC) (#585). Fixed text."""

    message: ClassVar[str] = WINDOW_MESSAGE

    def __init__(self) -> None:
        super().__init__(self.message)


class ResultRow(StrEnum):
    """The values of ``RowResult.result``."""

    RECORDED = "recorded"
    DUPLICATE = "duplicate"
    FAILED = "failed"


class ResultsFileFailed(Exception):
    """Processing a Results File failed in a worker.

    Fixed text: only the Results File's row id and the error's class, never
    the original error's text, which could quote the file.
    """

    def __init__(self, results_file_id: int, error_class: str) -> None:
        super().__init__(
            f"Processing results file {results_file_id} failed ({error_class})."
        )


@dataclass(frozen=True)
class ReportIssue:
    """One issue or warning on a row: columns, code, fixed message."""

    columns: list[str]
    code: str
    message: str


@dataclass(frozen=True)
class RowResult:
    """One match row's result, as stored in ``ResultsFile.report``."""

    row: int
    sequence: int
    result: ResultRow
    match: str | None = None
    issues: list[ReportIssue] = field(default_factory=list)
    warnings: list[ReportIssue] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        values = asdict(self)
        values["result"] = self.result.value
        return values


def _issue(issue: CsvIssue) -> ReportIssue:
    return ReportIssue(list(issue.columns), issue.code, issue.message)


# Store


def _enqueue(results_file_id: int) -> None:
    """Queue processing. A broker error is logged by id and class only; the
    sweep queues the file again."""
    from apps.matches.tasks import process_results_file

    try:
        process_results_file.delay(results_file_id)
    except _BROKER_ERRORS as exc:
        logger.error(
            "Could not queue results file %s (%s).",
            results_file_id,
            type(exc).__name__,
        )


def _new_file(
    *,
    event: Event,
    content: bytes,
    game_target: int,
    win_by: int,
    score_cap: int | None,
    location: str,
) -> ResultsFile:
    """The unsaved Results File of an upload or a preview, once its size and
    its options pass. Raises ``ValueError``, ``MatchPermissionDenied`` for an
    unsaved Event, and Django's ``ValidationError``, as
    ``create_results_file`` says."""
    if len(content) > MAX_FILE_BYTES:
        raise ValueError(FILE_TOO_LARGE)
    if event.pk is None:
        raise MatchPermissionDenied
    results_file = ResultsFile(
        content=content,
        game_target=game_target,
        win_by=win_by,
        score_cap=score_cap,
        location=location,
    )
    results_file.full_clean(exclude=["public_code", "submission_batch"])
    return results_file


def _check_may_upload(account: "_User", event_id: int) -> str:
    """The stored Event's OPEN Code, when ``account`` may upload a results
    file for it now. Raises ``MatchPermissionDenied``, then
    ``ChangeWindowClosed``."""
    stored = (
        Event.objects.filter(pk=event_id)
        .values_list("organizer_id", "public_code")
        .first()
    )
    if stored is None or not can_manage_events(account, stored[0]):
        raise MatchPermissionDenied
    if change_window_closed(event_id):
        raise ChangeWindowClosed
    code: str = stored[1]
    return code


def create_results_file(
    *,
    account: "_User",
    event: Event,
    content: bytes,
    game_target: int,
    location: str,
    win_by: int = WinBy.TWO,
    score_cap: int | None = None,
) -> ResultsFile:
    """Store an uploaded results file for ``event`` and queue its processing.

    Raises ``ValueError`` (fixed text) when the file is larger than
    ``MAX_FILE_BYTES``, Django's ``ValidationError`` for a game target,
    win-by, score cap, or location the model refuses,
    and ``MatchPermissionDenied`` when ``account`` may not manage the
    Event's Organizer's Events (``can_manage_events``), checked under the
    Event row's ``FOR KEY SHARE`` lock, so an Event delete or organizer
    change waits for this upload (ADR 0035). Then, under the same lock,
    ``ChangeWindowClosed`` when the Event ended more than
    ``ORGANIZER_CHANGE_WINDOW_DAYS`` days ago in UTC
    (``permissions.change_window_closed``, #585), during the Organizer's
    trial too; only a member learns that, so the dates leak to no one
    else. The trial rule of ``organizer_change_refusal`` does not apply:
    an upload during the trial records trial matches (#371). Nothing is
    written in any of these cases.

    In one transaction it creates the Submission Batch (submitter the
    Account, the Event, no Club), the Results File, and one
    ``results_file.create`` Audit Event, whose values are the Event's
    OPEN Code, the game target, the win-by, and the score cap, never the
    file or the location. The
    task is queued after commit with the row id only.
    """
    results_file = _new_file(
        event=event,
        content=content,
        game_target=game_target,
        win_by=win_by,
        score_cap=score_cap,
        location=location,
    )
    with transaction.atomic():
        share_lock_event(event.pk)
        event_code = _check_may_upload(account, event.pk)
        batch = SubmissionBatch.objects.create(
            submitted_by_user=account, event_id=event.pk
        )
        results_file.submission_batch = batch
        results_file.save()
        record_event(
            action=AuditAction.RESULTS_FILE_CREATE,
            target=results_file,
            actor=account,
            before=None,
            after={
                "event": event_code,
                "game_target": int(results_file.game_target),
                "win_by": int(results_file.win_by),
                "score_cap": results_file.score_cap,
            },
        )
        # Not robust: a robust callback would swallow any other error and
        # log its text.
        transaction.on_commit(partial(_enqueue, results_file.pk))
    return results_file


# Process


def _read_rows(
    results_file: ResultsFile,
) -> tuple[tuple[CsvMatch | CsvRowError, ...], str]:
    """The file's match rows, or none and the code of what is wrong with the
    file as a whole."""
    try:
        parsed = parse_results_csv(
            bytes(results_file.content),
            game_target=GameTarget(results_file.game_target),
            win_by=WinBy(results_file.win_by),
            score_cap=results_file.score_cap,
            max_rows=MAX_ROWS,
        )
    except CsvFileError as error:
        return (), error.code
    return parsed.rows, ""


def _name_key(name: str) -> str:
    """A name compared without regard to case, width, or spacing. A name too
    long to be a display name is not normalized (``nfkc``)."""
    return " ".join(nfkc(" ".join(name.split())).split()).casefold()


def _players(rows: Sequence[CsvMatch | CsvRowError]) -> dict[str, Player]:
    """Every Player the rows name, by OPEN Code, in one query.

    A Player whose Account is inactive is left out, so it counts as
    unknown, as the API's player lookup treats it.
    """
    codes = {
        player.code
        for row in rows
        if isinstance(row, CsvMatch)
        for player in (*row.team_a, *row.team_b)
    }
    return {
        player.public_code: player
        for player in Player.objects.filter(
            public_code__in=codes, account__is_active=True
        )
    }


def _recorded(
    row: CsvMatch, code: str | None, warnings: list[ReportIssue]
) -> RowResult:
    """``code`` is the recorded match's, or None in a preview."""
    return RowResult(
        row.row, row.sequence, ResultRow.RECORDED, match=code, warnings=warnings
    )


def _unparsed(row: CsvRowError) -> RowResult:
    return RowResult(
        row.row,
        row.sequence,
        ResultRow.FAILED,
        issues=[_issue(issue) for issue in row.issues],
    )


def _mark_held(report: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Warn on every recorded row whose match is confirmed but held.

    Takes and returns stored row results (``RowResult.as_json()``). Read
    when processing ends, by the hold rule ``counted()`` applies, so both
    matches of a held pair are warned about and a match whose hold was
    lifted (the other match voided, or the flag resolved) is not. Any
    earlier ``possible_duplicate`` warning is replaced, so it applies once.
    """
    codes = [
        stored["match"]
        for stored in report
        if stored.get("result") == ResultRow.RECORDED and stored.get("match")
    ]
    # Held whatever its status, as the API's ``held`` (``held_condition``). A
    # pending trial row (#371) is held too, though it does not count yet
    # either way.
    held = set(
        Match.objects.filter(public_code__in=codes)
        .filter(held_condition())
        .values_list("public_code", flat=True)
    )
    return _warn_held(report, lambda stored: stored.get("match") in held)


def _warn_held(
    report: list[dict[str, Any]], is_held: Callable[[dict[str, Any]], bool]
) -> list[dict[str, Any]]:
    """``report`` with a ``possible_duplicate`` warning, last, on every
    recorded row that ``is_held``, and on no other row."""
    code = FlagReason.POSSIBLE_DUPLICATE.value
    warning = asdict(ReportIssue([], code, POSSIBLE_DUPLICATE_MESSAGE))
    marked: list[dict[str, Any]] = []
    for stored in report:
        warnings = [w for w in stored.get("warnings", []) if w.get("code") != code]
        if stored.get("result") == ResultRow.RECORDED and is_held(stored):
            warnings.append(warning)
        marked.append({**stored, "warnings": warnings})
    return marked


def _name_warnings(row: CsvMatch, display_names: dict[str, str]) -> list[ReportIssue]:
    """A ``name_mismatch`` warning for each non-blank name that differs from
    the display name of the player its ID names (by OPEN Code)."""
    return [
        ReportIssue([name_column(player)], "name_mismatch", NAME_MISMATCH_MESSAGE)
        for player in (*row.team_a, *row.team_b)
        if player.name
        and player.code in display_names
        and _name_key(player.name) != _name_key(display_names[player.code])
    ]


def _duplicate_issue(error: DuplicateMatchError) -> ReportIssue:
    """Why a row is a duplicate, and what to change when it is not one
    (#712)."""
    if error.hint == RepeatHint.NUMBER_USED:
        return ReportIssue(
            [MATCH_NUMBER_COLUMN], MATCH_NUMBER_USED, MATCH_NUMBER_USED_MESSAGE
        )
    message = error.message
    if error.hint is not None:
        message = f"{message} {_DUPLICATE_HINTS[error.hint]}"
    return ReportIssue([], error.kind.value, message)


def _day_key(row: CsvMatch, players: dict[str, Player]) -> LineupDay:
    """The row's two teams, in either order, and its date."""
    teams = (row.team_a, row.team_b)
    return (
        frozenset(
            frozenset(players[member.code].pk for member in team) for team in teams
        ),
        row.played_on,
    )


def _file_rows(
    rows: Sequence[CsvMatch | CsvRowError], players: dict[str, Player]
) -> dict[LineupDay, list[FileRow]]:
    """The file's matches by their teams and date, which say how often it
    lists two teams on one day (#712). A row that failed to parse, or that
    names an unknown player, lists nothing: no match comes of it."""
    listed: dict[LineupDay, list[FileRow]] = {}
    for row in rows:
        if not isinstance(row, CsvMatch) or any(
            member.code not in players for member in (*row.team_a, *row.team_b)
        ):
            continue
        fingerprint = match_fingerprint(
            [players[member.code].pk for member in row.team_a],
            [players[member.code].pk for member in row.team_b],
            row.played_on,
            row.games,
        )
        listed.setdefault(_day_key(row, players), []).append(
            FileRow(row.match_number, fingerprint)
        )
    return listed


def _row_result(
    row: CsvMatch,
    players: dict[str, Player],
    file_rows: Mapping[LineupDay, Sequence[FileRow]],
    *,
    record: Callable[..., str | None],
    settle: Callable[[DuplicateMatchError], None],
) -> RowResult:
    """The result of one parsed row, for the upload and for the preview.

    ``record`` takes the row's match as ``record_match``'s keyword
    arguments, with ``file_rows``, the file's matches with its teams and
    date (this row's included, #712). It returns the new match's OPEN Code
    (None in a preview) or raises what ``record_match`` raises. ``settle``
    then ends the holds a duplicate answers."""
    members = (*row.team_a, *row.team_b)
    unknown = [player for player in members if player.code not in players]
    if unknown:
        return RowResult(
            row.row,
            row.sequence,
            ResultRow.FAILED,
            issues=[
                ReportIssue([player.column], "unknown_player", UNKNOWN_PLAYER_MESSAGE)
                for player in unknown
            ],
        )
    warnings = _name_warnings(
        row, {member.code: players[member.code].display_name for member in members}
    )

    def team(members: tuple[CsvPlayer, ...]) -> list[Player]:
        return [players[member.code] for member in members]

    def failed(issues: list[ReportIssue]) -> RowResult:
        return RowResult(
            row.row, row.sequence, ResultRow.FAILED, issues=issues, warnings=warnings
        )

    try:
        code = record(
            format=row.format,
            team_a=team(row.team_a),
            team_b=team(row.team_b),
            games=row.games,
            played_on=row.played_on,
            played_at=row.played_at,
            played_at_utc_offset=(
                offset_minutes(row.played_at) if row.played_at is not None else None
            ),
            best_of=row.best_of,
            game_target=row.game_target,
            scoring_type=row.scoring_type,
            win_by=row.win_by,
            score_cap=row.score_cap,
            event_label=row.event_label,
            sequence=row.sequence,
            match_number=row.match_number,
            file_rows=file_rows.get(_day_key(row, players), ()),
        )
    except DuplicateMatchError as error:
        settle(error)
        return RowResult(
            row.row,
            row.sequence,
            ResultRow.DUPLICATE,
            match=error.existing_code,
            issues=[_duplicate_issue(error)],
            warnings=warnings,
        )
    except MatchValidationError as error:
        return failed(
            [
                ReportIssue(
                    list(match_issue_columns(issue, row)), issue.code, issue.message
                )
                for issue in error.issues
            ]
        )
    except MatchPermissionDenied as error:
        return failed([ReportIssue([], "forbidden", error.message)])
    except ValueError as error:
        if str(error) != BATCH_REFUSED:
            raise
        return failed([ReportIssue([], "forbidden", MatchPermissionDenied.message)])
    return _recorded(row, code, warnings)


def _record_row(
    row: CsvMatch,
    players: dict[str, Player],
    *,
    location: str,
    batch: SubmissionBatch,
    uploader: "_User | None",
    event: Event | None,
    received_on: date,
    file_rows: Mapping[LineupDay, Sequence[FileRow]],
) -> RowResult:
    """Record one parsed row, or say why not. Call it under the file lock,
    with no match of this batch at the row's sequence. ``received_on`` is
    the UTC day the file was uploaded (#594). ``file_rows`` are the file's
    matches by their teams and date, this row's included (#712).

    A duplicate that answers a hold ends it here, in the transaction that
    stores the row's result (``settle_restated``): ``record_match`` rolled
    back its own savepoint, with the locks it took, and the file lock comes
    before the lineup lock either way."""

    def record(**match: Any) -> str:
        recorded = record_match(
            **match,
            submitted_by_user=uploader,
            event=event,
            location=location,
            submission_batch=batch,
            received_on=received_on,
        )
        code: str = recorded.match.public_code
        return code

    return _row_result(row, players, file_rows, record=record, settle=settle_restated)


def _finish(
    results_file_id: int,
    *,
    report: list[RowResult] | None,
    error_code: str = "",
) -> int | None:
    """End processing, once, while the file is still pending.

    Returns the file's Submission Batch id when this call ended it, else
    None.

    Sets the status (failed when ``error_code`` is set, else done), empties
    the file, and stores ``report``, or keeps the row results already
    stored when ``report`` is None. Either way the held-match warning is
    applied to the stored rows (``_mark_held``). The stored rows describe
    the state at this moment: nothing updates them afterward.

    Unless a bulk void stopped the file (``VOIDED``), it schedules the
    batch's recorded match notices after commit (``schedule_batch_notices``,
    #208): one email per player for the whole upload. It runs once per
    file, since only the call that finds the file pending gets this far.
    A bulk void schedules them itself, once it has voided the matches.
    """
    with transaction.atomic():
        results_file = (
            ResultsFile.objects.select_for_update()
            .defer("content")
            .filter(pk=results_file_id)
            .first()
        )
        if results_file is None or results_file.status != ResultsFileStatus.PENDING:
            return None
        if report is not None:
            results_file.report = [result.as_json() for result in report]
        results_file.report = _mark_held(results_file.report)
        results_file.status = (
            ResultsFileStatus.FAILED if error_code else ResultsFileStatus.DONE
        )
        results_file.error_code = error_code
        results_file.content = b""
        results_file.processed_at = timezone.now()
        results_file.save(
            update_fields=["report", "status", "error_code", "content", "processed_at"]
        )
        if error_code != VOIDED:
            schedule_batch_notices(results_file.submission_batch_id)
        return results_file.submission_batch_id


def fail_for_void(batch_id: int) -> list[int]:
    """Fail the batch's Results File as ``voided``, if it is still pending.

    ``apps.matches.workflow.void_submission_batch`` calls it, in its own
    transaction, and ``start_results_file_void`` (#761) in the one that
    stores its run, before any match is read or voided, so no run records
    a row of the file afterward. The row results stored so far are kept as
    they are: the void then voids their matches, so they still read
    ``recorded``, and the file's ``voided`` error tells the uploader.

    Returns the batch ids of the files it failed (``[batch_id]`` or
    none), whose recorded match notices the bulk void sends afterward.
    """
    results_file_id = (
        ResultsFile.objects.filter(submission_batch_id=batch_id)
        .values_list("pk", flat=True)
        .first()
    )
    if results_file_id is None:
        return []
    ended = _finish(results_file_id, report=None, error_code=VOIDED)
    return [] if ended is None else [ended]


def fail_for_submitter_void(
    *, user_id: int | None = None, application_id: int | None = None
) -> list[int]:
    """Fail every pending Results File of a submitter as ``voided``.

    ``apps.matches.workflow.void_submitter_matches`` calls it before it
    reads or voids any match. Each file is failed in its own short
    transaction, under its row lock (``_finish``), keeping its stored row
    results, so no run of it records a row afterward. Returns the batch
    ids of the files it failed, as ``fail_for_void`` does.
    """
    files = ResultsFile.objects.filter(status=ResultsFileStatus.PENDING)
    if user_id is not None:
        files = files.filter(submission_batch__submitted_by_user_id=user_id)
    elif application_id is not None:
        files = files.filter(
            submission_batch__submitted_by_application_id=application_id
        )
    else:
        return []
    failed = []
    for results_file_id in files.values_list("pk", flat=True):
        ended = _finish(results_file_id, report=None, error_code=VOIDED)
        if ended is not None:
            failed.append(ended)
    return failed


def _existing_result(row: CsvMatch, match: Match) -> RowResult:
    """The result of a row whose match this batch already holds.

    Its name warnings are worked out again from the match's own players,
    whatever their Accounts' state now, against their current display
    names. So the result matches the one the row got when it was recorded
    unless a player's display name changed in between, which changes the
    warning.
    """
    display_names = dict(
        MatchParticipant.objects.filter(match_id=match.pk).values_list(
            "player__public_code", "player__display_name"
        )
    )
    warnings = _name_warnings(row, display_names)
    if match.status == MatchStatus.VOIDED:
        return RowResult(
            row.row,
            row.sequence,
            ResultRow.FAILED,
            match=match.public_code,
            issues=[ReportIssue([], VOIDED, VOIDED_MESSAGE)],
            warnings=warnings,
        )
    return _recorded(row, match.public_code, warnings)


def _store(results_file: ResultsFile, result: RowResult) -> None:
    """Put ``result`` in the file's stored report, in place of any result
    with the same sequence."""
    report = [
        stored
        for stored in results_file.report
        if stored.get("sequence") != result.sequence
    ]
    report.append(result.as_json())
    report.sort(key=lambda stored: int(stored["sequence"]))
    results_file.report = report
    results_file.save(update_fields=["report"])


def _process_row(
    results_file_id: int,
    row: CsvMatch | CsvRowError,
    players: dict[str, Player],
    *,
    batch: SubmissionBatch,
    location: str,
    file_rows: Mapping[LineupDay, Sequence[FileRow]],
) -> RowResult | None:
    """Process one row under the file's lock and store its result.

    Returns None, writing nothing, when the file is no longer pending: the
    run stops.
    """
    with transaction.atomic():
        results_file = (
            ResultsFile.objects.select_for_update()
            .defer("content")
            .filter(pk=results_file_id)
            .first()
        )
        if results_file is None or results_file.status != ResultsFileStatus.PENDING:
            return None
        if isinstance(row, CsvRowError):
            result = _unparsed(row)
        else:
            existing = (
                Match.objects.filter(
                    submission_batch_id=batch.pk, sequence=row.sequence
                )
                .order_by("pk")
                .first()
            )
            if existing is not None:
                result = _existing_result(row, existing)
            else:
                result = _record_row(
                    row,
                    players,
                    location=location,
                    batch=batch,
                    uploader=batch.submitted_by_user,
                    event=batch.event,
                    received_on=results_file.created_at.astimezone(UTC).date(),
                    file_rows=file_rows,
                )
        _store(results_file, result)
    return result


def _expect(results_file_id: int, batch: SubmissionBatch, size: int) -> bool:
    """Store the file's number of match rows as the batch's expected size.

    Runs before any row, under the file's lock and then the batch's row
    lock (inside ``set_expected_size``), so the large batch rule flags
    every match from the first row (#206). A size an earlier run stored
    stays: a rerun never changes it. Returns False, writing nothing, when
    the file is no longer pending: the run stops.
    """
    with transaction.atomic():
        pending = (
            ResultsFile.objects.select_for_update()
            .filter(pk=results_file_id, status=ResultsFileStatus.PENDING)
            .values_list("pk", flat=True)
        )
        if not pending:
            return False
        stored = (
            SubmissionBatch.objects.filter(pk=batch.pk)
            .values_list("expected_size", flat=True)
            .first()
        )
        if stored is None:
            batch.set_expected_size(size)
    return True


def process_results_file(results_file_id: int) -> None:
    """Read a pending Results File, record its good rows, store the report.

    Does nothing for a missing file or one no longer pending. A file the
    parser cannot read fails with the parser's code, and one with more
    than ``MAX_ROWS`` match rows fails with ``too_many_rows``, before any
    row is recorded. Then, before the first row, the batch's
    ``expected_size`` is set to the number of match rows, once (#206).
    Each row runs in its own transaction (see the module docstring):
    never call this inside an outer ``transaction.atomic()``,
    since ``record_match()``'s advisory locks last until the outermost
    transaction ends. The run stops at the first row that finds the file
    no longer pending. Any other error propagates and leaves the file
    pending, with the row results stored so far, for the sweep to queue
    again.
    """
    results_file = (
        ResultsFile.objects.select_related(
            "submission_batch__event", "submission_batch__submitted_by_user"
        )
        .filter(pk=results_file_id)
        .first()
    )
    if results_file is None or results_file.status != ResultsFileStatus.PENDING:
        return
    batch = results_file.submission_batch
    rows, error_code = _read_rows(results_file)
    if error_code:
        _finish(results_file_id, report=[], error_code=error_code)
        return
    if rows and not _expect(results_file_id, batch, len(rows)):
        return
    players = _players(rows)
    file_rows = _file_rows(rows, players)
    report: list[RowResult] = []
    for row in rows:
        result = _process_row(
            results_file_id,
            row,
            players,
            batch=batch,
            location=results_file.location,
            file_rows=file_rows,
        )
        if result is None:
            return
        report.append(result)
    _finish(results_file_id, report=report)


# Preview


@dataclass(frozen=True)
class ResultsPreview:
    """What an upload would report now: the error of a file that would fail
    as a whole (else empty), and the row results, in the form of
    ``ResultsFile.report``."""

    error_code: str
    report: list[dict[str, Any]]


# The Submission Batch the rows of a previewed file share. A made-up row id:
# no stored match has it.
_PREVIEW_BATCH_ID: Final = -1


def preview_results_file(
    *,
    account: "_User",
    event: Event,
    content: bytes,
    game_target: int,
    location: str,
    win_by: int = WinBy.TWO,
    score_cap: int | None = None,
) -> ResultsPreview:
    """The report ``create_results_file`` and its processing would give for
    this file now, recording nothing (#760, ADR 0155).

    Raises what ``create_results_file`` raises, in its order. A row that
    would be recorded names no match, and a duplicate of a match that an
    earlier row would add names no code, since those matches do not exist.
    Everything else in the report is the same.

    Everything it reads is read in one read-only transaction that is rolled
    back (``read_only``), with no lock, so the answer is advisory: what is
    stored can change before the upload.
    """
    results_file = _new_file(
        event=event,
        content=content,
        game_target=game_target,
        win_by=win_by,
        score_cap=score_cap,
        location=location,
    )
    with read_only():
        _check_may_upload(account, event.pk)
        rows, error_code = _read_rows(results_file)
        report = _preview_rows(rows, account, event, results_file.location)
    return ResultsPreview(error_code, report)


def _preview_rows(
    rows: Sequence[CsvMatch | CsvRowError],
    account: "_User",
    event: Event,
    location: str,
) -> list[dict[str, Any]]:
    """Each row's result, in file order. What ``record_match`` reads again
    for every row, and that is the same for all of them, is read once."""
    if not rows:
        return []
    players = _players(rows)
    file_rows = _file_rows(rows, players)
    ledger = DayLedger.load(file_rows)
    permitted = can_create_match(account, MatchSubmission(event, None, frozenset()))
    counts_at_once = event_counts_at_once(event.pk)
    # Nothing is locked, so the Event may be gone since the checks. Read
    # after everything else that reads it.
    stored = (
        Event.objects.filter(pk=event.pk)
        .values_list("start_date", "end_date", "kind")
        .first()
    )
    if stored is None:
        raise MatchPermissionDenied
    start_date, end_date, kind = stored
    known = KnownFacts(
        event_dates=(start_date, end_date),
        event_kind=kind,
        divisions={player.pk: player.gender_division for player in players.values()},
    )
    earliest = earliest_played_on(timezone.now().astimezone(UTC).date())

    def check(*, file_rows: Sequence[FileRow], **match: Any) -> None:
        """What ``record_match`` would do with a row, in its order."""
        if not permitted:
            raise MatchPermissionDenied
        draft = draft_match(
            **match,
            submitted_by_user=account,
            event=event,
            location=location,
            earliest=earliest,
            known=known,
        )
        new = draft.match
        new.submission_batch_id = _PREVIEW_BATCH_ID
        claim = Claim(
            match=new,
            keys_a=draft.keys_a,
            keys_b=draft.keys_b,
            acting=account.pk,
            counts_at_once=counts_at_once,
            file_rows=tuple(file_rows),
            ledger=ledger,
        )
        plan = check_file_row(draft, claim)
        new.repeat = plan.repeat
        new.status = MatchStatus.CONFIRMED if counts_at_once else MatchStatus.PENDING
        new.organizer_trial = not counts_at_once
        ledger.add(claim, plan.holds)

    def settle(error: DuplicateMatchError) -> None:
        if error.restated is not None:
            ledger.settle(error.restated, restated_flags(error.restated))

    report = [
        _unparsed(row)
        if isinstance(row, CsvRowError)
        else _row_result(row, players, file_rows, record=check, settle=settle)
        for row in rows
    ]
    held = {match.sequence for match in ledger.held()}
    return _warn_held(
        [result.as_json() for result in report],
        lambda stored: stored["sequence"] in held,
    )


def sweep_results_files() -> int:
    """Fail stale pending files and queue lost ones again.

    A file still pending ``PENDING_EXPIRY`` after upload, and last queued
    more than ``REQUEUE_AFTER`` ago (so no run can still be going), fails
    as ``expired`` and is emptied, keeping the row results already
    stored. A pending file last queued more than
    ``REQUEUE_AFTER`` ago is queued again after commit, and its queue time
    is set, so later sweeps skip it for ``REQUEUE_AFTER``.
    Returns how many files were queued.
    """
    now = timezone.now()
    for results_file_id in ResultsFile.objects.filter(
        status=ResultsFileStatus.PENDING,
        created_at__lt=now - PENDING_EXPIRY,
        queued_at__lt=now - REQUEUE_AFTER,
    ).values_list("pk", flat=True):
        _finish(results_file_id, report=None, error_code=EXPIRED)
    queued = 0
    stale = ResultsFile.objects.filter(
        status=ResultsFileStatus.PENDING, queued_at__lt=now - REQUEUE_AFTER
    )
    for results_file_id in stale.values_list("pk", flat=True):
        with transaction.atomic():
            if stale.filter(pk=results_file_id).update(queued_at=now):
                transaction.on_commit(partial(_enqueue, results_file_id))
                queued += 1
    return queued
