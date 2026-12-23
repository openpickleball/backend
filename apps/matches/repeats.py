"""Is a match the same one again, or another one (#712, ADR 0148)?

Two teams may play each other twice in one day. This module is the one
place that decides whether a new match repeats an earlier one, for every
path that writes a match: ``record_match`` (``plan_repeat``), ``edit_match``
(``plan_correction``), and a restored or corrected void
(``plan_restore``). No caller decides it itself. It is a security-sensitive
area (hard rule 8): a way to count one match twice is a security bug.

It only reads. A caller that writes holds the lineup's advisory lock
(``services.lock_draft``), so what it reads cannot change before its
commit. The partner bulk check calls it without the lock, so its answer
may be stale by the time the match is submitted. So does the preview of a
results file (#760), which records nothing: its claims carry a
``DayLedger``, the matches of every lineup and date of the file read at
once, plus the matches the file would add. The rule code is the same.

Words. The draft is the match being written. An earlier match is a live
one (not voided) with the same two teams, in either order, and date. It is
*exact* when the scores are equal too (equal fingerprints), else *near*. A
*player report* has no Event and no Club, and comes from an Account
(``Match.is_player_report``). Every other match is *trusted*. A report is
*told again* while an open flag links it to a trusted match with the same
scores, its *twin* (``models.told_again_q``): the two are one match, told
twice, and the twin stands for both. So such a report refuses no trusted
sender's match, and each match with its scores becomes its twin too.

The rule. One sender may say that two matches are two: an application by
two external IDs, an Organizer by two match numbers or by listing both in
one results file, a player by naming the earlier report
(``separate_from``). Nobody's word makes another sender's match a second
one, because two senders may report one match. So, for one lineup and
date, trusted senders together never make more matches count than one of
them reported, and a report never adds a match whose scores a counting
trusted match already has.

A missing flag is not a lasting decision. It says only that the two
matches were no copies when the later one was written, and the scores, a
twin, or a dispute may change after that. So a correction asks again when
it makes two matches equal that were not, unless a vouch said that they
are two (``plan_correction``).

A dispute comes before every word. No rule here clears a flag against a
disputed match, or keeps one from being made, whoever sent either match:
only a vouch, the end of the dispute, or the hold period does. A score that
a dispute took away comes back no easier: whoever sends it again, no word
clears it against another match of that day. The two are held, or the equal
one is refused. What a dispute took away is read from each match's whole
correction chain (``disputed_away``): the disputed version may have had
another date or player, or kept its scores at first. Both are one check,
``_Day.word_applies``, and every rule that clears or skips a flag goes
through it. A report that yields to a trusted match is no exception: the
two are flagged.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from functools import cached_property

from django.db.models import Q, QuerySet, prefetch_related_objects
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchParticipant,
    MatchStatus,
    Team,
    open_duplicate_flags,
)
from apps.matches.permissions import dispute_settled, plays_in_chain

# ``after.rule`` of the ``match.flag_resolve`` event of a hold that ended
# because the sender of one match sent the other one too (``restated_flags``).
# ``after.match`` is the sender's own match.
SENT_SEPARATELY_RULE = "sent_separately"
# The same for a hold that ended because both matches were vouched for.
VOUCHED_RULE = "vouched"


class RepeatHint(StrEnum):
    """What an Organizer can do about a refused row of its results file."""

    # The row has no match number. Two matches with the same scores need one
    # each.
    ADD_NUMBERS = "add_numbers"
    # The Organizer already used the row's number, for other scores.
    NUMBER_USED = "number_used"
    # The file does not list every match that was sent with these scores.
    LIST_ALL = "list_all"


@dataclass(frozen=True)
class FileRow:
    """One match row of a results file: its number, if any, and the
    fingerprint of its match."""

    match_number: int | None
    fingerprint: str


@dataclass(frozen=True)
class Claim:
    """The match being written, as its sender describes it."""

    match: Match
    keys_a: tuple[int, ...]
    keys_b: tuple[int, ...]
    # The Account that writes the match, by row id: the submitter, or who
    # corrects or restores it. None for an application's own call.
    acting: int | None
    # A trusted match that counts on its sender's word: not a trial match,
    # and not one that repeats a result resting on its players (#558).
    counts_at_once: bool = False
    # The OPEN Codes a player named. Any text; what does not fit is ignored.
    separate_from: frozenset[str] = frozenset()
    # Every parsed row of the results file with this lineup and date, the
    # draft's own included.
    file_rows: tuple[FileRow, ...] = ()
    # The match a correction or a restored match replaces. Its sender's word
    # is the one that counts, whoever writes the draft.
    replaces: Match | None = None
    # What is stored for this lineup and date, read before, and the matches
    # a previewed file would add (#760). Without one the rules read the
    # database.
    ledger: "DayLedger | None" = None

    @property
    def lineup_day(self) -> "LineupDay":
        return (
            frozenset({frozenset(self.keys_a), frozenset(self.keys_b)}),
            self.match.played_on,
        )

    @property
    def trusted(self) -> bool:
        return not self.match.is_player_report


@dataclass(frozen=True)
class RepeatPlan:
    """What to do with a claim: refuse it, or record it."""

    # The earlier match the claim repeats, or None to record it.
    refused_by: Match | None = None
    hint: RepeatHint | None = None
    # The earlier matches it may repeat. Each gets a possible duplicate flag.
    holds: tuple[Match, ...] = ()
    # ``Match.repeat`` and ``Match.another_match`` of the new match.
    repeat: int = 0
    another_match: bool = False
    # Every exact earlier match, oldest first.
    exact: tuple[Match, ...] = ()
    # The row ids of those that are reports told again.
    told_again: frozenset[int] = frozenset()


def sender_key(match: Match) -> tuple[str, int] | None:
    """Who vouches with its name that ``match`` was played: an application,
    or the Organizer of an Event, whichever member sent it. None for a
    player report and a legacy club-only match."""
    if match.submitted_by_application_id is not None:
        return ("application", match.submitted_by_application_id)
    if match.event_id is not None:
        return ("event", match.event_id)
    return None


def stored_lineup(pk: int) -> tuple[frozenset[frozenset[int]], date | None]:
    """The stored teams (in either order) and date of match ``pk``. A match
    with no participants has no teams. ``record_match()`` never makes one."""
    played_on: date | None = (
        Match.objects.filter(pk=pk).values_list("played_on", flat=True).first()
    )
    teams: dict[str, set[int]] = {}
    for player_id, team in MatchParticipant.objects.filter(match_id=pk).values_list(
        "player_id", "team"
    ):
        teams.setdefault(team, set()).add(player_id)
    return frozenset(frozenset(players) for players in teams.values()), played_on


def same_day_chain(pk: int) -> list[int]:
    """``pk`` and the matches it corrects, newest first, back to the first
    step whose teams (in either order) or date differ from ``pk``'s.

    Those are one match, corrected, so what was decided for one was decided
    for all. A match with no participants has no earlier step (fail
    closed). ``corrects``, teams, and dates never change, so no lock is
    needed to read them.
    """
    lineup = stored_lineup(pk)
    chain = [pk]
    while lineup[0]:
        previous: int | None = (
            Match.objects.filter(pk=chain[-1])
            .values_list("corrects_id", flat=True)
            .first()
        )
        if previous is None or previous in chain or stored_lineup(previous) != lineup:
            break
        chain.append(previous)
    return chain


def same_day_matches(match: Match) -> list[Match]:
    """The other live matches with the stored teams and date of ``match``,
    oldest first."""
    teams, played_on = stored_lineup(match.pk)
    if len(teams) != 2 or played_on is None:
        return []
    team_a, team_b = teams
    return [
        other
        for other in live_matches(tuple(team_a), tuple(team_b), played_on)
        if other.pk != match.pk
    ]


def live_matches(
    team_a: Sequence[int], team_b: Sequence[int], played_on: date
) -> list[Match]:
    """Matches that are not voided, with the same two teams (in either
    order) and date, oldest first."""
    return _of_lineup(
        Match.objects.exclude(status=MatchStatus.VOIDED), team_a, team_b, played_on
    )


def _of_lineup(
    matches: QuerySet[Match],
    team_a: Sequence[int],
    team_b: Sequence[int],
    played_on: date,
) -> list[Match]:
    """Those of ``matches`` with the two teams, in either order, and date,
    oldest first."""
    lineup = frozenset({frozenset(team_a), frozenset(team_b)})
    candidates = (
        matches.filter(played_on=played_on, participants__player_id=team_a[0])
        .distinct()
        .order_by("created_at", "pk")
        .prefetch_related("participants")
    )
    return [candidate for candidate in candidates if _teams(candidate) == lineup]


def _teams(match: Match) -> frozenset[frozenset[int]]:
    """The two teams of ``match``, in either order. Load it with its
    participants."""
    teams: dict[str, set[int]] = {Team.A: set(), Team.B: set()}
    for participant in match.participants.all():
        teams.setdefault(participant.team, set()).add(participant.player_id)
    return frozenset(frozenset(members) for members in teams.values())


@dataclass(frozen=True)
class DisputedScore:
    """A score that a dispute took away from a match, as it would read in
    the day's lineup."""

    # The disputed version, and every version of that match.
    version: Match
    chain: frozenset[int]
    fingerprint: str


def _whole_chains(matches: Sequence[Match]) -> list[list[Match]]:
    """The whole correction chain of each of ``matches``, oldest first,
    whatever teams and date its versions have. A chain of one is left out
    unless its match is voided: no dispute can have ended against it."""
    if not any(
        match.corrects_id is not None or match.status == MatchStatus.VOIDED
        for match in matches
    ):
        return []
    found = {match.pk: match for match in matches}
    frontier = set(found)
    while frontier:
        older = {found[pk].corrects_id for pk in frontier} - {None}
        linked = Match.objects.filter(Q(pk__in=older) | Q(corrects__in=frontier))
        new = {match.pk: match for match in linked if match.pk not in found}
        found |= new
        frontier = set(new)
    newer = {match.corrects_id: match for match in found.values()}
    chains: list[list[Match]] = []
    for match in found.values():
        if match.corrects_id is None:
            chain = [match]
            while (after := newer.get(chain[-1].pk)) is not None:
                chain.append(after)
            if len(chain) > 1 or match.status == MatchStatus.VOIDED:
                chains.append(chain)
    return chains


def _ended_disputes(pks: Iterable[int]) -> set[int]:
    """Those of the matches with these row ids that had a dispute which
    ended, and not by being withdrawn.

    Read from the audit log, as ``dispute_settled`` does, since a match's
    status says nothing once its dispute ends: the status left disputed by a
    settlement, a correction, a void, or the expiry, or a dispute of the
    match's void ended.
    """
    return {
        int(pk)
        for pk in AuditEvent.objects.filter(
            target_content_type__app_label=Match._meta.app_label,
            target_content_type__model=Match._meta.model_name,
            target_object_id__in=[str(pk) for pk in pks],
        )
        .filter(
            Q(before__status=MatchStatus.DISPUTED.value)
            & ~Q(after__status=MatchStatus.DISPUTED.value)
            & ~Q(action=AuditAction.MATCH_DISPUTE_WITHDRAW)
            | Q(
                action__in=(
                    AuditAction.MATCH_VOID_DISPUTE_OUTCOME,
                    AuditAction.MATCH_VOID_DISPUTE_EXPIRE,
                )
            )
        )
        .values_list("target_object_id", flat=True)
    }


def _in_lineup(
    match: Match, team_a: Sequence[int], team_b: Sequence[int], played_on: date
) -> set[str]:
    """The fingerprints that ``match``'s scores would have for these teams
    and this date.

    Each of its teams is the one it shares more players with, so swapped
    teams and a corrected player read right. Both ways when that does not
    tell.
    """
    from apps.matches.services import match_fingerprint

    teams: dict[str, set[int]] = {Team.A: set(), Team.B: set()}
    for participant in match.participants.all():
        teams[participant.team].add(participant.player_id)
    first, second = set(team_a), set(team_b)
    same = len(teams[Team.A] & first) + len(teams[Team.B] & second)
    swapped = len(teams[Team.A] & second) + len(teams[Team.B] & first)
    games = [
        (game.team_a_score, game.team_b_score)
        for game in sorted(match.games.all(), key=lambda game: game.game_number)
    ]
    readings = []
    if same >= swapped:
        readings.append(games)
    if swapped >= same:
        readings.append([(b, a) for a, b in games])
    return {
        match_fingerprint(tuple(team_a), tuple(team_b), played_on, reading)
        for reading in readings
    }


def disputed_away(
    matches: Sequence[Match],
    team_a: Sequence[int],
    team_b: Sequence[int],
    played_on: date,
) -> list[DisputedScore]:
    """The scores that a dispute took away from ``matches``, the live and
    the voided ones of one lineup and date.

    Each match is read as its whole correction chain, since the disputed
    version may have had another date or player. A version's score was taken
    away when that version was disputed, its dispute was not withdrawn, and
    the score does not stand now: the chain's last version is voided, has
    other scores, or left this lineup and date. A day with no voided match
    and no correction costs no query.
    """
    chains = _whole_chains(matches)
    if not chains:
        return []
    disputed = _ended_disputes(match.pk for chain in chains for match in chain)
    if not disputed:
        return []
    here = {match.pk for match in matches}
    chains = [chain for chain in chains if any(m.pk in disputed for m in chain)]
    prefetch_related_objects(
        [match for chain in chains for match in chain], "participants", "games"
    )
    return [
        DisputedScore(version, frozenset(m.pk for m in chain), fingerprint)
        for chain in chains
        for version in chain
        if version.pk in disputed
        for fingerprint in _in_lineup(version, team_a, team_b, played_on)
        if not (
            chain[-1].status != MatchStatus.VOIDED
            and chain[-1].pk in here
            and fingerprint in _in_lineup(chain[-1], team_a, team_b, played_on)
        )
    ]


def _voided_before(pk: int, other: Match) -> bool:
    """True when match ``pk`` was already voided when ``other`` was recorded,
    and for a voided match with no Audit Event that says when."""
    if not Match.objects.filter(pk=pk, status=MatchStatus.VOIDED).exists():
        return False
    voided_at = (
        AuditEvent.objects.filter(
            target_content_type__app_label=Match._meta.app_label,
            target_content_type__model=Match._meta.model_name,
            target_object_id=str(pk),
            after__status=MatchStatus.VOIDED.value,
        )
        .order_by("pk")
        .values_list("created_at", flat=True)
        .first()
    )
    return voided_at is None or voided_at <= other.created_at


def exact_matches(fingerprint: str) -> list[Match]:
    """Matches that are not voided with this fingerprint, oldest first."""
    if not fingerprint:
        return []
    return list(
        Match.objects.filter(fingerprint=fingerprint)
        .exclude(status=MatchStatus.VOIDED)
        .order_by("created_at", "pk")
    )


def next_repeat(exact: Sequence[Match]) -> int:
    return max((match.repeat for match in exact), default=-1) + 1


def _told_again(open_flags: Iterable[MatchFlag]) -> frozenset[int]:
    """The row ids of the reports told again (``models.told_again_q``), by
    every open flag of their day."""
    return frozenset(flag.twins[0].pk for flag in open_flags if flag.twins is not None)


# Two teams, in either order, by their players' row ids, and a date played.
type LineupDay = tuple[frozenset[frozenset[int]], date]

# The row id of the first match a ledger adds. A made-up id is negative, so
# no stored match has it, and each next one is higher, as in a table.
_FIRST_MADE_UP_ID = -1_000_000_000


def _made_up(match: Match) -> bool:
    """True for a match that a ``DayLedger`` added."""
    return match.pk is not None and match.pk < 0


@dataclass
class _LedgerDay:
    """One lineup and date of a ``DayLedger``."""

    # The matches in any status, oldest first: the stored ones, then the
    # added ones.
    stored: list[Match] = field(default_factory=list)
    added: list[Match] = field(default_factory=list)
    # The open possible duplicate flags: the newer match's row id, and those
    # of the earlier matches it is flagged with. Ids alone, since a file can
    # make a million pairs.
    flagged: dict[int, frozenset[int]] = field(default_factory=dict)
    # The reports told again, by those flags. No refused row ends the flag
    # between a report and its twin, so this only grows.
    told_again: frozenset[int] = frozenset()
    # The flags a refused row settled, each with the sender's own match.
    settled: list[tuple[MatchFlag, Match]] = field(default_factory=list)
    # Whether a dispute on one of its matches, or a version of one, ended.
    disputed: bool = False
    # The scores that a dispute took away, once read.
    disputed_away: list[DisputedScore] | None = None

    def flag(self, match: Match, earlier: Iterable[Match]) -> None:
        """Open a flag between ``match`` and each of ``earlier``."""
        self.flagged[match.pk] = frozenset(other.pk for other in earlier)
        self.told_again |= _told_again(
            _unsaved_flag(match, other)
            for other in earlier
            if other.fingerprint == match.fingerprint
        )

    def newer_of(self, one: Match, other: Match) -> Match | None:
        """The one of the two that has the open flag between them, if there
        is one."""
        if other.pk in self.flagged.get(one.pk, ()):
            return one
        return other if one.pk in self.flagged.get(other.pk, ()) else None


def _unsaved_flag(match: Match, earlier: Match) -> MatchFlag:
    return MatchFlag(
        match=match, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )


class DayLedger:
    """The matches of each lineup and date of one results file, read at
    once, plus the matches the file would add (#760).

    A preview judges each row against the rows before it, which are not
    stored. ``add`` and ``settle`` say what recording a row, or refusing it,
    would have changed, in memory only: nothing here is ever written. A
    ``Claim`` that carries one is judged by the same rules as any other.

    The number of queries does not grow with the rows, except on a day with
    a dispute that ended. Read without a lock, so it may be stale by the
    time the file is uploaded.
    """

    def __init__(self) -> None:
        self._days: dict[LineupDay, _LedgerDay] = {}
        # The whole correction chain of each stored match that has one.
        self._chains: dict[int, frozenset[int]] = {}
        self._played: dict[int, set[int]] = {}
        self._next_id = _FIRST_MADE_UP_ID

    @classmethod
    def load(cls, days: Iterable[LineupDay]) -> "DayLedger":
        """Read what is stored for ``days``. A claim on any other day is a
        ``KeyError``."""
        ledger = cls()
        ledger._days = {day: _LedgerDay() for day in days}
        day_of: dict[int, _LedgerDay] = {}
        found: dict[int, Match] = {}
        played_in = MatchParticipant.objects.filter(
            # One player of each lineup is enough: its teams are compared.
            player_id__in={min(map(min, teams)) for teams, _ in ledger._days}
        )
        for match in (
            Match.objects.filter(
                played_on__in={played_on for _, played_on in ledger._days},
                pk__in=played_in.values("match_id"),
            )
            .order_by("created_at", "pk")
            .prefetch_related("participants")
        ):
            day = ledger._days.get((_teams(match), match.played_on))
            if day is not None:
                day.stored.append(match)
                day_of[match.pk], found[match.pk] = day, match
        live = [pk for pk, match in found.items() if match.status != MatchStatus.VOIDED]
        flagged: dict[int, list[Match]] = {}
        for newer, earlier in (
            open_duplicate_flags()
            .filter(match__in=live, duplicate_of__in=live)
            .values_list("match_id", "duplicate_of_id")
        ):
            if day_of[newer] is day_of[earlier]:
                flagged.setdefault(newer, []).append(found[earlier])
        for newer, others in flagged.items():
            day_of[newer].flag(found[newer], others)
        chains = [
            frozenset(match.pk for match in chain)
            for chain in _whole_chains(list(found.values()))
        ]
        ended = _ended_disputes(pk for chain in chains for pk in chain)
        for chain in chains:
            ledger._chains.update(dict.fromkeys(chain, chain))
            if chain & ended:
                for pk in chain & day_of.keys():
                    day_of[pk].disputed = True
        return ledger

    def matches(self, claim: Claim) -> list[Match]:
        """The matches of the claim's lineup and date in any status, oldest
        first."""
        day = self._days[claim.lineup_day]
        return [*day.stored, *day.added]

    def flagged(self, claim: Claim, one: Match, other: Match) -> bool:
        return self._days[claim.lineup_day].newer_of(one, other) is not None

    def flag(self, claim: Claim, one: Match, other: Match) -> MatchFlag | None:
        """The open flag between two matches of the claim's day, unsaved."""
        newer = self._days[claim.lineup_day].newer_of(one, other)
        if newer is None:
            return None
        return _unsaved_flag(newer, other if newer is one else one)

    def told_again(self, claim: Claim) -> frozenset[int]:
        return self._days[claim.lineup_day].told_again

    def settled(self, claim: Claim) -> list[tuple[MatchFlag, Match]]:
        return self._days[claim.lineup_day].settled

    def disputed_away(self, claim: Claim) -> list[DisputedScore]:
        """``disputed_away`` for the claim's day, read once. Only a stored
        match had a dispute."""
        day = self._days[claim.lineup_day]
        if not day.disputed:
            return []
        if day.disputed_away is None:
            day.disputed_away = disputed_away(
                day.stored, claim.keys_a, claim.keys_b, claim.match.played_on
            )
        return day.disputed_away

    def plays_in(self, account_pk: int, match: Match) -> bool:
        """Whether the Account's Player played in a match of the ledger, with
        one query for all the stored ones. False for an added match."""
        return match.pk in self._played_by(account_pk)

    def plays_in_chain(self, account_pk: int, match: Match) -> bool:
        """``permissions.plays_in_chain`` for a stored match, from the same
        query."""
        chain = self._chains.get(match.pk, frozenset({match.pk}))
        return not chain.isdisjoint(self._played_by(account_pk))

    def _played_by(self, account_pk: int) -> set[int]:
        if account_pk not in self._played:
            stored = {match.pk for day in self._days.values() for match in day.stored}
            self._played[account_pk] = set(
                MatchParticipant.objects.filter(
                    match_id__in=stored.union(*self._chains.values()),
                    player__account_id=account_pk,
                ).values_list("match_id", flat=True)
            )
        return self._played[account_pk]

    def add(self, claim: Claim, holds: Sequence[Match]) -> None:
        """Add the claim's match as recorded, with an open flag for each
        match in ``holds``. Set its status first."""
        day, match = self._days[claim.lineup_day], claim.match
        match.pk, self._next_id = self._next_id, self._next_id + 1
        match.created_at = timezone.now()
        day.added.append(match)
        if holds:
            day.flag(match, holds)

    def settle(self, claim: Claim, settled: Iterable[tuple[MatchFlag, Match]]) -> None:
        """End the holds a refused claim answers, as
        ``workflow.settle_restated`` does."""
        day = self._days[claim.lineup_day]
        for flag, mine in settled:
            day.flagged[flag.match_id] -= {flag.duplicate_of_id}
            day.settled.append((flag, mine))

    def held(self) -> list[Match]:
        """The added matches that an open flag holds, as
        ``workflow.held_condition`` reads it for stored ones."""
        return [match for day in self._days.values() for match in _held(day)]


def _held(day: _LedgerDay) -> list[Match]:
    matches = {match.pk: match for match in (*day.stored, *day.added)}
    held: dict[int, Match] = {}
    for newer, others in day.flagged.items():
        for earlier in others:
            # An added match is newer than every stored one, so a stored
            # one's flags hold no added match.
            for pk, because_of in ((newer, earlier), (earlier, newer)):
                if (
                    pk < 0
                    and pk not in held
                    and MatchFlag.holds(
                        matches[pk], matches[because_of], told_again=day.told_again
                    )
                ):
                    held[pk] = matches[pk]
    return list(held.values())


@dataclass
class _Day:
    """The live matches of one lineup and date, and their open flags.

    Without the match the claim replaces. That one is still live while its
    correction is planned, so it is still read as a report's twin: a report
    told again before a correction stays so when the scores do.
    """

    claim: Claim
    live: list[Match] = field(init=False)
    _all: list[Match] = field(init=False)
    _voided: list[Match] = field(init=False)
    # The pairs whose flag counts as resolved.
    _cleared: set[frozenset[int]] = field(init=False, default_factory=set)

    def __post_init__(self) -> None:
        self._all, self._voided = [], []
        ledger = self.claim.ledger
        for match in (
            ledger.matches(self.claim)
            if ledger is not None
            else _of_lineup(
                Match.objects.all(),
                self.claim.keys_a,
                self.claim.keys_b,
                self.claim.match.played_on,
            )
        ):
            voided = match.status == MatchStatus.VOIDED
            (self._voided if voided else self._all).append(match)
        self.live = [match for match in self._all if not self._replaced(match)]

    def _replaced(self, match: Match) -> bool:
        replaces = self.claim.replaces
        return replaces is not None and match.pk == replaces.pk

    @cached_property
    def exact(self) -> list[Match]:
        # By fingerprint alone: it already holds the lineup and the date.
        fingerprint = self.claim.match.fingerprint
        if self.claim.ledger is not None:
            return [
                match
                for match in self.live
                if fingerprint and match.fingerprint == fingerprint
            ]
        return [
            match for match in exact_matches(fingerprint) if not self._replaced(match)
        ]

    @cached_property
    def near(self) -> list[Match]:
        exact = {match.pk for match in self.exact}
        return [match for match in self.live if match.pk not in exact]

    @cached_property
    def open_flags(self) -> dict[frozenset[int], MatchFlag]:
        """The stored open possible duplicate flag of each pair of live
        matches. Ask ``flag`` or ``flagged``, which know the ledger's too."""
        pks = [match.pk for match in self._all]
        return {
            frozenset({flag.match_id, flag.duplicate_of_id or 0}): flag
            for flag in MatchFlag.objects.filter(
                reason=FlagReason.POSSIBLE_DUPLICATE,
                resolved_at__isnull=True,
                match__in=pks,
                duplicate_of__in=pks,
            ).select_related("match", "duplicate_of")
        }

    def clear(self, cleared: MatchFlag) -> None:
        """Judge what follows as if ``cleared`` were resolved."""
        self._cleared.add(frozenset({cleared.match_id, cleared.duplicate_of_id or 0}))

    def flagged(self, one: Match, other: Match) -> bool:
        pair = frozenset({one.pk, other.pk})
        if pair in self._cleared:
            return False
        if self.claim.ledger is not None:
            return self.claim.ledger.flagged(self.claim, one, other)
        return pair in self.open_flags

    def flag(self, one: Match, other: Match) -> MatchFlag | None:
        """The open possible duplicate flag between two live matches."""
        if not self.flagged(one, other):
            return None
        if self.claim.ledger is not None:
            return self.claim.ledger.flag(self.claim, one, other)
        return self.open_flags[frozenset({one.pk, other.pk})]

    @cached_property
    def told_again(self) -> frozenset[int]:
        """The row ids of the reports told again (``models.told_again_q``)."""
        if self.claim.ledger is not None:
            return self.claim.ledger.told_again(self.claim)
        return _told_again(self.open_flags.values())

    def told(self, fingerprint: str) -> list[Match]:
        """The live matches with these scores that can each count: all but
        the reports told again."""
        return [
            match
            for match in self.live
            if match.fingerprint == fingerprint and match.pk not in self.told_again
        ]

    @cached_property
    def _can_count(self) -> Counter[str]:
        """How many matches ``told`` gives for each fingerprint, counted once
        for the day."""
        return Counter(
            match.fingerprint for match in self.live if match.pk not in self.told_again
        )

    @cached_property
    def _file(self) -> Counter[str]:
        return Counter(row.fingerprint for row in self.claim.file_rows)

    def in_file(self, earlier: Match) -> bool:
        """True when the claim's file lists ``earlier`` too.

        It must list as many matches with those scores as can count, or one
        row would speak for two matches.
        """
        listed = self._file[earlier.fingerprint] if earlier.fingerprint else 0
        return 0 < self._can_count[earlier.fingerprint] <= listed

    @property
    def _word(self) -> Match:
        """The match whose sender's word counts."""
        return self.claim.replaces or self.claim.match

    @cached_property
    def _disputed_away(self) -> list[DisputedScore]:
        if self.claim.ledger is not None:
            scores = self.claim.ledger.disputed_away(self.claim)
        else:
            scores = disputed_away(
                [*self._all, *self._voided],
                self.claim.keys_a,
                self.claim.keys_b,
                self.claim.match.played_on,
            )
        return [taken for taken in scores if not self._undoes_void(taken)]

    def _undoes_void(self, taken: DisputedScore) -> bool:
        """True when the claim restores the voided match ``taken`` is of, with
        the scores it was voided with: that is how its void is undone."""
        replaces = self.claim.replaces
        return (
            replaces is not None
            and replaces.status == MatchStatus.VOIDED
            and replaces.pk in taken.chain
            and replaces.fingerprint == self.claim.match.fingerprint
        )

    def _had_scores_before(self, match: Match, taken: Match) -> bool:
        """True when ``match`` was recorded with its scores before ``taken``
        was, and stood then: it is a match of its own, not that score sent
        again. A restored match that was voided already did not stand."""
        if _made_up(match):
            # Newer than every stored match.
            return False
        replaces = self.claim.replaces
        if match.pk is not None:
            pks = same_day_chain(match.pk)
        else:
            pks = [] if replaces is None else same_day_chain(replaces.pk)
        scores = dict(Match.objects.filter(pk__in=pks).values_list("pk", "fingerprint"))
        for pk in pks:
            if scores[pk] != match.fingerprint:
                return False
            if pk < taken.pk:
                return not _voided_before(pk, taken)
        return False

    def _brings_back(self, one: Match, beside: Match) -> bool:
        """True when ``one`` has a score that a dispute took away, whoever
        sent either. A dispute of a player's report says so of a trusted
        match only when ``beside`` is what corrected the report: else one
        player who disputes a report could hold an Organizer's results."""
        if not self._disputed_away:
            return False
        replaces = self.claim.replaces
        other = beside.pk if beside.pk or replaces is None else replaces.pk
        return any(
            taken.fingerprint == one.fingerprint
            and (
                one.is_player_report
                or not taken.version.is_player_report
                or other in taken.chain
            )
            and not self._had_scores_before(one, taken.version)
            for taken in self._disputed_away
        )

    def word_applies(self, earlier: Match, match: Match | None = None) -> bool:
        """Whether anything but a vouch may say that ``earlier`` and
        ``match`` (by default the claim's) are two matches.

        Not while one of them is disputed, and not when one brings back a
        score that a dispute took away. Every rule that clears a flag, or
        keeps one from being made, asks this first. When it is False the two
        are flagged, or the equal one is refused.
        """
        match = match or self.claim.match
        return (
            MatchStatus.DISPUTED not in (earlier.status, match.status)
            and not self._brings_back(match, earlier)
            and not self._brings_back(earlier, match)
        )

    @cached_property
    def _sender(self) -> tuple[str, int] | None:
        return sender_key(self._word)

    def own(self, earlier: Match) -> bool:
        return self._sender is not None and self._sender == sender_key(earlier)

    def own_disputed(self, earlier: Match) -> bool:
        return self.own(earlier) and earlier.status == MatchStatus.DISPUTED

    def two_by_word(self, earlier: Match) -> bool:
        """True when the claim's sender said that the claim and its own
        ``earlier`` match are two matches, whatever their scores."""
        match = self._word
        if not self.own(earlier) or not self.word_applies(earlier):
            return False
        if match.submitted_by_application_id is not None:
            return bool(
                match.external_id
                and earlier.external_id
                and match.external_id != earlier.external_id
            )
        return (
            match.match_number is not None
            and earlier.match_number is not None
            and match.match_number != earlier.match_number
        )

    def near_by_word(self, earlier: Match) -> bool:
        """``two_by_word`` for an earlier match with other scores, which an
        Organizer also says by sending both in one file."""
        match = self.claim.match
        if not self.word_applies(earlier):
            return False
        if self.two_by_word(earlier):
            return True
        if match.submitted_by_application_id is not None or match.event_id is None:
            return False
        if self.own(earlier):
            return (
                match.submission_batch_id is not None
                and match.submission_batch_id == earlier.submission_batch_id
            ) or self.in_file(earlier)
        # Another sender's match: the file lists it as one of the
        # Organizer's own, so it holds nothing. A report only when it
        # stands for the file's row with its scores, by refusing that row.
        # Else the row is recorded as a match of its own, so the report is
        # no match of the file's, whatever its scores become.
        return (
            self.claim.counts_at_once
            and self.in_file(earlier)
            and not self.steps_aside(earlier)
        )

    def steps_aside(self, earlier: Match) -> bool:
        """True when ``earlier`` is a player report that does not refuse the
        claim with its scores: the claim is recorded beside it, as its twin,
        and the report never counts as well."""
        return self.claim.trusted and (
            earlier.pk in self.told_again or self.yields(earlier)
        )

    def yields(self, earlier: Match) -> bool:
        """True when ``earlier`` is a player report with no twin yet that the
        players have not settled, so the claim comes before it.

        Never for an Account that plays in it (#596), whoever sent the match
        it writes, and not for a direct match whose players dispute the
        report or did (#558): those rest on the players.
        """
        if not (
            self.claim.counts_at_once
            and earlier.is_player_report
            and earlier.status in (MatchStatus.PENDING, MatchStatus.DISPUTED)
        ):
            return False
        if self._acting_plays_in(earlier):
            return False
        match = self.claim.match
        return match.event_id is not None or not (
            earlier.status == MatchStatus.DISPUTED or dispute_settled(earlier.pk)
        )

    def _acting_plays_in(self, earlier: Match) -> bool:
        acting, ledger = self.claim.acting, self.claim.ledger
        if acting is None:
            return False
        if ledger is not None:
            return ledger.plays_in_chain(acting, earlier)
        return plays_in_chain(acting, earlier.pk)


def plan_repeat(claim: Claim) -> RepeatPlan:
    """Decide whether ``claim`` is a new match. Reads only."""
    day = _Day(claim)
    match = claim.match
    exact = tuple(day.exact)
    if match.submitted_by_application_id is not None:
        refused = _application_refusal(day)
    elif match.event_id is not None:
        refused = _organizer_refusal(day)
    else:
        refused = _player_refusal(day)
    if refused is not None:
        return RepeatPlan(
            refused_by=refused[0],
            hint=refused[1],
            exact=exact,
            told_again=day.told_again,
        )
    named = [
        earlier
        for earlier in day.live
        if earlier.is_player_report and _names(claim, earlier)
    ]
    holds = [
        earlier
        for earlier in exact
        if day.steps_aside(earlier)
        # A report that the player named, which its dispute still holds.
        or (earlier in named and not day.word_applies(earlier))
    ]
    holds += [
        earlier
        for earlier in day.near
        if not day.word_applies(earlier)
        or not (earlier in named or day.near_by_word(earlier))
    ]
    return RepeatPlan(
        holds=_oldest_first(holds),
        repeat=next_repeat(exact),
        another_match=bool(named),
        exact=exact,
        told_again=day.told_again,
    )


def plan_correction(claim: Claim, *, same_day: bool) -> RepeatPlan:
    """Decide for the correction of a live match (``edit_match``). Reads only.

    Call it before the match it replaces (``claim.replaces``) is voided.
    ``same_day`` says whether the correction keeps that one's teams and
    date. Without it nothing was decided, so every match there is judged as
    a possible copy. With it, a match that an open flag links to the old one
    is judged again, and any other stays another match, except one that has
    the correction's scores now and had not the old one's:

    - a pair whose flag a vouch resolved stays two matches;
    - a trusted match is judged again, unless its sender's word covers the
      two whatever their scores (``two_by_word``);
    - a player's correction is judged again beside a trusted match.

    A disputed match, and a score that a dispute took away, are judged again
    in any case, unless vouches resolved the pair's flag
    (``_Day.word_applies``). An equal match of the sender's own that is
    disputed always refuses.
    """
    old = claim.replaces
    assert old is not None  # noqa: S101 - for mypy: every caller sets replaces
    day = _Day(claim)

    def other_match(earlier: Match) -> bool:
        if not same_day or day.flagged(old, earlier):
            return False
        if (
            earlier.fingerprint != claim.match.fingerprint
            or earlier.fingerprint == old.fingerprint
        ):
            return True
        return (
            day.two_by_word(earlier) if claim.trusted else earlier.is_player_report
        ) or _vouched_apart(old, earlier)

    def vouched_apart(earlier: Match) -> bool:
        return (
            same_day and not day.flagged(old, earlier) and _vouched_apart(old, earlier)
        )

    return _plan_replacement(day, other_match, vouched_apart)


def plan_restore(claim: Claim, *, same_day: bool) -> RepeatPlan:
    """Decide for the match that replaces a wrongly voided one
    (``claim.replaces``, a void dispute). Reads only.

    With the same teams and date, a match of the voided one's Submission
    Batch is another match, since the Organizer's file listed both, and so
    is one that the voided match's sender says is (``two_by_word``). The
    file alone does not cover a match whose scores the new one gets and the
    voided one did not have: the two rows differed only by their scores, as
    in ``plan_correction``. Neither covers a disputed match, or a score that
    a dispute took away (``_Day.word_applies``). Any other is judged as a
    possible copy.
    """
    old = claim.replaces
    assert old is not None  # noqa: S101 - for mypy: every caller sets replaces
    day = _Day(claim)
    batch = old.submission_batch_id

    def other_match(earlier: Match) -> bool:
        if not same_day:
            return False
        if day.two_by_word(earlier):
            return True
        became_equal = earlier.fingerprint == claim.match.fingerprint != old.fingerprint
        return (
            batch is not None
            and earlier.submission_batch_id == batch
            and not became_equal
        )

    return _plan_replacement(day, other_match, lambda earlier: False)


def _plan_replacement(
    day: _Day,
    other_match: Callable[[Match], bool],
    vouched_apart: Callable[[Match], bool],
) -> RepeatPlan:
    """The plan for a match that replaces another one. ``other_match`` says
    which earlier matches are already known to be other matches: they get
    no flag, and one with these scores refuses nothing. Where no word
    applies (``_Day.word_applies``), only ``vouched_apart`` says so. Any
    other exact one refuses, unless it steps aside, and any other near one
    is held with it.
    """

    def stands_apart(earlier: Match) -> bool:
        return other_match(earlier) and (
            day.word_applies(earlier) or vouched_apart(earlier)
        )

    exact = tuple(day.exact)
    holds: list[Match] = []
    for earlier in exact:
        if not day.own_disputed(earlier):
            if stands_apart(earlier):
                continue
            # A report that was already another match: held, as when it was
            # named (``plan_repeat``).
            if day.steps_aside(earlier) or (
                earlier.is_player_report and other_match(earlier)
            ):
                holds.append(earlier)
                continue
        return RepeatPlan(refused_by=earlier, exact=exact)
    holds += [earlier for earlier in day.near if not stands_apart(earlier)]
    return RepeatPlan(
        holds=_oldest_first(holds), repeat=next_repeat(exact), exact=exact
    )


def _vouched_apart(one: Match, other: Match) -> bool:
    """True when vouches resolved a flag between the two matches, or between
    earlier versions of them with the same teams and date."""
    ones, others = same_day_chain(one.pk), same_day_chain(other.pk)
    flags = MatchFlag.objects.filter(
        Q(match__in=ones, duplicate_of__in=others)
        | Q(match__in=others, duplicate_of__in=ones),
        reason=FlagReason.POSSIBLE_DUPLICATE,
        resolved_at__isnull=False,
    ).values_list("pk", flat=True)
    return (
        _resolutions([str(pk) for pk in flags])
        .filter(after__rule=VOUCHED_RULE)
        .exists()
    )


def _resolutions(flag_ids: list[str]) -> QuerySet[AuditEvent]:
    """The ``match.flag_resolve`` events of the flags with these row ids."""
    return AuditEvent.objects.filter(
        target_content_type__app_label=MatchFlag._meta.app_label,
        target_content_type__model=MatchFlag._meta.model_name,
        target_object_id__in=flag_ids,
        action=AuditAction.MATCH_FLAG_RESOLVE,
    )


def restated_flags(claim: Claim) -> list[tuple[MatchFlag, Match]]:
    """The open flags a refused ``claim`` settles, each with the sender's
    own match it held. Reads only.

    The claim repeats an earlier match E of another sender, so it was
    refused. When its sender has a match X of its own that is held because
    of E, and says X and the claim are two matches, it says E and X are two
    matches: its claim is E, sent too. So two senders that both sent the
    same matches leave none held, whatever order they came in.

    Only for a claim that counts at once, and never for a trial match of the
    sender's, nor while X or E is disputed or brings back a score that a
    dispute took away (``_Day.word_applies``). Two more limits keep senders together
    from making more matches count than one of them reported:

    - Exactly one earlier match with the claim's scores can count. With
      more, the claim does not say which one it is.
    - No settlement completes a set of matches, each cleared with the
      others, that no single sender is known to have reported.

    A hold left standing ends by a vouch or the hold period.
    """
    if not claim.counts_at_once:
        return []
    day = _Day(claim)
    if not day.near:
        return []
    told = day.told(claim.match.fingerprint)
    if len(told) != 1 or any(day.own(earlier) for earlier in day.exact):
        return []
    # Read only for a flag that could be settled.
    reported: _Reported | None = None
    settled: list[tuple[MatchFlag, Match]] = []
    for mine in day.near:
        if (
            mine.organizer_trial
            or mine.application_trial
            or not day.own(mine)
            or not day.near_by_word(mine)
        ):
            continue
        for earlier in day.exact:
            flag = day.flag(mine, earlier)
            if flag is None or not day.word_applies(earlier, mine):
                continue
            reported = reported or _Reported(day)
            if not reported.covers(mine, earlier):
                continue
            settled.append((flag, mine))
            # The next pairs are judged with this one cleared.
            day.clear(flag)
    return settled


class _Reported:
    """Which live matches of a day each sender is known to have reported.

    A sender reported its own matches, and one it once settled a flag
    about. The claim's sender also reported the ones the claim repeats and
    the ones its results file lists. A refused submission is not stored,
    so this can miss one, never invent one.
    """

    def __init__(self, day: _Day) -> None:
        self._day = day
        self._known: dict[tuple[str, int], set[int]] = {}
        by_code = {match.public_code: match for match in day.live}
        for match in day.live:
            self._add(match, match.pk)
        mine = sender_key(day.claim.match)
        if mine is not None:
            self._known.setdefault(mine, set()).update(
                match.pk
                for match in day.live
                if match in day.exact or day.in_file(match)
            )
        pks = [match.pk for match in day.live]
        flags = {
            str(flag.pk): flag
            for flag in MatchFlag.objects.filter(
                reason=FlagReason.POSSIBLE_DUPLICATE,
                resolved_at__isnull=False,
                match__in=pks,
                duplicate_of__in=pks,
            )
        }
        events = _resolutions(list(flags)).filter(after__rule=SENT_SEPARATELY_RULE)
        for event in events:
            flag = flags[event.target_object_id]
            sender = by_code.get((event.after or {}).get("match", ""))
            if sender is not None:
                self._add(sender, flag.match_id)
                self._add(sender, flag.duplicate_of_id)
        if day.claim.ledger is not None:
            for flag, sender in day.claim.ledger.settled(day.claim):
                self._add(sender, flag.match_id)
                self._add(sender, flag.duplicate_of_id)

    def _add(self, sender: Match, pk: int | None) -> None:
        key = sender_key(sender)
        if key is not None and pk is not None:
            self._known.setdefault(key, set()).add(pk)

    def covers(self, one: Match, other: Match) -> bool:
        """True when some sender reported both matches and every other live
        match that is cleared with both."""
        day = self._day
        together = {one.pk, other.pk} | {
            match.pk
            for match in day.live
            if match.pk not in (one.pk, other.pk)
            and not day.flagged(match, one)
            and not day.flagged(match, other)
        }
        return any(together <= known for known in self._known.values())


def _oldest_first(matches: Iterable[Match]) -> tuple[Match, ...]:
    return tuple(sorted(matches, key=lambda match: (match.created_at, match.pk)))


_Refusal = tuple[Match, RepeatHint | None] | None


def _names(claim: Claim, earlier: Match) -> bool:
    """Only a player names the reports their match is separate from."""
    return (
        sender_key(claim.match) is None and earlier.public_code in claim.separate_from
    )


def _application_refusal(day: _Day) -> _Refusal:
    for earlier in day.exact:
        if not (day.two_by_word(earlier) or day.steps_aside(earlier)):
            return earlier, None
    return None


def _player_refusal(day: _Day) -> _Refusal:
    for earlier in day.exact:
        if not (earlier.is_player_report and _names(day.claim, earlier)):
            return earlier, None
    return None


def _organizer_refusal(day: _Day) -> _Refusal:
    """An Organizer's match, alone or a row of its results file.

    Without a match number, any earlier match with these scores refuses it.
    With one, the rows of the file pair up with the earlier matches: the
    file lists some numbers with these scores, and of those the Organizer
    has not sent yet, the first ones are the matches already there, oldest
    first. Only what is left over is new. So a file that lists a match
    twice adds only what is missing, a file sent first without numbers and
    then with them adds nothing, and so does a renumbered one. The pairs
    say nothing while one of those earlier matches is disputed, whoever sent
    it, or when the row brings back a score that a dispute took away.
    """
    claim = day.claim
    number = claim.match.match_number
    standing = [earlier for earlier in day.exact if not day.steps_aside(earlier)]
    if number is None:
        if not standing:
            return None
        return standing[0], RepeatHint.ADD_NUMBERS
    sent = {
        earlier.match_number: earlier
        for earlier in day.live
        if day.own(earlier) and earlier.match_number is not None
    }
    if number in sent:
        used = sent[number]
        same = used.fingerprint == claim.match.fingerprint
        return used, None if same else RepeatHint.NUMBER_USED
    for earlier in standing:
        if not day.word_applies(earlier):
            return earlier, None
    listed = {number} | {
        row.match_number
        for row in claim.file_rows
        if row.match_number is not None and row.fingerprint == claim.match.fingerprint
    }
    new = sorted(listed - set(sent))
    unpaired = [
        earlier
        for earlier in standing
        if not (day.own(earlier) and earlier.match_number in listed)
    ]
    index = new.index(number)
    if index < len(unpaired):
        return unpaired[index], RepeatHint.LIST_ALL
    return None
