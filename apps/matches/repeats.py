"""Is a match the same one again, or another one (#712, ADR 0148)?

Two teams may play each other twice in one day. This module is the one
place that decides whether a new match repeats an earlier one, for every
path that writes a match: ``record_match``, ``edit_match``, and a restored
or corrected void (``workflow``). No caller decides it itself. It is a
security-sensitive area (hard rule 8): a way to count one match twice is a
security bug.

It only reads. A caller that writes holds the lineup's advisory lock
(``services.lock_draft``), so what it reads cannot change before its
commit. The partner bulk check calls it without the lock, so its answer
may be stale by the time the match is submitted.

Words. The draft is the match being written. An earlier match is a live
one (not voided) with the same two teams, in either order, and date. It is
*exact* when the scores are equal too (equal fingerprints), else *near*. A
*player report* has no Event and no Club, and comes from an Account
(``Match.is_player_report``). Every other match is *trusted*.

The rule. One sender may say that two matches are two: an application by
two external IDs, an Organizer by two match numbers or by listing both in
one results file, a player by naming the earlier report
(``separate_from``). Nobody's word makes another sender's match a second
one, because two senders may report one match. So, for one lineup and
date, trusted senders together never make more matches count than one of
them reported.

A sender's word is not taken about its own disputed match: sending the
result again must not go around the dispute.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from functools import cached_property

from apps.audit.models import AuditAction, AuditEvent
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchStatus,
    Team,
)
from apps.matches.permissions import dispute_settled, plays_in_chain

# ``after.rule`` of the ``match.flag_resolve`` event of a hold that ended
# because the sender of one match sent the other one too (``restated_flags``).
# ``after.match`` is the sender's own match.
SENT_SEPARATELY_RULE = "sent_separately"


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
    # A trusted match that counts on its sender's word: not a trial match,
    # and not one that repeats a result resting on its players (#558).
    counts_at_once: bool = False
    # The OPEN Codes a player named. Any text; what does not fit is ignored.
    separate_from: frozenset[str] = frozenset()
    # Every parsed row of the results file with this lineup and date, the
    # draft's own included.
    file_rows: tuple[FileRow, ...] = ()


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


def sender_key(match: Match) -> tuple[str, int] | None:
    """Who vouches with its name that ``match`` was played: an application,
    or the Organizer of an Event, whichever member sent it. None for a
    player report and a legacy club-only match."""
    if match.submitted_by_application_id is not None:
        return ("application", match.submitted_by_application_id)
    if match.event_id is not None:
        return ("event", match.event_id)
    return None


def live_matches(
    team_a: Sequence[int], team_b: Sequence[int], played_on: date
) -> list[Match]:
    """Matches that are not voided, with the same two teams (in either
    order) and date, oldest first."""
    lineup = {frozenset(team_a), frozenset(team_b)}
    candidates = (
        Match.objects.filter(played_on=played_on, participants__player_id=team_a[0])
        .exclude(status=MatchStatus.VOIDED)
        .distinct()
        .order_by("created_at", "pk")
        .prefetch_related("participants")
    )
    live: list[Match] = []
    for candidate in candidates:
        teams: dict[str, set[int]] = {Team.A: set(), Team.B: set()}
        for participant in candidate.participants.all():
            teams.setdefault(participant.team, set()).add(participant.player_id)
        if {frozenset(members) for members in teams.values()} == lineup:
            live.append(candidate)
    return live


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


@dataclass
class _Day:
    """The live matches of one lineup and date, and their open flags."""

    claim: Claim
    live: list[Match] = field(init=False)

    def __post_init__(self) -> None:
        self.live = live_matches(
            self.claim.keys_a, self.claim.keys_b, self.claim.match.played_on
        )

    @cached_property
    def exact(self) -> list[Match]:
        # By fingerprint alone: it already holds the lineup and the date.
        return exact_matches(self.claim.match.fingerprint)

    @cached_property
    def near(self) -> list[Match]:
        exact = {match.pk for match in self.exact}
        return [match for match in self.live if match.pk not in exact]

    @cached_property
    def open_flags(self) -> dict[frozenset[int], MatchFlag]:
        """The open possible duplicate flag of each pair of live matches."""
        pks = [match.pk for match in self.live]
        return {
            frozenset({flag.match_id, flag.duplicate_of_id or 0}): flag
            for flag in MatchFlag.objects.filter(
                reason=FlagReason.POSSIBLE_DUPLICATE,
                resolved_at__isnull=True,
                match__in=pks,
                duplicate_of__in=pks,
            )
        }

    def flagged(self, one: Match, other: Match) -> bool:
        return frozenset({one.pk, other.pk}) in self.open_flags

    def told(self, fingerprint: str) -> list[Match]:
        """The live matches with these scores that can each count.

        A player report flagged with a trusted match of the same scores is
        that match told again: the hold rule never counts both.
        """
        same = [match for match in self.live if match.fingerprint == fingerprint]
        trusted = [match for match in same if not match.is_player_report]
        return [
            match
            for match in same
            if not match.is_player_report
            or not any(self.flagged(match, other) for other in trusted)
        ]

    @cached_property
    def _file(self) -> Counter[str]:
        return Counter(row.fingerprint for row in self.claim.file_rows)

    def in_file(self, earlier: Match) -> bool:
        """True when the claim's file lists ``earlier`` too.

        It must list as many matches with those scores as can count, or one
        row would speak for two matches.
        """
        listed = self._file[earlier.fingerprint] if earlier.fingerprint else 0
        return 0 < len(self.told(earlier.fingerprint)) <= listed

    def own(self, earlier: Match) -> bool:
        key = sender_key(self.claim.match)
        return key is not None and key == sender_key(earlier)

    def two_by_word(self, earlier: Match) -> bool:
        """True when the claim's sender said that the claim and its own
        ``earlier`` match are two matches, whatever their scores."""
        match = self.claim.match
        if not self.own(earlier) or earlier.status == MatchStatus.DISPUTED:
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
        if self.two_by_word(earlier):
            return True
        if match.submitted_by_application_id is not None or match.event_id is None:
            return False
        if self.own(earlier):
            if earlier.status == MatchStatus.DISPUTED:
                return False
            return (
                match.submission_batch_id is not None
                and match.submission_batch_id == earlier.submission_batch_id
            ) or self.in_file(earlier)
        # Another sender's match: the file lists it as one of the
        # Organizer's own, so it holds nothing.
        return self.claim.counts_at_once and self.in_file(earlier)

    def yields(self, earlier: Match) -> bool:
        """True when ``earlier`` is a player report that steps aside for the
        claim: the claim is recorded beside it, and it never counts as well.

        Not for a direct match whose players dispute the report or did
        (#558), and not for a member who plays in it (#596): those rest on
        the players.
        """
        if not (
            self.claim.counts_at_once
            and earlier.is_player_report
            and earlier.status in (MatchStatus.PENDING, MatchStatus.DISPUTED)
        ):
            return False
        match = self.claim.match
        if match.submitted_by_application_id is not None:
            return match.event_id is not None or not (
                earlier.status == MatchStatus.DISPUTED or dispute_settled(earlier.pk)
            )
        return match.submitted_by_user_id is not None and not plays_in_chain(
            match.submitted_by_user_id, earlier.pk
        )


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
        return RepeatPlan(refused_by=refused[0], hint=refused[1], exact=exact)
    named = [
        earlier
        for earlier in day.live
        if earlier.is_player_report and _names(claim, earlier)
    ]
    holds = [earlier for earlier in exact if day.yields(earlier)]
    holds += [
        earlier
        for earlier in day.near
        if not (earlier in named or day.near_by_word(earlier))
    ]
    return RepeatPlan(
        holds=_oldest_first(holds),
        repeat=next_repeat(exact),
        another_match=bool(named),
        exact=exact,
    )


def plan_correction(
    claim: Claim, *, other_match: Callable[[Match], bool]
) -> RepeatPlan:
    """Decide for a match that replaces a voided one (``edit_match``, and a
    void settled as wrong). Reads only.

    ``other_match`` says which earlier matches are already known to be
    other matches than the one replaced: they get no flag, and one with
    these scores refuses nothing. Any other exact one refuses the
    correction, unless it yields, and any other near one is held with it.
    """
    day = _Day(claim)
    exact = tuple(day.exact)
    holds: list[Match] = []
    for earlier in exact:
        if other_match(earlier):
            continue
        if not day.yields(earlier):
            return RepeatPlan(refused_by=earlier, exact=exact)
        holds.append(earlier)
    holds += [earlier for earlier in day.near if not other_match(earlier)]
    return RepeatPlan(
        holds=_oldest_first(holds), repeat=next_repeat(exact), exact=exact
    )


def restated_flags(claim: Claim) -> list[tuple[MatchFlag, Match]]:
    """The open flags a refused ``claim`` settles, each with the sender's
    own match it held. Reads only.

    The claim repeats an earlier match E of another sender, so it was
    refused. When its sender has a match X of its own that is held because
    of E, and says X and the claim are two matches, it says E and X are two
    matches: its claim is E, sent too. So two senders that both sent the
    same matches leave none held, whatever order they came in.

    Only for a claim that counts at once, and never for a trial match or a
    disputed one of the sender's. Two more limits keep senders together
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
    told = day.told(claim.match.fingerprint)
    if len(told) != 1 or any(day.own(earlier) for earlier in day.exact):
        return []
    reported = _Reported(day)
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
            flag = day.open_flags.get(frozenset({mine.pk, earlier.pk}))
            if flag is None or not reported.covers(mine, earlier):
                continue
            settled.append((flag, mine))
            # The next pairs are judged with this one cleared.
            del day.open_flags[frozenset({mine.pk, earlier.pk})]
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
        events = AuditEvent.objects.filter(
            target_content_type__app_label=MatchFlag._meta.app_label,
            target_content_type__model=MatchFlag._meta.model_name,
            target_object_id__in=list(flags),
            action=AuditAction.MATCH_FLAG_RESOLVE,
            after__rule=SENT_SEPARATELY_RULE,
        )
        for event in events:
            flag = flags[event.target_object_id]
            sender = by_code.get((event.after or {}).get("match", ""))
            if sender is not None:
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
        if not (day.two_by_word(earlier) or day.yields(earlier)):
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
    then with them adds nothing, and so does a renumbered one.
    """
    claim = day.claim
    number = claim.match.match_number
    standing = [earlier for earlier in day.exact if not day.yields(earlier)]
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
    disputed = [
        earlier
        for earlier in standing
        if day.own(earlier) and earlier.status == MatchStatus.DISPUTED
    ]
    if disputed:
        return disputed[0], None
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
