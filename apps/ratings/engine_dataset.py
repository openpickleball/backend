"""The de-identified match dataset for engine work (#485).

A copy of the matches that count, for a person the project lets improve
the rating engine. The Privacy Policy ("Improving the rating engine") says
what it holds, and nothing else may be added here without changing that
first: each match's date, singles or doubles, side-out or rally scoring,
its match type, who played whom as random codes, and the score of each
game. The file is built from the explicit fields of ``DatasetMatch``, never
from a model's fields, so a new Match field never reaches it.

What makes it de-identified, all random and kept nowhere:

- Player codes are drawn for each export, unrelated to the OPEN Code or
  the row id. A live player has one code in an export. A player whose
  Account was deleted has a new code in every match, and nothing in the
  file says so.
- Every date moves back by one number of days, drawn for each export.
- The side a team is on, the players' order in a team, and the matches'
  order on one date are shuffled, so none says who submitted a match or
  which was recorded first.

A copy can still be traced: one known result gives its players' codes and
the number of days, and two copies can be lined up by their scores. Treat
every copy as personal data.

Left out: a match of a player whose Account is not deleted and who has not
accepted the first Terms version that states this purpose and the first
Privacy Policy version that lists everything a copy holds, or later ones,
and a match of a player a moderator removed for being under 13.

``export_engine_dataset`` records one Audit Event, then writes the copy to
a new file. Nothing here logs.
"""

import datetime
import json
import os
import secrets
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from apps.accounts.deleted import is_deleted_email
from apps.accounts.locks import hold_active_account
from apps.accounts.models import Agreement, AgreementAcceptance
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event
from apps.matches.models import (
    Game,
    Match,
    MatchFormat,
    MatchParticipant,
    ScoringType,
    Team,
)

FORMAT_VERSION = 2
# The first Terms version that states this purpose, and the first Privacy
# Policy version that lists everything a copy holds: 22 added the scoring
# type. A new field raises the second one.
MIN_TERMS_VERSION = 5
MIN_PRIVACY_VERSION = 22
# A smaller group is too easy to recognize.
MIN_LIVE_PLAYERS = 50
# How long a recipient may keep a copy.
KEEP_DAYS = 90
# How far back the dates move: a wide range, and always far enough that no
# moved date looks like a real one.
MIN_OFFSET_DAYS = 3_650
MAX_OFFSET_DAYS = 36_500

_random = secrets.SystemRandom()


@dataclass(frozen=True)
class DatasetMatch:
    """One match as the file holds it: the fields here and no others."""

    date: datetime.date
    format: str
    scoring_type: str
    match_type: str
    teams: tuple[tuple[str, ...], tuple[str, ...]]
    # (the first team's score, the second team's score), in game order.
    games: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class DatasetCounts:
    """What the operator sees. ``live_players`` are the distinct players in
    the dataset whose Account is not deleted, and ``left_out`` the counted
    matches the rules leave out."""

    matches: int
    live_players: int
    left_out: int


@dataclass(frozen=True)
class EngineDataset:
    """One export. It holds neither the days the dates moved nor which
    player has which code."""

    export_id: str
    matches: tuple[DatasetMatch, ...]
    counts: DatasetCounts


@dataclass(frozen=True)
class _SourcePlayer:
    player_id: int
    account_id: int
    deleted: bool


@dataclass(frozen=True)
class _SourceMatch:
    played_on: datetime.date
    format: str
    scoring_type: str
    match_type: str
    teams: tuple[tuple[_SourcePlayer, ...], tuple[_SourcePlayer, ...]]
    games: tuple[tuple[int, int], ...]

    @property
    def players(self) -> tuple[_SourcePlayer, ...]:
        return self.teams[0] + self.teams[1]


class _Codes:
    """Random player codes, no two alike in one export."""

    def __init__(self) -> None:
        self._used: set[str] = set()
        self._live: dict[int, str] = {}

    @property
    def live_players(self) -> int:
        return len(self._live)

    def code_for(self, player: _SourcePlayer) -> str:
        """The player's one code, or a new one each time when deleted."""
        if player.deleted:
            return self._new()
        if player.player_id not in self._live:
            self._live[player.player_id] = self._new()
        return self._live[player.player_id]

    def _new(self) -> str:
        while (code := secrets.token_hex(8)) in self._used:
            pass
        self._used.add(code)
        return code


def build_engine_dataset() -> EngineDataset:
    """The dataset of the matches that count now. Writes nothing.

    Five queries, whatever the number of matches.
    """
    # The order of these reads matters. Each sees what has committed when it
    # runs (Postgres's default isolation). The matches and their Accounts
    # come first, fully into memory, and the acceptances last: a deletion
    # and an under-13 removal both delete the player's acceptances, so one
    # that commits before the last read takes the matches of a player read
    # as live out of the file. A player read as deleted needs no acceptance,
    # and their under-13 removal, if any, committed before the first read,
    # so the second read sees it.
    source = _counted_matches()
    removed = _underage_accounts()
    accepted = _accepted_accounts()
    included = [
        match
        for match in source
        if all(
            player.account_id not in removed
            and (player.deleted or player.account_id in accepted)
            for player in match.players
        )
    ]

    codes = _Codes()
    offset = datetime.timedelta(
        days=MIN_OFFSET_DAYS + secrets.randbelow(MAX_OFFSET_DAYS - MIN_OFFSET_DAYS + 1)
    )
    matches = [_dataset_match(match, codes, offset) for match in included]
    # Shuffled first: the sort is stable, so one date's order stays random.
    _random.shuffle(matches)
    matches.sort(key=lambda match: match.date)
    return EngineDataset(
        export_id=secrets.token_hex(16),
        matches=tuple(matches),
        counts=DatasetCounts(
            matches=len(matches),
            live_players=codes.live_players,
            left_out=len(source) - len(included),
        ),
    )


def _dataset_match(
    match: _SourceMatch, codes: _Codes, offset: datetime.timedelta
) -> DatasetMatch:
    first, second = (
        tuple(codes.code_for(player) for player in _random.sample(team, k=len(team)))
        for team in match.teams
    )
    games = match.games
    if _random.random() < 0.5:
        first, second = second, first
        games = tuple((b, a) for a, b in games)
    return DatasetMatch(
        date=match.played_on - offset,
        format=match.format,
        scoring_type=match.scoring_type,
        match_type=match.match_type,
        teams=(first, second),
        games=games,
    )


def _counted_matches() -> list[_SourceMatch]:
    """Every match that counts, read into memory with only the columns the
    dataset needs. The Account's email only tells a deleted Account."""
    matches = (
        Match.objects.counted()
        .only("format", "scoring_type", "match_type", "played_on")
        .prefetch_related(
            Prefetch(
                "participants",
                queryset=MatchParticipant.objects.select_related(
                    "player__account"
                ).only(
                    "match_id",
                    "team",
                    "player__account__email",
                    "player__account__is_active",
                ),
            ),
        )
        .prefetch_related(
            Prefetch("games", queryset=Game.objects.order_by("game_number"))
        )
    )
    return [_source_match(match) for match in matches]


def _source_match(match: Match) -> _SourceMatch:
    teams: dict[str, list[_SourcePlayer]] = {Team.A: [], Team.B: []}
    for participant in match.participants.all():
        account = participant.player.account
        teams[participant.team].append(
            _SourcePlayer(
                player_id=participant.player_id,
                account_id=account.pk,
                deleted=not account.is_active and is_deleted_email(account.email),
            )
        )
    return _SourceMatch(
        played_on=match.played_on,
        # Singles or doubles, never the rating format: a category would
        # tell the players' gender divisions.
        format=MatchFormat(match.format).value,
        scoring_type=ScoringType(match.scoring_type).value,
        match_type=match.match_type,
        teams=(tuple(teams[Team.A]), tuple(teams[Team.B])),
        games=tuple(
            (game.team_a_score, game.team_b_score) for game in match.games.all()
        ),
    )


def _accepted_accounts() -> set[int]:
    """The Accounts that accepted both agreements at a version that covers
    what a copy holds."""
    accepted: dict[str, set[int]] = {agreement: set() for agreement in Agreement.values}
    rows = AgreementAcceptance.objects.filter(
        Q(agreement=Agreement.TERMS_OF_SERVICE, version__gte=MIN_TERMS_VERSION)
        | Q(agreement=Agreement.PRIVACY_POLICY, version__gte=MIN_PRIVACY_VERSION)
    ).values_list("account_id", "agreement")
    for account_id, agreement in rows:
        accepted[agreement].add(account_id)
    return accepted[Agreement.TERMS_OF_SERVICE] & accepted[Agreement.PRIVACY_POLICY]


def _underage_accounts() -> set[int]:
    """The Accounts a moderator removed for being under 13 (ADR 0059)."""
    ids = AuditEvent.objects.filter(
        action=AuditAction.PLAYER_UNDERAGE_REMOVE,
        target_content_type=ContentType.objects.get_for_model(get_user_model()),
    ).values_list("target_object_id", flat=True)
    return {int(account_id) for account_id in ids}


def dataset_json(dataset: EngineDataset) -> str:
    """The file's text. Every key is written out here on purpose."""
    return (
        json.dumps(
            {
                "format_version": FORMAT_VERSION,
                "export_id": dataset.export_id,
                "matches": [
                    {
                        "date": match.date.isoformat(),
                        "format": match.format,
                        "scoring_type": match.scoring_type,
                        "match_type": match.match_type,
                        "teams": match.teams,
                        "games": match.games,
                    }
                    for match in dataset.matches
                ],
            }
        )
        + "\n"
    )


class EngineDatasetRefused(Exception):
    """The export may not run. The message is fixed text."""


class EngineDatasetNotWritten(Exception):
    """The export was recorded, but its file could not be written and was
    removed. The message is fixed text and the error's class."""

    def __init__(self, error: str) -> None:
        super().__init__(
            f"The export was recorded, but no copy was made ({error}). "
            "Run it again for a new one."
        )


_AGREEMENTS = (
    "The Terms and the Privacy Policy in use do not cover what a copy holds "
    f"(Terms version {MIN_TERMS_VERSION} and Privacy Policy version "
    f"{MIN_PRIVACY_VERSION} are the first that do)."
)
_APPROVER = "--approved-by must be the id of an active superuser Account."
_RECIPIENT = "--recipient must be the id of an active Account."
_DIRECTORY = "The output file's directory does not exist."
_REPOSITORY = "The output file must be outside the repository."
_EXISTS = "The output path already exists. Choose a new file."
_TOO_FEW = (
    f"The dataset would hold fewer than {MIN_LIVE_PLAYERS} players whose "
    "Account is not deleted, too few to share."
)


def export_engine_dataset(
    *, recipient: int, approved_by: int, output: Path
) -> DatasetCounts:
    """Write a new dataset to ``output`` and record the export.

    ``recipient`` is the id of the Account the copy is for, and
    ``approved_by`` the id of the superuser who approved it. Raises
    ``EngineDatasetRefused`` before it reads the ledger when a rule refuses
    them, the path, or the agreements in use, and before it writes when too
    few players are in the dataset.

    No copy exists without its ``engine_dataset.export`` Audit Event: the
    event is committed while the new file is still empty, and only then is
    the data written. An error before the commit removes the file this run
    made and records nothing. An error after it removes the file, keeps
    the event, and raises ``EngineDatasetNotWritten``. A process killed
    outright can leave an empty file, or after the commit a whole or partial
    one that the event covers. Never call it inside another transaction.
    """
    if (
        settings.TERMS_OF_SERVICE_VERSION < MIN_TERMS_VERSION
        or settings.PRIVACY_POLICY_VERSION < MIN_PRIVACY_VERSION
    ):
        raise EngineDatasetRefused(_AGREEMENTS)
    path = _new_file_path(output)
    accounts = get_user_model().objects
    file: BinaryIO | None = None
    recorded = False
    try:
        with transaction.atomic(durable=True):
            # Held until the commit, so neither is deleted meanwhile.
            approver = (
                accounts.filter(pk=approved_by, is_superuser=True).first()
                if hold_active_account(approved_by)
                else None
            )
            if approver is None:
                raise EngineDatasetRefused(_APPROVER)
            if not hold_active_account(recipient):
                raise EngineDatasetRefused(_RECIPIENT)
            dataset = build_engine_dataset()
            if dataset.counts.live_players < MIN_LIVE_PLAYERS:
                raise EngineDatasetRefused(_TOO_FEW)
            data = dataset_json(dataset).encode()
            file = _create_private(path)
            record_event(
                action=AuditAction.ENGINE_DATASET_EXPORT,
                target=accounts.get(pk=recipient),
                actor=approver,
                after={
                    # The file's export_id. A key that ends in _id would be
                    # dropped from the recipient's own data export.
                    "export": dataset.export_id,
                    "matches": dataset.counts.matches,
                    "delete_by": _delete_by().isoformat(),
                },
            )
        recorded = True
        # Only after the commit: no byte of a copy before its event.
        with file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
    except BaseException as error:
        if file is not None:
            # Only the file this run made. Closing can fail again on the
            # bytes a full disk refused.
            with suppress(OSError):
                file.close()
            path.unlink(missing_ok=True)
        if recorded and isinstance(error, Exception):
            raise EngineDatasetNotWritten(type(error).__name__) from None
        raise
    return dataset.counts


def _create_private(path: Path) -> BinaryIO:
    """A new, empty file only its owner can read, open for writing."""
    try:
        # O_EXCL: never an existing file, nor through a link.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise EngineDatasetRefused(_EXISTS) from None
    return os.fdopen(descriptor, "wb")


def _new_file_path(output: Path) -> Path:
    """``output`` with its directory resolved, once the rules allow it."""
    directory = output.parent.resolve()
    path = directory / output.name
    if path.is_relative_to(Path(settings.BASE_DIR).resolve()):
        raise EngineDatasetRefused(_REPOSITORY)
    # A link counts as existing, wherever it points.
    if path.exists(follow_symlinks=False):
        raise EngineDatasetRefused(_EXISTS)
    if not directory.is_dir():
        raise EngineDatasetRefused(_DIRECTORY)
    return path


def _delete_by() -> datetime.date:
    """The real day, in UTC, by which the recipient deletes the copy."""
    return timezone.now().astimezone(datetime.UTC).date() + datetime.timedelta(
        days=KEEP_DAYS
    )
