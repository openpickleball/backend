"""The CSV results format (#70): read an organizer's results file.

``parse_results_csv`` reads a CSV file in the 22 column results layout
that ``docs/csv-format.md`` describes, the layout a standard external
rating system's export uses, with two optional columns of OPEN's own after
them: ``matchNumber`` (#712, ADR 0148), then ``playedAt``, the start time
(#941, ADR 0179), which ``apps.matches.start_time`` reads. Each data row becomes a ``CsvMatch`` (the
row passed) or a ``CsvRowError`` (the row's issues). A failed row
reports every cell issue and the ``validate_match`` issues that remain
checkable. Only the games before the first bad game reach
``validate_match``, so issues on later games, and whether the games
decide the match, are not reported. When ``matchType`` is bad, the team
size check does not run. The upload (#71) looks up each ``CsvPlayer.code``, compares names
with display names, and records each ``CsvMatch`` with ``record_match()``
in its own transaction. ``record_match()`` can still refuse a parsed row
(model limits, permission, the Event's dates, duplicates).

Row numbers are CSV record numbers, counting from the file's first
record: a quoted cell that spans lines is one record, and blank records
count. When the header is the first record, it is row 1.

The parser never reads the database. It checks the cells it reads (the
choices, the date, the OPEN player IDs, which it normalizes with
``apps.public_ids.codes.normalize()``, and the score cells), then runs
every row through ``validate_match()``, so a row gets the same score
rules as an API submission. A row's issues name its cells by their
canonical column labels.

Every message is fixed text, a column label, a column position, a game
number, or an allowed value. No message ever holds a submitted value
(CLAUDE.md, API), so a report can show them as they are.
"""

import csv
import io
import re
from collections.abc import Hashable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, cast

from apps.matches.models import (
    MAX_GAMES,
    MAX_MATCH_NUMBER,
    BestOf,
    GameTarget,
    Match,
    MatchFormat,
    ScoringType,
    WinBy,
)
from apps.matches.services import MatchIssue, MatchValidationError, validate_match
from apps.matches.start_time import (
    StartTimeError,
    check_start_date,
    parse_start_time,
)
from apps.public_ids.codes import CodeType, normalize

MATCH_TYPES: Final[dict[str, MatchFormat]] = {
    "S": MatchFormat.SINGLES,
    "D": MatchFormat.DOUBLES,
}
SCORE_TYPES: Final[dict[str, ScoringType]] = {
    "SIDEOUT": ScoringType.SIDE_OUT,
    "RALLY": ScoringType.RALLY,
}

TEAMS: Final = ("A", "B")
SLOTS: Final = (1, 2)


def _name_label(team: str, slot: int) -> str:
    return f"player{team}{slot}"


def _id_label(team: str, slot: int) -> str:
    return f"player{team}{slot}Id"


def _game_labels(number: int) -> tuple[str, str]:
    return f"teamAGame{number}", f"teamBGame{number}"


GAME_NUMBERS: Final = tuple(range(1, MAX_GAMES + 1))

COLUMNS: Final[tuple[str, ...]] = (
    "matchType",
    "scoreType",
    "event",
    "date",
    *(
        label
        for team in TEAMS
        for slot in SLOTS
        for label in (_name_label(team, slot), _id_label(team, slot))
    ),
    *(label for number in GAME_NUMBERS for label in _game_labels(number)),
)
assert len(COLUMNS) == 12 + 2 * MAX_GAMES  # noqa: S101 - constants only, and a test pins the layout

GAME_COLUMNS: Final[tuple[str, ...]] = COLUMNS[12:]

# The Organizer's own number for a match, which tells two matches with the
# same teams, date, and scores apart. A header may leave the column out.
MATCH_NUMBER_COLUMN: Final = "matchNumber"
NUMBERED_COLUMNS: Final[tuple[str, ...]] = (*COLUMNS, MATCH_NUMBER_COLUMN)
# The match's start time. A header with it also has the match number column,
# so the number of columns says which layout a file has.
START_TIME_COLUMN: Final = "playedAt"
ALL_COLUMNS: Final[tuple[str, ...]] = (*NUMBERED_COLUMNS, START_TIME_COLUMN)
_LAYOUTS: Final[dict[int, tuple[str, ...]]] = {
    len(columns): columns for columns in (COLUMNS, NUMBERED_COLUMNS, ALL_COLUMNS)
}

EVENT_LABEL_MAX: Final = cast(int, Match._meta.get_field("event_label").max_length)

# An ID column's header: the team and slot, any letters, digits, or
# underscores, then "Id".
_ID_HEADERS: Final[dict[int, re.Pattern[str]]] = {
    COLUMNS.index(_id_label(team, slot)): re.compile(
        rf"player{team}{slot}[A-Za-z0-9_]*Id", re.IGNORECASE | re.ASCII
    )
    for team in TEAMS
    for slot in SLOTS
}

# ASCII digits only: int() takes other scripts' digits, signs, and
# underscores. A minus sign only before a number other than zero, so -0
# is not read as 0.
_SCORE: Final = re.compile(r"[0-9]{1,9}|-(?=[0-9]*[1-9])[0-9]{1,9}")
# At most six digits after the leading zeros, so int() never reads a long one.
_MATCH_NUMBER: Final = re.compile(r"0*([1-9][0-9]{0,5})")
assert MAX_MATCH_NUMBER == 999_999  # noqa: S101 - constants only, keeps the pattern and the limit alike
_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# validate_match's fields and the columns their issues point to.
_FIELD_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "format": ("matchType",),
    "scoring_type": ("scoreType",),
    "played_on": ("date",),
    "played_at": (START_TIME_COLUMN,),
    "played_at_utc_offset": (START_TIME_COLUMN,),
    "games": GAME_COLUMNS,
    "best_of": GAME_COLUMNS,
    "game_target": (),
}


UNKNOWN_PLAYER_MESSAGE: Final = "No player has this OPEN player ID."


class CsvFileError(Exception):
    """The file as a whole cannot be read. ``message`` is fixed text.

    ``code`` is ``not_utf8``, ``malformed``, ``bad_header``, ``no_rows``,
    or ``too_many_rows``. A file with several problems gives the first of
    them in that order.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CsvIssue:
    """One problem with a row.

    ``columns`` holds the canonical labels of the cells concerned, and is
    empty for an issue with the whole row.
    """

    columns: tuple[str, ...]
    code: str
    message: str


@dataclass(frozen=True)
class CsvPlayer:
    """One player in a row.

    ``column`` is the canonical ID column label, ``name`` the stripped name
    cell (informational only, may be empty), and ``code`` the normalized
    OPEN player ID. No player has been looked up yet.
    """

    column: str
    name: str
    code: str


@dataclass(frozen=True)
class CsvMatch:
    """A row that passed every check, ready for #71 to look up and record.

    ``row`` is the CSV record number (see the module docstring).
    ``sequence`` is the row's position among the data rows, stored on the
    Match. It orders the matches of a day that have no start time, or the
    same one. ``played_at`` is the start time at the UTC offset of the
    place, or None.
    """

    row: int
    sequence: int
    format: MatchFormat
    scoring_type: ScoringType
    event_label: str
    played_on: date
    team_a: tuple[CsvPlayer, ...]
    team_b: tuple[CsvPlayer, ...]
    games: tuple[tuple[int, int], ...]
    best_of: BestOf
    game_target: GameTarget
    win_by: WinBy = WinBy.TWO
    score_cap: int | None = None
    match_number: int | None = None
    played_at: datetime | None = None


@dataclass(frozen=True)
class CsvRowError:
    """A row that failed. ``issues`` is never empty.

    ``row`` and ``sequence`` are as on ``CsvMatch``.
    """

    row: int
    sequence: int
    issues: tuple[CsvIssue, ...]


@dataclass(frozen=True)
class ParsedResults:
    """Every data row of a file, in file order."""

    rows: tuple[CsvMatch | CsvRowError, ...]

    @property
    def matches(self) -> tuple[CsvMatch, ...]:
        return tuple(row for row in self.rows if isinstance(row, CsvMatch))

    @property
    def errors(self) -> tuple[CsvRowError, ...]:
        return tuple(row for row in self.rows if isinstance(row, CsvRowError))


def _is_blank(record: Sequence[str]) -> bool:
    return all(not cell.strip() for cell in record)


def _check_header(record: list[str]) -> tuple[str, ...]:
    """The file's columns: ``COLUMNS``, ``NUMBERED_COLUMNS`` with the match
    number, or ``ALL_COLUMNS`` with the start time too."""
    # Every header cell is ASCII: changing the case of some other letters
    # (a long s, a Kelvin sign, a dotless i) gives an ASCII letter.
    cells = [cell.strip() for cell in record]
    while cells and not cells[-1]:
        cells.pop()
    columns = _LAYOUTS.get(len(cells))
    if columns is None:
        raise CsvFileError(
            "bad_header",
            f"The first row that is not blank must be the header, with "
            f"{len(COLUMNS)} columns, {len(NUMBERED_COLUMNS)} with "
            f"{MATCH_NUMBER_COLUMN}, or {len(ALL_COLUMNS)} with "
            f"{MATCH_NUMBER_COLUMN} and {START_TIME_COLUMN}.",
        )
    for index, (cell, label) in enumerate(zip(cells, columns, strict=True)):
        pattern = _ID_HEADERS.get(index)
        if not cell.isascii():
            ok = False
        elif pattern is not None:
            ok = pattern.fullmatch(cell) is not None
        else:
            ok = cell.casefold() == label.casefold()
        if not ok:
            raise CsvFileError(
                "bad_header", f"Column {index + 1} must be the {label} column."
            )
    return columns


def _records(data: bytes) -> Iterator[list[str]]:
    """The file's records, one at a time: a small file can hold very many."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvFileError("not_utf8", "Save the file as UTF-8.") from None
    malformed = CsvFileError("malformed", "The file is not a valid CSV file.")
    if "\x00" in text:
        raise malformed
    try:
        yield from csv.reader(io.StringIO(text, newline=""), strict=True)
    except csv.Error:
        raise malformed from None


@dataclass
class _Row:
    """A data row while it is checked.

    ``first_bad_game`` is the 0-based index of the first game with a cell
    issue, or None.
    """

    issues: list[CsvIssue]
    first_bad_game: int | None = None


def _parse_choice[T](
    value: str, choices: dict[str, T], column: str, message: str, row: _Row
) -> T | None:
    text = value.strip()
    # Refuse non-ASCII before changing case, as normalize() does: some
    # letters (a long s, a dotless i) uppercase to ASCII.
    choice = choices.get(text.upper()) if text.isascii() else None
    if choice is None:
        row.issues.append(CsvIssue((column,), "invalid_choice", message))
    return choice


def _parse_date(value: str, row: _Row) -> date | None:
    text = value.strip()
    if _DATE.fullmatch(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    row.issues.append(
        CsvIssue(("date",), "invalid_date", "Enter the date as YYYY-MM-DD.")
    )
    return None


def _parse_match_number(value: str, row: _Row) -> int | None:
    text = value.strip()
    if not text:
        return None
    number = _MATCH_NUMBER.fullmatch(text)
    if number is None:
        row.issues.append(
            CsvIssue(
                (MATCH_NUMBER_COLUMN,),
                "invalid_match_number",
                f"Enter a whole number from 1 to {MAX_MATCH_NUMBER}, or leave "
                f"the cell empty.",
            )
        )
        return None
    return int(number[1])


def _parse_start_time(value: str, played_on: date | None, row: _Row) -> datetime | None:
    """The start time, checked against the row's date when that was read."""
    text = value.strip()
    if not text:
        return None
    try:
        started = parse_start_time(text)
        if played_on is not None:
            check_start_date(started, played_on)
    except StartTimeError as error:
        row.issues.append(CsvIssue((START_TIME_COLUMN,), error.code, error.message))
        return None
    return started


def _parse_team(
    team: str, cells: dict[str, str], row: _Row
) -> tuple[list[CsvPlayer], list[str], list[str]]:
    """A team's players, its references for validate_match, and its columns.

    A slot whose ID failed gets a reference unique to its column that no
    OPEN player ID can equal, so the team size and duplicate checks still
    run without a false match.
    """
    players: list[CsvPlayer] = []
    references: list[str] = []
    columns: list[str] = []
    for slot in SLOTS:
        column = _id_label(team, slot)
        name = cells[_name_label(team, slot)].strip()
        raw = cells[column].strip()
        if not raw and not name:
            continue
        columns.append(column)
        if not raw:
            row.issues.append(
                CsvIssue(
                    (column,),
                    "missing_player_id",
                    "Enter an OPEN player ID for this player.",
                )
            )
            references.append(f"invalid:{column}")
            continue
        code = normalize(raw, CodeType.PLAYER)
        if code is None:
            row.issues.append(
                CsvIssue((column,), "unknown_player", UNKNOWN_PLAYER_MESSAGE)
            )
            references.append(f"invalid:{column}")
            continue
        players.append(CsvPlayer(column=column, name=name, code=code))
        references.append(code)
    return players, references, columns


def _parse_games(cells: dict[str, str], row: _Row) -> list[tuple[int, int]]:
    """The games that parsed, in order, up to the first game with an issue."""
    games: list[tuple[int, int]] = []
    filled = [
        any(cells[label].strip() for label in _game_labels(number))
        for number in GAME_NUMBERS
    ]
    for index, number in enumerate(GAME_NUMBERS):
        labels = _game_labels(number)
        values = [cells[label].strip() for label in labels]
        issue: CsvIssue | None = None
        if not any(values):
            if any(filled[index + 1 :]):
                issue = CsvIssue(
                    labels,
                    "missing_game",
                    f"Game {number} is empty but a later game has scores.",
                )
            else:
                continue
        elif not all(values):
            issue = CsvIssue(
                labels, "incomplete_game", f"Game {number}: enter both scores."
            )
        elif not all(_SCORE.fullmatch(value) for value in values):
            issue = CsvIssue(
                labels,
                "invalid_score",
                f"Game {number}: enter each score as a whole number.",
            )
        if issue is not None:
            row.issues.append(issue)
            if row.first_bad_game is None:
                row.first_bad_game = index
            continue
        if row.first_bad_game is None:
            games.append((int(values[0]), int(values[1])))
    return games


def _after_bad_game(field: str, first_bad_game: int) -> bool:
    """Whether a validate_match issue only repeats a game cell's issue.

    Only the games before the first bad game reach validate_match, so its
    issues on the whole game list, on the best of, and on any later game
    are left out. Its issues on each earlier game are kept.
    """
    if field in ("games", "best_of"):
        return True
    if field.startswith("games."):
        return int(field.removeprefix("games.")) >= first_bad_game
    return False


def _match_issue_columns(
    issue: MatchIssue, team_columns: dict[str, list[str]]
) -> tuple[str, ...]:
    if issue.field in team_columns:
        columns = team_columns[issue.field]
        if columns:
            return tuple(columns)
        team = "A" if issue.field == "team_a" else "B"
        return tuple(_id_label(team, slot) for slot in SLOTS)
    if issue.field.startswith("games."):
        return _game_labels(int(issue.field.removeprefix("games.")) + 1)
    return _FIELD_COLUMNS.get(issue.field, ())


def match_issue_columns(issue: MatchIssue, row: CsvMatch) -> tuple[str, ...]:
    """The columns a ``record_match()`` issue on a parsed row concerns.

    The same mapping the parser uses for ``validate_match``'s issues: a
    team's issue names the team's ID columns, a game's issue that game's
    two columns, and an issue on a field the file has no column for
    (such as the upload's location) names none.
    """
    team_columns = {
        "team_a": [player.column for player in row.team_a],
        "team_b": [player.column for player in row.team_b],
    }
    return _match_issue_columns(issue, team_columns)


def name_column(player: CsvPlayer) -> str:
    """The name column of a player's slot, such as ``playerB1``."""
    return player.column.removesuffix("Id")


def _parse_row(
    record: list[str],
    row_number: int,
    sequence: int,
    game_target: GameTarget,
    win_by: WinBy = WinBy.TWO,
    score_cap: int | None = None,
    *,
    columns: tuple[str, ...] = COLUMNS,
) -> CsvMatch | CsvRowError:
    row = _Row(issues=[])
    extra = record[len(columns) :]
    if any(cell.strip() for cell in extra):
        row.issues.append(
            CsvIssue((), "extra_columns", "The row has more cells than the header.")
        )
    padded = record[: len(columns)] + [""] * (len(columns) - len(record))
    cells = dict(zip(columns, padded, strict=True))

    match_format = _parse_choice(
        cells["matchType"],
        MATCH_TYPES,
        "matchType",
        "Enter S for singles or D for doubles.",
        row,
    )
    scoring = _parse_choice(
        cells["scoreType"], SCORE_TYPES, "scoreType", "Enter SIDEOUT or RALLY.", row
    )
    event_label = cells["event"].strip()
    if len(event_label) > EVENT_LABEL_MAX:
        row.issues.append(
            CsvIssue(
                ("event",),
                "too_long",
                f"Enter an event label of at most {EVENT_LABEL_MAX} characters.",
            )
        )
    played_on = _parse_date(cells["date"], row)
    team_a, references_a, columns_a = _parse_team("A", cells, row)
    team_b, references_b, columns_b = _parse_team("B", cells, row)
    games = _parse_games(cells, row)
    match_number = _parse_match_number(cells.get(MATCH_NUMBER_COLUMN, ""), row)
    played_at = _parse_start_time(cells.get(START_TIME_COLUMN, ""), played_on, row)

    # Fields whose cells already have an issue: validate_match's issue on
    # the substitute value would only repeat it.
    skipped: set[str] = set()
    if match_format is None:
        skipped.add("format")
    if scoring is None:
        skipped.add("scoring_type")
    if played_on is None:
        skipped.add("played_on")

    match_issues: list[CsvIssue] = []
    validated = None
    try:
        validated = validate_match(
            format=match_format or "",
            team_a=cast(list[Hashable], references_a),
            team_b=cast(list[Hashable], references_b),
            games=games,
            played_on=cast(date, played_on),
            game_target=game_target,
            scoring_type=scoring,
            win_by=win_by,
            score_cap=score_cap,
        )
    except MatchValidationError as error:
        team_columns = {"team_a": columns_a, "team_b": columns_b}
        for issue in error.issues:
            if issue.field in skipped:
                continue
            if row.first_bad_game is not None and _after_bad_game(
                issue.field, row.first_bad_game
            ):
                continue
            match_issues.append(
                CsvIssue(
                    _match_issue_columns(issue, team_columns),
                    issue.code,
                    issue.message,
                )
            )

    order = {label: index for index, label in enumerate(ALL_COLUMNS)}

    def position(issue: CsvIssue) -> int:
        return min((order[column] for column in issue.columns), default=-1)

    issues = sorted(row.issues, key=position) + match_issues
    if issues or validated is None:
        # validate_match raises whenever it returns nothing.
        return CsvRowError(row=row_number, sequence=sequence, issues=tuple(issues))
    return CsvMatch(
        row=row_number,
        sequence=sequence,
        format=validated.format,
        scoring_type=validated.scoring_type,
        event_label=event_label,
        played_on=validated.played_on,
        team_a=tuple(team_a),
        team_b=tuple(team_b),
        games=validated.games,
        best_of=validated.best_of,
        game_target=validated.game_target,
        win_by=validated.win_by,
        score_cap=validated.score_cap,
        match_number=match_number,
        played_at=played_at,
    )


def parse_results_csv(
    data: bytes,
    *,
    game_target: GameTarget = GameTarget.ELEVEN,
    win_by: WinBy = WinBy.TWO,
    score_cap: int | None = None,
    max_rows: int | None = None,
) -> ParsedResults:
    """Read a results file and check every data row.

    ``game_target`` is the upload's game target (11, 15, or 21), ``win_by``
    its win-by margin (1 or 2), and ``score_cap`` its score cap (above the
    target) or None (#564). Raises ``ValueError`` for any other value (a
    caller's bug) and ``CsvFileError`` when the file as a whole cannot be
    read. A row's problems never raise: they come back as a
    ``CsvRowError``.

    A file with more than ``max_rows`` match rows raises ``too_many_rows``.
    No row past that many is checked or kept, but the file is read to its
    end, so what is wrong with it as a whole still comes first.
    """
    if game_target not in GameTarget.values:
        raise ValueError("game_target must be a GameTarget value.")
    target = GameTarget(game_target)
    if win_by not in WinBy.values:
        raise ValueError("win_by must be a WinBy value.")
    margin = WinBy(win_by)
    if score_cap is not None and (type(score_cap) is not int or score_cap <= target):
        raise ValueError("score_cap must be None or an int above game_target.")

    rows: list[CsvMatch | CsvRowError] = []
    columns: tuple[str, ...] | None = None
    sequence = 0
    records = enumerate(_records(data), start=1)
    for row_number, record in records:
        if _is_blank(record):
            continue
        if columns is None:
            try:
                columns = _check_header(record)
            except CsvFileError:
                # A malformed record further on is the file's first problem.
                for _ in records:
                    pass
                raise
            continue
        sequence += 1
        if max_rows is not None and sequence > max_rows:
            continue
        rows.append(
            _parse_row(
                record,
                row_number,
                sequence,
                target,
                margin,
                score_cap,
                columns=columns,
            )
        )
    if not sequence:
        raise CsvFileError("no_rows", "The file has no match rows.")
    if max_rows is not None and sequence > max_rows:
        raise CsvFileError("too_many_rows", "The file has too many match rows.")
    return ParsedResults(rows=tuple(rows))
