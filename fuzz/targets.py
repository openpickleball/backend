"""The fuzz targets: how each builds an input, and what must hold for it.

``build`` turns a reader's choices into a value, and ``check`` gives the
value to a parser. A check raises ``TargetFailure`` when the parser breaks
a rule, and lets any exception the parser does not document escape. Most
values are near a valid one, since random text rarely passes a parser's
first test. Every value's ``repr`` is Python that builds it again.

Nothing here needs a database, a cache, or the network. This module never
imports Atheris, so the test suite runs the targets on any platform. Import
it only after ``django.setup()``.
"""

import json
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Any, Final, Protocol
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from ninja.errors import ValidationError as NinjaValidationError
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from apps.accounts.validators import (
    is_canonical_email,
    normalize_email_address,
    normalized_email_errors,
    validate_normalized_email,
)
from apps.matches.csv_format import (
    ALL_COLUMNS,
    COLUMNS,
    NUMBERED_COLUMNS,
    CsvFileError,
    CsvMatch,
    CsvRowError,
    parse_results_csv,
)
from apps.matches.models import (
    MAX_UTC_OFFSET_MINUTES,
    MIN_UTC_OFFSET_MINUTES,
    GameTarget,
    WinBy,
)
from apps.matches.partner_submissions import _failure, _parsed, _readable_external_id
from apps.matches.services import MatchValidationError, validate_match
from apps.matches.start_time import offset_minutes
from apps.matches.submission_format import (
    MatchSubmissionIn,
    PartnerBulkSubmissionIn,
    PartnerMatchCorrectionIn,
    PlayerRefIn,
)
from apps.outbound_http.client import DestinationRefused, validate_url
from apps.public_ids.codes import (
    ALPHABET,
    CodeType,
    check_character,
    format_code,
    normalize,
)
from config.api_errors import ErrorResponse, error_body, validation_error_body

# Builders put this in submitted text. No error may repeat it.
MARKER: Final = "zqxmarker"


class TargetFailure(AssertionError):
    """A parser broke a rule its target checks."""


def _require(condition: bool, rule: str) -> None:
    if not condition:
        raise TargetFailure(rule)


class Reader(Protocol):
    """The part of Atheris's ``FuzzedDataProvider`` the builders use.

    It answers with the lowest choice once its data runs out, so the first
    choice in every list here is an ordinary value.
    """

    def ConsumeIntInRange(self, low: int, high: int, /) -> int: ...
    def ConsumeUnicode(self, count: int, /) -> str: ...
    def ConsumeBytes(self, count: int, /) -> bytes: ...
    def ConsumeFloat(self) -> float: ...


@dataclass(frozen=True)
class Target[T]:
    name: str
    build: Callable[[Reader], T]
    check: Callable[[T], None]


def _pick[T](reader: Reader, choices: tuple[T, ...]) -> T:
    return choices[reader.ConsumeIntInRange(0, len(choices) - 1)]


def _one_in(reader: Reader, count: int) -> bool:
    """True about once in ``count`` times, never when the data runs out."""
    return reader.ConsumeIntInRange(0, count - 1) == count - 1


# OPEN Codes


@dataclass(frozen=True)
class CodeInput:
    """``expected`` is the code ``raw`` spells, "" when it must be refused,
    or None when the builder does not know."""

    code_type: str
    raw: str
    expected: str | None


_LOOKALIKES: Final = {"1": ("1", "I", "l", "L", "i"), "0": ("0", "O", "o")}
_SEPARATORS: Final = ("", "", "", " ", "-", " - ")


def build_code(reader: Reader) -> CodeInput:
    code_type = _pick(reader, tuple(CodeType))
    if _one_in(reader, 4):
        return CodeInput(code_type.name, reader.ConsumeUnicode(80), None)
    body = "".join(_pick(reader, tuple(ALPHABET)) for _ in range(code_type.length - 1))
    body += check_character(code_type.prefix + body)
    expected = format_code(code_type, body)
    if _one_in(reader, 4):
        # One wrong character always fails the check character.
        place = reader.ConsumeIntInRange(0, len(body) - 1)
        step = reader.ConsumeIntInRange(1, len(ALPHABET) - 1)
        wrong = ALPHABET[(ALPHABET.index(body[place]) + step) % len(ALPHABET)]
        body = body[:place] + wrong + body[place + 1 :]
        expected = ""
    typed = [] if _one_in(reader, 3) else [code_type.prefix]
    if _one_in(reader, 6):
        # Another type's prefix, with a body that is right for this type.
        others = tuple(kind.prefix for kind in CodeType if kind is not code_type)
        typed = [_pick(reader, others)]
        expected = ""
    typed.extend(_pick(reader, _LOOKALIKES.get(char, (char,))) for char in body)
    raw = ""
    for char in typed:
        separator = _pick(reader, _SEPARATORS)
        raw += (char.lower() if _one_in(reader, 2) else char) + separator
    return CodeInput(code_type.name, raw, expected)


def check_code(value: CodeInput) -> None:
    code_type = CodeType[value.code_type]
    code = normalize(value.raw, code_type)
    if value.expected is not None and len(value.raw) <= 64:
        _require(
            code == (value.expected or None),
            "a typed code gives the code it spells, or None when part of it is wrong",
        )
    if code is None:
        return
    groups = code_type.length // 4
    canonical = rf"{code_type.prefix}(-[0-9A-HJKMNP-TV-Z]{{4}}){{{groups}}}"
    _require(re.fullmatch(canonical, code) is not None, "a result is canonical")
    _require(normalize(code, code_type) == code, "a result normalizes to itself")
    _require(normalize(code.lower(), code_type) == code, "case does not matter")
    for other in CodeType:
        if other is not code_type:
            _require(normalize(code, other) is None, "a code has one type")


# Account emails


@dataclass(frozen=True)
class EmailInput:
    """``stored`` is the address ``raw`` spells, "" when it must be refused,
    or None when the builder does not know."""

    raw: str
    stored: str | None


_EMAIL_NAMES: Final = ("sam", "kit.quill", "a", "robin+club", "k1-s_2", "s" * 64)
_EMAIL_DOMAINS: Final = (
    "example.org",
    "mail.example.org",
    "x-1.example",
    "k" * 63 + ".org",
)
_EMAIL_SPACES: Final = ("", " ", "\t", "\u3000", "\u00a0\n", " " * 1_100)
_EMAIL_PIECES: Final = (
    "sam",
    "@",
    ".",
    "example.org",
    "\u017f",  # long s, which NFKC makes an s
    "\u212a",  # Kelvin sign, which lowercases to a k
    "\u0131",  # dotless i
    "\u0130",  # dotted capital I, which lowercases to two characters
    "\u03a3",  # capital sigma, which lowercases by context
    "\ufb00",  # a ligature, which NFKC makes two letters
    "\ufdfa",  # one character NFKC makes eighteen
    "\u0301",
    "\u0315\u0300",
    "\uff0e",  # fullwidth full stop
    "\uff20",  # fullwidth at sign
    "\u2025",  # two dot leader
    "\u200b",
    " ",
    "\x00",
    '"',
    "[127.0.0.1]",
    "xn--",
    "\ud800",
)
# Characters NFKC and lowercasing turn into an ASCII letter.
_EMAIL_FOLDED: Final = {"s": "\u017f", "k": "\u212a"}
# Letters that look like ASCII ones and stay other characters. An address
# with one would be a second Account that reads like another player's.
_EMAIL_LOOKALIKES: Final = (
    "\u0131",  # dotless i
    "\u0430",  # Cyrillic a
    "\u043e",  # Cyrillic o
    "\u0435",  # Cyrillic e
    "\u03bf",  # Greek omicron
    "\u03b1",  # Greek alpha
    "\u00e9",  # e with an acute accent
)
_EMAIL_REPEATS: Final = (1, 1, 1, 2, 63, 64, 254, 255, 1_024, 1_025)


def build_email(reader: Reader) -> EmailInput:
    kind = reader.ConsumeIntInRange(0, 3)
    if kind == 3:
        return EmailInput(reader.ConsumeUnicode(400), None)
    if kind == 2:
        pieces = []
        for _ in range(reader.ConsumeIntInRange(1, 8)):
            piece = (
                reader.ConsumeUnicode(8)
                if _one_in(reader, 6)
                else _pick(reader, _EMAIL_PIECES)
            )
            pieces.append(piece * _pick(reader, _EMAIL_REPEATS))
        return EmailInput("".join(pieces), None)
    if _one_in(reader, 8):
        # On both sides of the longest address that can be stored.
        name, domain = "s" * reader.ConsumeIntInRange(236, 248), "example.org"
    else:
        name, domain = _pick(reader, _EMAIL_NAMES), _pick(reader, _EMAIL_DOMAINS)
    stored = f"{name}@{domain}"
    lookalike = -1
    if _one_in(reader, 4):
        # The place of a letter or digit in the name, or in the domain.
        start, part = _pick(reader, ((len(name) + 1, domain), (0, name)))
        places = [start + at for at, char in enumerate(part) if char.isalnum()]
        lookalike = _pick(reader, tuple(places))
    typed = ""
    for place, char in enumerate(stored):
        if place == lookalike:
            typed += _pick(reader, _EMAIL_LOOKALIKES)
            continue
        style = reader.ConsumeIntInRange(0, 4)
        if style == 4:
            typed += _EMAIL_FOLDED.get(char, char)
            continue
        if style & 1:
            char = char.upper()
        # The fullwidth form of a visible ASCII character.
        typed += chr(ord(char) + 0xFEE0) if style & 2 else char
    before, after = _pick(reader, _EMAIL_SPACES), _pick(reader, _EMAIL_SPACES)
    if lookalike >= 0 or len(stored) > 254:
        stored = ""
    return EmailInput(before + typed + after, stored)


def _is_email(text: str) -> bool:
    try:
        validate_email(text)
    except DjangoValidationError:
        return False
    return True


def check_email(value: EmailInput) -> None:
    raw = value.raw
    normalized = normalize_email_address(raw)
    accepted = not normalized_email_errors(normalized)
    if value.stored == "":
        _require(not accepted, "a look-alike or overlong address is refused")
    elif value.stored is not None:
        _require(normalized == value.stored, "an address gives the one it spells")
        _require(accepted, "an ordinary address is accepted")
        _require(
            is_canonical_email(raw) == raw.strip().isascii(),
            "only an address typed in ASCII names an Account",
        )
    if accepted:
        _require(
            normalize_email_address(normalized) == normalized,
            "an accepted address normalizes to itself",
        )
        _require(
            normalized.isascii()
            and normalized == normalized.strip().lower()
            and len(normalized) <= 254
            and _is_email(normalized),
            "an accepted address is a lowercase ASCII one that can be stored",
        )
    try:
        validate_normalized_email(raw)
    except DjangoValidationError:
        _require(not accepted, "the field takes every accepted address")
    else:
        _require(
            accepted or not _is_email(raw),
            "the field reports what the raw address check does not",
        )
    if is_canonical_email(raw):
        _require(accepted, "a canonical address is accepted")
        _require(
            normalized == raw.strip().lower(),
            "a canonical address differs only in case and outer whitespace",
        )


# A match's start time, in the CSV format and the submission format


_START_TIMES: Final = (
    "2026-11-02T18:30-05:00",
    "2026-11-02T00:00:00.123456789+14:00",
    "2026-11-02T23:59:59-12:00",
    "2026-11-01T18:30-05:00",
    "2026-11-02T18:30",
    "2026-11-02T18:30Z",
    "2026-11-02T24:00-05:00",
    "2026-11-02T18:30+99:59",
    "0001-01-01T00:00+14:00",
    "9999-12-31T23:59-12:00",
    f"{MARKER}T18:30-05:00",
)


def _check_start_time(played_at: datetime | None, played_on: date) -> None:
    if played_at is None:
        return
    _require(played_at.utcoffset() is not None, "a start time has its offset")
    _require(
        MIN_UTC_OFFSET_MINUTES <= offset_minutes(played_at) <= MAX_UTC_OFFSET_MINUTES,
        "a start time's offset can be stored",
    )
    _require(played_at.date() == played_on, "a start time is on the date played")


# The CSV results format


@dataclass(frozen=True)
class CsvInput:
    data: bytes
    game_target: int
    win_by: int
    score_cap: int | None


def _code(code_type: CodeType, random_part: str) -> str:
    check = check_character(code_type.prefix + random_part)
    return format_code(code_type, random_part + check)


PLAYER_CODES: Final = tuple(
    _code(CodeType.PLAYER, part)
    for part in ("7K3MQX9", "4T8WRN2", "0H1ZC5V", "9PJ6GAB")
)
_OTHER_CODES: Final = tuple(
    _code(kind, "7K3MQX9")
    for kind in (CodeType.EVENT, CodeType.CLUB, CodeType.ORGANIZER)
)
_CSV_MAX_ROWS: Final = 5
_CSV_FILE_ERRORS: Final = frozenset(
    {"not_utf8", "malformed", "bad_header", "no_rows", "too_many_rows"}
)
_GAMES: Final = (("11", "4"), ("6", "11"), ("11", "9"))
_CSV_SCORES: Final = ("11", "9", "0", "", "15", "-1", "-0", "9" * 9, "9" * 10, "\u0661")
_CSV_CELLS: Final = (
    "",
    MARKER,
    f'"{MARKER},\r\n"',
    f'"{MARKER}""x"',
    f'"{MARKER}',
    "S",
    "d",
    "SIDEOUT",
    "rally",
    "\u017fideout",
    "2026-11-02",
    "2026-02-30",
    "0000-01-01",
    "9999-12-31",
    "007",
    "1000000",
    MARKER * 30,
    " \u00a0 ",
    *PLAYER_CODES,
    PLAYER_CODES[2].lower().replace("1", "l"),
)


def _csv_row(reader: Reader, columns: tuple[str, ...]) -> list[str]:
    doubles = _one_in(reader, 2)
    cells = {
        "matchType": "D" if doubles else "S",
        "scoreType": _pick(reader, ("SIDEOUT", "RALLY")),
        "event": _pick(reader, ("", MARKER)),
        "date": "2026-11-02",
        "playerA1Id": PLAYER_CODES[0],
        "playerB1Id": PLAYER_CODES[1],
        "playerA2Id": PLAYER_CODES[2] if doubles else "",
        "playerB2Id": PLAYER_CODES[3] if doubles else "",
        "playerA1": _pick(reader, ("", MARKER)),
        "matchNumber": _pick(reader, ("", "7")),
        "playedAt": _pick(reader, _START_TIMES) if _one_in(reader, 3) else "",
    }
    for number, (score_a, score_b) in enumerate(
        _GAMES[: _pick(reader, (1, 3))], start=1
    ):
        cells[f"teamAGame{number}"] = score_a
        cells[f"teamBGame{number}"] = score_b
    row = [cells.get(column, "") for column in columns]
    # Change a few cells, often none, so that some rows still pass.
    for _ in range(reader.ConsumeIntInRange(0, 3)):
        place = reader.ConsumeIntInRange(0, len(row) - 1)
        if _one_in(reader, 4):
            row[place] = reader.ConsumeUnicode(12)
        elif "Game" in columns[place]:
            row[place] = _pick(reader, _CSV_SCORES)
        elif columns[place].endswith("Id") and _one_in(reader, 2):
            row[place] = _pick(reader, _OTHER_CODES)
        else:
            row[place] = _pick(reader, _CSV_CELLS)
    if _one_in(reader, 8):
        row = row[: reader.ConsumeIntInRange(0, len(row))]
    elif _one_in(reader, 8):
        row.append(_pick(reader, ("", MARKER)))
    return row


def build_csv(reader: Reader) -> CsvInput:
    target = _pick(reader, (11, 15, 21))
    win_by = _pick(reader, (2, 1))
    cap = target + reader.ConsumeIntInRange(1, 9) if _one_in(reader, 4) else None
    if _one_in(reader, 8):
        return CsvInput(reader.ConsumeBytes(4_000), target, win_by, cap)
    columns = _pick(reader, (COLUMNS, NUMBERED_COLUMNS, ALL_COLUMNS))
    header = list(columns)
    if _one_in(reader, 8):
        place = reader.ConsumeIntInRange(0, len(header) - 1)
        header[place] = _pick(
            reader, (header[place].upper(), "playerA1OpenId", MARKER, "")
        )
    lines = [header]
    for _ in range(reader.ConsumeIntInRange(1, _CSV_MAX_ROWS + 1)):
        lines.append([] if _one_in(reader, 8) else _csv_row(reader, columns))
    newline = _pick(reader, ("\r\n", "\n", "\r"))
    text = _pick(reader, ("", "\ufeff")) + newline.join(map(",".join, lines))
    return CsvInput(text.encode("utf-8", "surrogatepass"), target, win_by, cap)


def _check_csv_row(row: CsvMatch | CsvRowError) -> None:
    if isinstance(row, CsvRowError):
        _require(bool(row.issues), "a failed row says why")
        for issue in row.issues:
            _require(set(issue.columns) <= set(ALL_COLUMNS), "an issue names columns")
            _require(
                bool(issue.code) and bool(issue.message), "an issue has a code and text"
            )
            _require(MARKER not in issue.message, "no message repeats a cell")
        return
    players = [player.code for player in (*row.team_a, *row.team_b)]
    _require(
        all(normalize(code, CodeType.PLAYER) == code for code in players),
        "a passed row holds canonical codes",
    )
    _require(len(set(players)) == len(players), "a player is in a match once")
    _require(len(row.team_a) == len(row.team_b) > 0, "both teams are the same size")
    _require(bool(row.games), "a passed row has games")
    _require(
        row.match_number is None or 1 <= row.match_number <= 999_999,
        "a match number is in range",
    )
    _check_start_time(row.played_at, row.played_on)


def check_csv(value: CsvInput) -> None:
    try:
        parsed = parse_results_csv(
            value.data,
            game_target=GameTarget(value.game_target),
            win_by=WinBy(value.win_by),
            score_cap=value.score_cap,
            max_rows=_CSV_MAX_ROWS,
        )
    except CsvFileError as error:
        _require(error.code in _CSV_FILE_ERRORS, "a file error has a known code")
        _require(MARKER not in error.message, "no file error repeats a cell")
        return
    _require(1 <= len(parsed.rows) <= _CSV_MAX_ROWS, "the row limit holds")
    _require(
        [row.sequence for row in parsed.rows] == list(range(1, len(parsed.rows) + 1)),
        "rows keep the file's order",
    )
    for row in parsed.rows:
        _check_csv_row(row)


# The partner submission format


@dataclass(frozen=True)
class SubmissionInput:
    """``kind`` is ``single``, ``correction``, or ``bulk``; ``body`` is the
    request body, as JSON text."""

    kind: str
    body: str


_SUBMISSION_FIELDS: Final = (*MatchSubmissionIn.model_fields, "reason", MARKER)
_SUBMISSION_VALUES: Final = (
    None,
    "",
    MARKER,
    f" {MARKER}",
    True,
    0,
    1,
    2,
    3,
    11,
    15,
    21,
    -1,
    10**30,
    11.0,
    0.5,
    "11",
    "singles",
    "doubles",
    "rally",
    "side_out",
    "tournament",
    "2026-11-02",
    "2026-02-30",
    "9999-12-31",
    "2026-11-02T00:00:00",
    "2026-11-02T18:30-05:00",
    *PLAYER_CODES,
)
_TEXT_FIELDS: Final = ("external_id", "location", "event_label", "bracket_label")
_TEXT_VALUES: Final = (
    MARKER,
    "",
    f"{MARKER} ",
    f"{MARKER}\x00",
    f"{MARKER}\ud800",
    MARKER * 60,
    "\U0001d7d9",
)
_OBJECT_KEYS: Final = ("code", "platform_player_id", "team_a", "team_b", MARKER)


def _json_value(reader: Reader, depth: int = 0) -> Any:
    kind = reader.ConsumeIntInRange(0, 7 if depth < 3 else 5)
    if kind == 4:
        return reader.ConsumeUnicode(20)
    if kind == 5:
        return reader.ConsumeFloat()
    if kind == 6:
        return [
            _json_value(reader, depth + 1)
            for _ in range(_pick(reader, (0, 1, 2, 3, 11, 21)))
        ]
    if kind == 7:
        return {
            _pick(reader, _OBJECT_KEYS): _json_value(reader, depth + 1)
            for _ in range(reader.ConsumeIntInRange(0, 3))
        }
    return _pick(reader, _SUBMISSION_VALUES)


def _player_ref(reader: Reader, code: str) -> dict[str, str]:
    if _one_in(reader, 4):
        return {"platform_player_id": f"{MARKER}-{code}"}
    return {"code": code}


def _match_body(reader: Reader) -> dict[str, Any]:
    """A match that would pass, with up to three fields changed."""
    doubles = _one_in(reader, 2)
    refs = [_player_ref(reader, code) for code in PLAYER_CODES]
    games = [
        {"team_a": int(score_a), "team_b": int(score_b)}
        for score_a, score_b in _GAMES[: _pick(reader, (1, 3))]
    ]
    body: dict[str, Any] = {
        "external_id": MARKER,
        "played_on": "2026-11-02",
        "format": "doubles" if doubles else "singles",
        "team_a": [refs[0], refs[2]] if doubles else [refs[0]],
        "team_b": [refs[1], refs[3]] if doubles else [refs[1]],
        "games": games,
    }
    if _one_in(reader, 3):
        body["played_at"] = _pick(reader, _START_TIMES)
    for _ in range(reader.ConsumeIntInRange(0, 3)):
        if _one_in(reader, 4):
            game = games[reader.ConsumeIntInRange(0, len(games) - 1)]
            game[_pick(reader, ("team_a", "team_b"))] = reader.ConsumeIntInRange(-1, 30)
        elif _one_in(reader, 4):
            body[_pick(reader, _TEXT_FIELDS)] = _pick(reader, _TEXT_VALUES)
        elif _one_in(reader, 6):
            del body[_pick(reader, tuple(body))]
        else:
            body[_pick(reader, _SUBMISSION_FIELDS)] = _json_value(reader)
    return body


def build_submission(reader: Reader) -> SubmissionInput:
    kind = _pick(reader, ("single", "correction", "bulk"))
    if _one_in(reader, 10):
        text = reader.ConsumeBytes(4_000).decode("utf-8", "replace")
        return SubmissionInput(kind, text)
    body: Any = _match_body(reader)
    if kind == "bulk":
        items = [body]
        for _ in range(reader.ConsumeIntInRange(0, 3)):
            items.append(
                _json_value(reader) if _one_in(reader, 3) else _match_body(reader)
            )
        body = {"matches": items}
    if _one_in(reader, 12):
        body = _json_value(reader)
    return SubmissionInput(kind, json.dumps(body))


def _check_error_body(body: ErrorResponse | None) -> None:
    """The body can be sent, says what is wrong, and repeats no input."""
    if body is None:
        raise TargetFailure("every refusal has an error body")
    sent = json.dumps(body.model_dump(exclude_none=True)).encode()
    _require(bool(body.errors), "a refusal lists what is wrong")
    _require(MARKER.encode() not in sent, "no error repeats what was sent")


def _team(refs: list[PlayerRefIn] | None) -> list[str]:
    """What stands for each player once OPEN has looked them up."""
    return [
        f"{ref.platform_player_id}"
        if ref.code is None
        else normalize(ref.code, CodeType.PLAYER) or ref.code
        for ref in refs or []
    ]


def _check_match(match: MatchSubmissionIn | PartnerMatchCorrectionIn) -> None:
    if isinstance(match, MatchSubmissionIn):
        _require(
            match.external_id == match.external_id.strip() != ""
            and "\x00" not in match.external_id,
            "an external ID can be stored",
        )
        match.external_id.encode()
    _check_start_time(match.played_at, match.played_on)
    try:
        valid = validate_match(
            format=match.format,
            team_a=_team(match.team_a),
            team_b=_team(match.team_b),
            games=[(game.team_a, game.team_b) for game in match.games],
            played_on=match.played_on,
            best_of=match.best_of,
            game_target=match.game_target,
            scoring_type=match.scoring_type,
            win_by=match.win_by,
            score_cap=match.score_cap,
        )
    except MatchValidationError as error:
        _check_error_body(error_body(error))
        return
    players = (*valid.team_a, *valid.team_b)
    _require(len(set(players)) == len(players), "a player is in a match once")
    _require(len(valid.team_a) == len(valid.team_b) > 0, "both teams are the same size")
    _require(
        all(score >= 0 and a != b for a, b in valid.games for score in (a, b)),
        "every game has a winner",
    )


def _check_bulk_item(item: object, index: int) -> None:
    external_id = _readable_external_id(item)
    try:
        match = _parsed(item, index)
    except NinjaValidationError as error:
        _check_error_body(error_body(error))
        failure = _failure(external_id, error)
        failure.model_dump_json()
        json.dumps(failure.model_dump()).encode()
        return
    _require(match.external_id == external_id, "a parsed item's ID is readable")
    _check_match(match)


_SCHEMAS: Final[dict[str, type[BaseModel]]] = {
    "single": MatchSubmissionIn,
    "correction": PartnerMatchCorrectionIn,
    "bulk": PartnerBulkSubmissionIn,
}


def check_submission(value: SubmissionInput) -> None:
    try:
        body = json.loads(value.body)
    except (ValueError, RecursionError):
        # Not JSON: refused before OPEN's parsers see it.
        return
    try:
        parsed = _SCHEMAS[value.kind].model_validate(body)
    except PydanticValidationError as error:
        _check_error_body(validation_error_body(error.errors(include_url=False)))
        return
    if isinstance(parsed, PartnerBulkSubmissionIn):
        for index, item in enumerate(parsed.matches):
            _check_bulk_item(item, index)
    elif isinstance(parsed, MatchSubmissionIn | PartnerMatchCorrectionIn):
        _check_match(parsed)


# Webhook URLs


# The first of each is used most of the time, so that many URLs still pass.
_URL_SCHEMES: Final = ("https://", "HTTPS://", "http://", "https:/", "//")
_URL_USERS: Final = ("", "user@", "user:pass@", "example.org@", "%40@")
_URL_HOSTS: Final = (
    "example.org",
    "hooks.example.org",
    "EXAMPLE.org.",
    "xn--bcher-kva.example",
    "b\u00fccher.example",
    "a" * 63 + ".example",
    "a" * 64 + ".example",
    "-a.example",
    "8.8.8.8",
    "127.0.0.1",
    "127.1",
    "2130706433",
    "0x7f000001",
    "0x7f.0.0.1",
    "0177.0.0.1",
    "127.0.0.1.",
    "10.0.0.1",
    "169.254.169.254",
    "100.64.0.1",
    "224.0.0.1",
    "\uff11\uff12\uff17.0.0.1",
    "127\u30020\u30020\u30021",
    "\u2460\u2461\u2466.0.0.1",
    "[::1]",
    "[2606:4700:4700::1111]",
    "[::ffff:127.0.0.1]",
    "[::ffff:8.8.8.8]",
    "[64:ff9b::7f00:1]",
    "[64:ff9b::808:808]",
    "[2002:7f00:1::]",
    "[fe80::1%25eth0]",
    "[fd00::1]",
    "[::1",
    "localhost",
    "host.docker.internal",
    "",
)
_URL_PORTS: Final = ("", ":443", ":", ":0443", ":80", ":8443", ":99999", ":\u0664")
_URL_TAILS: Final = (
    "",
    "/",
    "/hook",
    "/hook?token=a%20b",
    "?a=b",
    "/%zz",
    "/%",
    "/a\\b",
    "\\@example.org",
    "/a b",
    "/a\r\nX: y",
    "/\u00e9",
    "#part",
    "/a@b:80/..//",
)


def build_url(reader: Reader) -> str:
    if _one_in(reader, 6):
        return _pick(reader, ("https://", "")) + reader.ConsumeUnicode(300)
    parts = [
        _pick(reader, _URL_SCHEMES) if _one_in(reader, 6) else _URL_SCHEMES[0],
        _pick(reader, _URL_USERS) if _one_in(reader, 6) else _URL_USERS[0],
        _pick(reader, _URL_HOSTS),
        _pick(reader, _URL_PORTS) if _one_in(reader, 4) else _URL_PORTS[0],
        _pick(reader, _URL_TAILS),
    ]
    if _one_in(reader, 3):
        octets = [str(reader.ConsumeIntInRange(0, 255)) for _ in range(4)]
        parts[2] = ".".join(octets)
    if _one_in(reader, 4):
        parts.insert(reader.ConsumeIntInRange(1, 5), reader.ConsumeUnicode(6))
    return "".join(parts)


def _is_public(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped or address.sixtofour or address.teredo:
            return False
        # NAT64: the last 32 bits are the IPv4 address it reaches.
        if address.exploded.startswith("0064:ff9b:0000:0000:0000:0000:"):
            return _is_public(IPv4Address(int(address) & 0xFFFFFFFF))
    return address.is_global and not address.is_multicast


def _reads_as_ipv4(host: str) -> bool:
    """Whether the C library reads ``host`` as an address, short, octal,
    and hexadecimal forms included."""
    try:
        socket.inet_aton(host)
    except OSError:
        return False
    return True


def check_url(value: str) -> None:
    try:
        found = validate_url(value)
    except DestinationRefused:
        return
    _require(value[:8].lower() == "https://", "only https is accepted")
    authority = re.split(r"[/?#]", value[8:], maxsplit=1)[0]
    _require("@" not in authority, "no user info is accepted")
    _require(found.port == 443, "only the https port is accepted")
    for text in (found.host, found.target):
        _require(
            all("!" <= char <= "~" and char != "\\" for char in text),
            "the host and target are visible ASCII with no backslash",
        )
    _require(bool(found.host) and len(found.host) <= 253, "the host has a valid length")
    _require(
        found.target.startswith("/") and "#" not in found.target,
        "the target is a path and query",
    )
    try:
        literal = ip_address(found.host)
    except ValueError:
        _require(found.ip_literal is None, "a name is not reported as an address")
        _require(
            not _reads_as_ipv4(found.host.removesuffix(".")),
            "no other spelling of an address passes as a name",
        )
    else:
        _require(found.ip_literal == literal, "an address is reported as one")
        _require(_is_public(literal), "an address is public")
    again = urlsplit(f"https://{found.host_header}{found.target}")
    _require(again.hostname == found.host, "the host reads the same in a URL")


TARGETS: Final[dict[str, Target[Any]]] = {
    target.name: target
    for target in (
        Target("codes", build_code, check_code),
        Target("email", build_email, check_email),
        Target("csv", build_csv, check_csv),
        Target("submission", build_submission, check_submission),
        Target("url", build_url, check_url),
    )
}
