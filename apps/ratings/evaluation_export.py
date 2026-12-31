"""The private export for the evaluation of the ratings (#789, #862, ADR 0157).

``openpickleball/evaluation`` checks how well OPEN's ratings predict real
matches, on a file of every match that counts. ``docs/privacy/
evaluation-export-review.md`` says what the file may hold, and why, and its
answers are binding: nothing may be added here without changing them and
the published Privacy Policy first. METHOD.md of that repository, section
2, says what each column means.

A scoring export also has ``estimates.csv``: what players said of their own
rating at sign-up. It is a file of its own because an estimate belongs to a
player, not to a match. A count and a lock never read an estimate.

The files are identifiable personal data. They hold OPEN Codes, real dates,
and who submitted each match. The codes of players and matches are the same
in every export. A submitter's can change once: an Account that played in no
match loses its Player when it is deleted, and an under-13 removal takes
the code away, so their submissions then have an ``S-`` code.

Only the maintainer runs it, on their own machine
(``docs/runbooks/evaluation-export.md``). It is not the volunteers'
Engine Dataset (``engine_dataset``), which is de-identified.

What it leaves out on purpose: the time of play, a doubles category (it
shows gender divisions), which player confirmed, and every match of a
player a moderator removed for being under 13. It reads no encrypted field.

``export_evaluation_data`` records one Audit Event, then writes the files
to a new directory. Nothing here logs.
"""

import csv
import datetime
import hashlib
import hmac
import io
import os
import re
import secrets
from calendar import monthrange
from collections.abc import Callable, Collection, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import Prefetch
from django.db.models.functions import Coalesce

from apps.accounts.deleted import is_deleted_email
from apps.accounts.locks import hold_active_account
from apps.accounts.models import Agreement, AgreementAcceptance
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.matches.models import (
    ConfirmationDecision,
    Match,
    MatchFormat,
    MatchParticipant,
    ScoringType,
    Team,
)
from apps.players.estimate import format_estimated_rating
from apps.players.models import Player
from apps.ratings.engine_adapter import in_order_of_play
from apps.ratings.engine_dataset import _create_private, _underage_accounts
from apps.ratings.evaluation_chains import (
    ChainCounts,
    Window,
    count_window_chains,
    window_counts_json,
)

# The first published Privacy Policy version with the section on checking
# how well ratings predict matches. A new field that the policy does not
# name raises it, and only to a version that is published (answers 1 A and
# 9 A of the review). It does not say that an export may run:
# docs/runbooks/evaluation-export.md does.
MIN_PRIVACY_VERSION = 29
# The first version that says the files of a scoring export hold players'
# estimated ratings.
MIN_SCORE_PRIVACY_VERSION = 32
# The last possible day of deletion, in calendar months after the export.
KEEP_MONTHS = 18
MATCHES_FILE = "matches.csv"
COUNTS_FILE = "window_counts.json"
ESTIMATES_FILE = "estimates.csv"
# The daily expiry job's runs that a scoring export names.
EXPIRY_RUNS_PERIOD = datetime.timedelta(hours=48)
SCORE_FROM = datetime.time(12)  # UTC

_KEY = re.compile("[0-9a-fA-F]{64}")


class Purpose(StrEnum):
    """What an export is for: the weekly count, a lock, or scoring."""

    COUNT = "count"
    LOCK = "lock"
    SCORE = "score"


@dataclass(frozen=True)
class EvaluationRow:
    """One row of ``matches.csv``: these columns, in this order, and no
    others."""

    match_id: str
    played_on: str
    played_at: str
    sequence: int
    rating_format: str
    match_type: str
    event: str
    club: str
    scoring: str
    points_to: int
    win_by: int
    cap: int | str
    best_of: int
    team_a: str
    team_b: str
    games: str
    confirmed_teams: str
    submitted_via: str
    submitter: str
    submitter_team: str


@dataclass(frozen=True)
class EstimateRow:
    """One row of ``estimates.csv``: these columns, in this order, and no
    others."""

    player: str
    estimated_rating: str


@dataclass(frozen=True)
class ExportedMatches:
    """The rows, in order of play, and what is known about them.

    ``players`` are the row ids of the different players in them,
    ``left_out`` the counted matches that are not in them, and ``accounts``
    the Accounts, not deleted, that played in or submitted one.
    """

    rows: tuple[EvaluationRow, ...]
    players: frozenset[int]
    left_out: int
    accounts: frozenset[int]


@dataclass(frozen=True)
class ExportCounts:
    """What the operator sees: numbers only. ``estimates`` and ``chains`` are
    None unless the export is for scoring."""

    matches: int
    players: int
    left_out: int
    estimates: int | None
    chains: ChainCounts | None


@dataclass(frozen=True)
class _Links:
    """What the query found beside a match: the codes of its Event and its
    Club, else its Event's, and of the Player of the Account that submitted
    it."""

    event: str
    club: str
    submitter: str | None
    submitter_deleted: bool


def matches_csv(rows: Iterable[EvaluationRow]) -> bytes:
    """The bytes of ``matches.csv``."""
    return _csv(EvaluationRow, rows)


def estimates_csv(rows: Iterable[EstimateRow]) -> bytes:
    """The bytes of ``estimates.csv``: only the header when nobody gave one."""
    return _csv(EstimateRow, rows)


def _csv[Row: (EvaluationRow, EstimateRow)](
    row_type: type[Row], rows: Iterable[Row]
) -> bytes:
    columns = [field.name for field in fields(row_type)]
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows([getattr(row, column) for column in columns] for row in rows)
    return text.getvalue().encode()


def read_matches(key: bytes, *, removed_accounts: Collection[int]) -> ExportedMatches:
    """The rows of the matches that count now. Writes nothing.

    ``key`` makes the ``S-`` codes, and ``removed_accounts`` are the Accounts
    removed for being under 13. Five queries, whatever the number of
    matches, with only the columns that a row or the order of play needs.
    Run it in the export's transaction, so each sees the same matches.
    """
    counted = list(
        Match.objects.counted()
        .only(
            "public_code",
            "format",
            "rating_format",
            "match_type",
            "played_on",
            "played_at",
            "played_at_utc_offset",
            "sequence",
            "scoring_type",
            "game_target",
            "win_by",
            "score_cap",
            "best_of",
            "submitted_by_user_id",
            "submitted_by_application_id",
        )
        .prefetch_related(
            Prefetch(
                "participants",
                queryset=MatchParticipant.objects.select_related(
                    "player__account"
                ).only(
                    "match_id",
                    "team",
                    "player__public_code",
                    "player__account__email",
                    "player__account__is_active",
                ),
            ),
            "games",
            "confirmations",
        )
    )
    links = _links()
    exported = [
        match
        for match in counted
        if all(
            participant.player.account_id not in removed_accounts
            for participant in match.participants.all()
        )
    ]
    rows: list[EvaluationRow] = []
    players: set[int] = set()
    accounts: set[int] = set()
    day: datetime.date | None = None
    place = 0
    for match in in_order_of_play(exported):
        place = place + 1 if match.played_on == day else 0
        day = match.played_on
        link = links[match.pk]
        # A removed child who only submitted the match has no code either.
        removed = match.submitted_by_user_id in removed_accounts
        submitter = None if removed else link.submitter
        rows.append(
            _row(
                match,
                sequence=place,
                event=link.event,
                club=link.club,
                submitter=submitter or _submitter_code(key, match),
            )
        )
        for participant in match.participants.all():
            players.add(participant.player_id)
            account = participant.player.account
            if not _is_deleted(account.email, active=account.is_active):
                accounts.add(account.pk)
        if match.submitted_by_user_id is not None and not link.submitter_deleted:
            accounts.add(match.submitted_by_user_id)
    return ExportedMatches(
        rows=tuple(rows),
        players=frozenset(players),
        left_out=len(counted) - len(exported),
        accounts=frozenset(accounts),
    )


def read_estimates(players: Collection[int]) -> tuple[EstimateRow, ...]:
    """The estimates of these players, by row id, in order of OPEN Code.

    A player with none has no row. When it was given is never read. Run it in
    the export's transaction, on ``ExportedMatches.players``.
    """
    found = (
        Player.objects.filter(pk__in=players, estimated_rating__isnull=False)
        .order_by("public_code")
        .values_list("public_code", "estimated_rating")
    )
    return tuple(
        EstimateRow(str(code), str(format_estimated_rating(estimate)))
        for code, estimate in found
    )


def _links() -> dict[int, _Links]:
    """The ``_Links`` of each match that counts, by its row id."""
    rows = (
        Match.objects.counted()
        .order_by()
        .values_list(
            "pk",
            "event__public_code",
            Coalesce("club__public_code", "event__club__public_code"),
            "submitted_by_user__player__public_code",
            "submitted_by_user__email",
            "submitted_by_user__is_active",
        )
    )
    return {
        pk: _Links(
            event=event or "",
            club=club or "",
            submitter=submitter,
            submitter_deleted=email is not None and _is_deleted(email, active=active),
        )
        for pk, event, club, submitter, email, active in rows
    }


def _is_deleted(email: str, *, active: bool) -> bool:
    return not active and is_deleted_email(email)


def _row(
    match: Match, *, sequence: int, event: str, club: str, submitter: str
) -> EvaluationRow:
    teams: dict[str, list[str]] = {Team.A: [], Team.B: []}
    team_of: dict[int, str] = {}
    submitter_team = ""
    for participant in match.participants.all():
        team = Team(participant.team).value
        teams[team].append(str(participant.player.public_code))
        team_of[participant.player_id] = team
        if participant.player.account_id == match.submitted_by_user_id:
            submitter_team = team
    confirmed = {
        team_of[confirmation.player_id]
        for confirmation in match.confirmations.all()
        if confirmation.decision == ConfirmationDecision.CONFIRM
    }
    return EvaluationRow(
        match_id=str(match.public_code),
        played_on=match.played_on.isoformat(),
        # Never filled: when a person plays is not the evaluation's to know.
        played_at="",
        sequence=sequence,
        # Singles or doubles, never the rating format: a category would
        # tell the players' gender divisions.
        rating_format=MatchFormat(match.format).value,
        match_type=match.match_type,
        event=event,
        club=club,
        scoring=ScoringType(match.scoring_type).value,
        points_to=int(match.game_target),
        win_by=int(match.win_by),
        cap="" if match.score_cap is None else match.score_cap,
        best_of=int(match.best_of),
        team_a=";".join(sorted(teams[Team.A])),
        team_b=";".join(sorted(teams[Team.B])),
        games=";".join(
            f"{game.team_a_score}-{game.team_b_score}"
            for game in sorted(match.games.all(), key=lambda game: game.game_number)
        ),
        # The teams only: OPEN shows nobody which player confirmed.
        confirmed_teams=";".join(sorted(confirmed)),
        submitted_via="user" if match.submitted_by_user_id is not None else "app",
        submitter=submitter,
        submitter_team=submitter_team,
    )


def _submitter_code(key: bytes, match: Match) -> str:
    """The private code of a submitter with no Player: a keyed hash, tagged
    so that an Account and an application with the same id differ."""
    if match.submitted_by_user_id is not None:
        tagged = f"user:{match.submitted_by_user_id}"
    else:
        tagged = f"app:{match.submitted_by_application_id}"
    return "S-" + hmac.new(key, tagged.encode(), hashlib.sha256).hexdigest()[:32]


class EvaluationExportRefused(Exception):
    """The export may not run. The message is fixed text."""


class EvaluationExportNotWritten(Exception):
    """The export was recorded, but its files could not be written. The
    message is fixed text and the error's class."""

    def __init__(self, error: str, *, removed: bool) -> None:
        super().__init__(
            f"The export was recorded, but its files could not be written ({error}). "
            + (
                "They were removed. Run it again for new ones."
                if removed
                else "Some may be left: delete the output directory, then run it again."
            )
        )


_NOT_ASKED = (
    "OPEN does not ask players to accept the Privacy Policy version that "
    "describes this export."
)
_NOT_ACCEPTED = (
    "A player or a submitter in the export has not accepted the Privacy "
    "Policy version that describes it."
)
_RUN_BY = "--run-by must be the id of an active superuser Account."
_KEY_FORM = "The key must be 64 hexadecimal digits."
_PURPOSE = "--purpose must be count, lock, or score."
_REPOSITORY = "The output directory must be outside every repository."
_EXISTS = "The output directory already exists. Choose a new one."
_PARENT = "The output directory's parent does not exist."
_SCORE_ONLY = (
    "--window-start, --stopping-date, --expiry-run, and --no-expiry-runs are "
    "for --purpose score only."
)
_WINDOW = "--purpose score needs --window-start and --stopping-date."
_WINDOW_ORDER = "--window-start must not be after --stopping-date."
_WINDOW_OPEN = "--stopping-date must be before today's date in UTC."
_TOO_EARLY = "A scoring export runs from 12:00 UTC on."
_RUNS = (
    "--purpose score needs either each --expiry-run or --no-expiry-runs, and not both."
)
_RUN_OFFSET = "Each --expiry-run needs its UTC offset."
_RUN_TWICE = "An --expiry-run is given twice."
_RUN_PERIOD = "Each --expiry-run must be in the 48 hours before the export."


def export_evaluation_data(
    *,
    run_by: int,
    purpose: str,
    output_dir: Path,
    read_key: Callable[[], str],
    window_start: datetime.date | None = None,
    stopping_date: datetime.date | None = None,
    expiry_runs: Sequence[datetime.datetime] = (),
    no_expiry_runs: bool = False,
) -> ExportCounts:
    """Write a new export to ``output_dir`` and record it.

    ``run_by`` is the id of the superuser who runs it. ``read_key`` returns
    the key of the ``S-`` codes as hex digits, and is called only once the
    arguments, the policy, and the path are allowed. The last four are for
    ``purpose`` ``score`` only, which also writes ``window_counts.json`` and
    ``estimates.csv``. Raises ``EvaluationExportRefused`` before any data is
    written when a rule refuses the run.

    One repeatable read holds every read, so the matches, the chains, the
    removals, and the acceptances agree. Its first query takes the snapshot
    and the time, from the database's clock, that every time rule uses.

    No data exists without its ``evaluation.export`` Audit Event: the event
    is committed while the new files are still empty, and only then is the
    data written. An error before the commit removes what this run made and
    records nothing. An error after it removes the files, keeps the event,
    and raises ``EvaluationExportNotWritten``. A process killed outright can
    leave the directory with empty files, or after the commit with data that
    the event covers. Never call it inside another transaction.
    """
    if purpose not in Purpose:
        raise EvaluationExportRefused(_PURPOSE)
    window = _window(
        Purpose(purpose), window_start, stopping_date, expiry_runs, no_expiry_runs
    )
    policy = _policy_version(Purpose(purpose))
    path = _new_directory_path(output_dir)
    key = _key(read_key())
    accounts = get_user_model().objects
    made: dict[Path, BinaryIO] = {}
    directory_made = recorded = False
    try:
        with transaction.atomic(durable=True):
            _read_one_snapshot()
            exported_at = _database_time()
            if window is not None:
                _check_time(exported_at, window, expiry_runs)
            # Held until the commit, so the Account is not deleted meanwhile.
            runner = (
                accounts.filter(pk=run_by, is_superuser=True).first()
                if hold_active_account(run_by)
                else None
            )
            if runner is None:
                raise EvaluationExportRefused(_RUN_BY)
            removed = _underage_accounts()
            matches = read_matches(key, removed_accounts=removed)
            if not matches.accounts <= _accepted_accounts(policy):
                raise EvaluationExportRefused(_NOT_ACCEPTED)
            data = {MATCHES_FILE: matches_csv(matches.rows)}
            chains = estimates = None
            if window is not None:
                chains = count_window_chains(
                    window, now=exported_at, removed_accounts=removed
                )
                data[COUNTS_FILE] = window_counts_json(
                    chains,
                    window=window,
                    exported_at=exported_at,
                    matches_sha256=_sha256(data[MATCHES_FILE]),
                    expiry_runs=expiry_runs,
                ).encode()
                estimates = read_estimates(matches.players)
                data[ESTIMATES_FILE] = estimates_csv(estimates)
            try:
                path.mkdir(mode=0o700)
            except FileExistsError:
                raise EvaluationExportRefused(_EXISTS) from None
            directory_made = True
            for name in data:
                made[path / name] = _create_private(path / name)
            record_event(
                action=AuditAction.EVALUATION_EXPORT,
                target=runner,
                actor=runner,
                after={
                    "export": secrets.token_hex(16),
                    "purpose": purpose,
                    "matches": len(matches.rows),
                    "matches_sha256": _sha256(data[MATCHES_FILE]),
                    **(
                        {
                            "window_counts_sha256": _sha256(data[COUNTS_FILE]),
                            "estimates_sha256": _sha256(data[ESTIMATES_FILE]),
                        }
                        if window is not None
                        else {}
                    ),
                    "delete_by": _delete_by(exported_at).isoformat(),
                },
            )
        recorded = True
        # Only after the commit: no byte of the data before its event.
        for file_path, file in made.items():
            with file:
                file.write(data[file_path.name])
                file.flush()
                os.fsync(file.fileno())
    except BaseException as error:
        gone = not directory_made or _remove(path, made)
        if recorded and isinstance(error, Exception):
            raise EvaluationExportNotWritten(
                type(error).__name__, removed=gone
            ) from None
        raise
    return ExportCounts(
        matches=len(matches.rows),
        players=len(matches.players),
        left_out=matches.left_out,
        estimates=None if estimates is None else len(estimates),
        chains=chains,
    )


def _window(
    purpose: Purpose,
    start: datetime.date | None,
    stop: datetime.date | None,
    expiry_runs: Sequence[datetime.datetime],
    no_expiry_runs: bool,
) -> Window | None:
    """The window of a scoring export, or None for another purpose, once
    the rules that need no clock allow the options."""
    if purpose != Purpose.SCORE:
        if start is not None or stop is not None or expiry_runs or no_expiry_runs:
            raise EvaluationExportRefused(_SCORE_ONLY)
        return None
    if start is None or stop is None:
        raise EvaluationExportRefused(_WINDOW)
    if start > stop:
        raise EvaluationExportRefused(_WINDOW_ORDER)
    if bool(expiry_runs) == no_expiry_runs:
        raise EvaluationExportRefused(_RUNS)
    if any(run.utcoffset() is None for run in expiry_runs):
        raise EvaluationExportRefused(_RUN_OFFSET)
    # Two times with different offsets can be one moment, and are equal.
    if len(set(expiry_runs)) != len(expiry_runs):
        raise EvaluationExportRefused(_RUN_TWICE)
    return Window(start, stop)


def _check_time(
    exported_at: datetime.datetime,
    window: Window,
    expiry_runs: Sequence[datetime.datetime],
) -> None:
    """Refuse a scoring export at the wrong time for its options."""
    now = exported_at.astimezone(datetime.UTC)
    if window.stop >= now.date():
        raise EvaluationExportRefused(_WINDOW_OPEN)
    if now.time() < SCORE_FROM:
        raise EvaluationExportRefused(_TOO_EARLY)
    if any(not now - EXPIRY_RUNS_PERIOD <= run <= now for run in expiry_runs):
        raise EvaluationExportRefused(_RUN_PERIOD)


def _policy_version(purpose: Purpose) -> int:
    """The first Privacy Policy version that describes an export for
    ``purpose``, when OPEN asks for it or a later one."""
    first = (
        MIN_SCORE_PRIVACY_VERSION if purpose == Purpose.SCORE else MIN_PRIVACY_VERSION
    )
    if first > settings.PRIVACY_POLICY_VERSION:
        raise EvaluationExportRefused(_NOT_ASKED)
    return first


def _accepted_accounts(version: int) -> set[int]:
    """The Accounts that accepted Privacy Policy ``version`` or a later one."""
    return set(
        AgreementAcceptance.objects.filter(
            agreement=Agreement.PRIVACY_POLICY, version__gte=version
        ).values_list("account_id", flat=True)
    )


def _new_directory_path(output: Path) -> Path:
    """``output`` with its parent resolved, once the rules allow it."""
    parent = output.parent.resolve()
    path = parent / output.name
    if path.is_relative_to(Path(settings.BASE_DIR).resolve()) or any(
        # A worktree's .git is a file.
        (above / ".git").exists(follow_symlinks=False)
        for above in (parent, *parent.parents)
    ):
        raise EvaluationExportRefused(_REPOSITORY)
    # A link counts as existing, wherever it points.
    if path.exists(follow_symlinks=False):
        raise EvaluationExportRefused(_EXISTS)
    if not parent.is_dir():
        raise EvaluationExportRefused(_PARENT)
    return path


def _key(text: str) -> bytes:
    if _KEY.fullmatch(text) is None:
        raise EvaluationExportRefused(_KEY_FORM)
    return bytes.fromhex(text)


def _read_one_snapshot() -> None:
    """Make every read of this transaction see the same data. Before any
    query, or Postgres refuses it."""
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")


def _database_time() -> datetime.datetime:
    """The database's time at this statement, which takes the snapshot when
    it is the transaction's first query."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        [now] = cursor.fetchone()
    assert isinstance(now, datetime.datetime)  # noqa: S101 - for mypy: a timestamptz
    return now


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _delete_by(exported_at: datetime.datetime) -> datetime.date:
    """The last possible day of deletion: ``KEEP_MONTHS`` calendar months
    after the export's UTC date, or that month's last day."""
    day = exported_at.astimezone(datetime.UTC).date()
    years, month = divmod(day.month - 1 + KEEP_MONTHS, 12)
    year, month = day.year + years, month + 1
    return datetime.date(year, month, min(day.day, monthrange(year, month)[1]))


def _remove(path: Path, made: dict[Path, BinaryIO]) -> bool:
    """Remove the files this run made and its directory. True when the
    directory is gone; False when something is left."""
    for file_path, file in made.items():
        # Closing can fail again on the bytes a full disk refused.
        with suppress(OSError):
            file.close()
        with suppress(OSError):
            file_path.unlink(missing_ok=True)
    with suppress(OSError):
        path.rmdir()
    return not path.exists(follow_symlinks=False)
