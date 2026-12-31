"""Builders for the results file preview tests (#760).

``parity`` previews a file, then really uploads and processes it on the same
data, and compares the two reports row by row, and the matches and flags
the preview worked with against the stored ones. Made-up data only.
"""

import csv
import io
from collections.abc import Collection, Iterable, Sequence
from typing import Any
from unittest import mock

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches.csv_format import ALL_COLUMNS
from apps.matches.models import (
    GameTarget,
    Match,
    MatchStatus,
    WinBy,
    open_duplicate_flags,
)
from apps.matches.repeats import DayLedger, LineupDay
from apps.matches.results_files import (
    create_results_file,
    preview_results_file,
    process_results_file,
)
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import Games
from apps.players.models import Player

Row = list[str]
Report = list[dict[str, Any]]


def a_row(
    players: Sequence[Player],
    games: Games,
    number: int | None = None,
    *,
    swapped: bool = False,
    played_on: str = WORKFLOW_PLAYED_ON.isoformat(),
    names: dict[int, str] | None = None,
) -> Row:
    """One match of two or four players, the first half against the second.

    ``swapped`` writes the same match with the teams the other way round.
    ``names`` replaces the name of the player at an index."""
    half = len(players) // 2
    shown = [
        (names or {}).get(index, player.display_name)
        for index, player in enumerate(players)
    ]
    named = list(zip(shown, (player.public_code for player in players), strict=True))
    teams = [named[:half], named[half:]]
    scores = list(games)
    if swapped:
        teams.reverse()
        scores = [(b, a) for a, b in games]
    cells = ["S" if half == 1 else "D", "SIDEOUT", "Made-up round", played_on]
    for team in teams:
        for name, code in team:
            cells += [name, code]
        cells += ["", ""] * (2 - half)
    for game in scores:
        cells += [str(score) for score in game]
    cells += [""] * (10 - 2 * len(scores))
    return [*cells, "" if number is None else str(number)]


def csv_file(rows: Sequence[Sequence[str]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(ALL_COLUMNS)
    writer.writerows(rows)
    return out.getvalue().encode()


def _without_codes(report: Report, codes: Collection[str]) -> Report:
    """``report`` with no code of a match that the upload itself recorded:
    a preview has none to give."""
    cleaned: Report = []
    for row in report:
        issues = []
        for issue in row["issues"]:
            message = issue["message"]
            for code in codes:
                message = message.replace(f" as {code}.", ".")
            issues.append({**issue, "message": message})
        match = None if row["match"] in codes else row["match"]
        cleaned.append({**row, "match": match, "issues": issues})
    return cleaned


def _day_state(ledger: DayLedger) -> tuple[set[frozenset[str]], dict[int, Any]]:
    """The open flags, as the pairs they link, and the added matches by
    sequence, that the preview ended with."""
    flags: set[frozenset[str]] = set()
    added: dict[int, Any] = {}
    for day in ledger._days.values():
        names = {match.pk: str(match.pk) for match in day.stored}
        for match in day.added:
            names[match.pk] = f"row {match.sequence}"
            added[match.sequence] = _facts(match)
        flags |= {
            frozenset({names[newer], names[earlier]})
            for newer, others in day.flagged.items()
            for earlier in others
        }
    return flags, added


def _facts(match: Match) -> tuple[object, ...]:
    return (
        str(match.status),
        match.organizer_trial,
        match.repeat,
        match.fingerprint,
        match.match_number,
        str(match.match_type),
        str(match.rating_format),
        match.event_label,
        match.location,
        match.played_at,
        match.played_at_utc_offset,
    )


def _stored_state(
    ledger: DayLedger, new: Collection[str]
) -> tuple[set[frozenset[str]], dict[int, Any]]:
    """The same as stored once the upload was processed. ``new`` are the
    codes of the matches it recorded."""
    recorded = list(Match.objects.filter(public_code__in=new))
    names = {
        match.pk: str(match.pk) for day in ledger._days.values() for match in day.stored
    } | {match.pk: f"row {match.sequence}" for match in recorded}
    flags = {
        frozenset({names[flag.match_id], names[flag.duplicate_of_id or 0]})
        for flag in open_duplicate_flags()
        .filter(match__in=names, duplicate_of__in=names)
        .exclude(match__status=MatchStatus.VOIDED)
        .exclude(duplicate_of__status=MatchStatus.VOIDED)
    }
    return flags, {match.sequence: _facts(match) for match in recorded}


def parity(
    member: User,
    event: Event,
    content: bytes,
    *,
    game_target: int = GameTarget.ELEVEN,
    win_by: int = WinBy.TWO,
    score_cap: int | None = None,
    location: str = "",
) -> tuple[str, Report]:
    """The upload's error and report, after checking that the preview gave
    the same."""
    options: dict[str, Any] = {
        "account": member,
        "event": event,
        "content": content,
        "game_target": game_target,
        "win_by": win_by,
        "score_cap": score_cap,
        "location": location,
    }
    before = set(Match.objects.values_list("public_code", flat=True))

    ledgers: list[DayLedger] = []
    load = DayLedger.load

    def loaded(days: Iterable[LineupDay]) -> DayLedger:
        ledgers.append(load(days))
        return ledgers[-1]

    with mock.patch.object(DayLedger, "load", loaded):
        preview = preview_results_file(**options)

    assert set(Match.objects.values_list("public_code", flat=True)) == before
    results_file = create_results_file(**options)
    process_results_file(results_file.pk)
    results_file.refresh_from_db()
    recorded = set(Match.objects.values_list("public_code", flat=True)) - before
    assert preview.error_code == results_file.error_code
    assert preview.report == _without_codes(results_file.report, recorded)
    for ledger in ledgers:
        assert _day_state(ledger) == _stored_state(ledger, recorded)
    return results_file.error_code, results_file.report


def results(report: Report) -> list[str]:
    return [row["result"] for row in report]


def held(report: Report) -> list[bool]:
    return [
        any(warning["code"] == "possible_duplicate" for warning in row["warnings"])
        for row in report
    ]
