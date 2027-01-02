"""No order of reports, submissions, confirmations, voids, and corrections
makes one match count twice (#712, ADR 0148). Made-up data only.

The senders are an application, an Organizer's results files for two of its
Events, and an application that acts for that Organizer. Each case plays a
fixed random sequence (its seed) on one lineup and date, and checks after
every step:

- the trusted matches that count are no more than one sender reports;
- with one score, all matches that count, reports included, are no more
  than one sender reports with it, once a trusted one of them counts;
- a submission makes no match count beside a live, disputed match of a
  trusted sender, unless an open flag links the two or they stood side by
  side before it;
- a submission or a restored match brings back no score that a dispute took
  away from a trusted match, beside another match that counts;
- each match whose counting another match's change changed got its signal;
- ``counted()``, ``is_counted()``, and both forms of "told again" agree.

Vouches are left out: they say that two matches are two.
"""

import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from django.db import transaction

from apps.accounts.models import User
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    open_duplicate_flags,
    told_again_q,
)
from apps.matches.permissions import MatchActionDenied
from apps.matches.repeats import Claim, _Day
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    AppSender,
    Games,
    ResultsSheet,
    an_event,
    attempt,
    direct_sender,
    event_sender,
    four_players,
    member_of,
    report,
)
from apps.matches.tests.void_dispute_builders import REASON, organizer_void
from apps.matches.workflow import (
    MatchStateError,
    confirm_match,
    dispute_match,
    dispute_void,
    edit_match,
    resolve_dispute,
    restore_voided_match,
    void_match,
    withdraw_dispute,
)
from apps.partners.models import PartnerApplication
from apps.players.models import Player

pytestmark = pytest.mark.django_db

SCORES = (S1, S2, S3)
STEPS = 14
# The later seeds each reach a copy beside a disputed match, or a score that
# a dispute took away.
SEEDS = (*range(12), 17, 38, 44, 47, 81, 103, 139, 252)
KINDS = (
    *("report", "app", "app", "file", "file", "confirm", "confirm"),
    *("second_app", "second_file", "void", "fix", "player_fix"),
    *("dispute", "dispute", "withdraw", "settle", "restore", "wrong_date"),
)
SUBMISSIONS = {"report", "app", "second_app", "file", "second_file"}
DAY_BEFORE = WORKFLOW_PLAYED_ON - timedelta(days=1)


def _scores(match: Match) -> Games:
    return tuple(
        (game.team_a_score, game.team_b_score)
        for game in match.games.order_by("game_number")
    )


@dataclass
class Day:
    """One lineup's day. ``claims`` is what each sender says it played: the
    scores of each external ID of an application, and of each row number of
    an Event's file."""

    players: list[Player]
    events: list[Event]
    member: User
    senders: list[AppSender]
    rng: random.Random
    claims: dict[object, dict[Any, Games]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    # The scores of each trusted match, by its last version's row id, whose
    # dispute ended and was not withdrawn.
    ended: dict[int, set[Games]] = field(default_factory=lambda: defaultdict(set))
    log: list[str] = field(default_factory=list)

    def _ended(self, match: Match, scores: Games) -> None:
        if match.status == MatchStatus.DISPUTED:
            self.ended[match.pk].add(scores)

    def _replaced(self, old: Match, new: Match) -> None:
        self.ended[new.pk] |= self.ended.pop(old.pk, set())

    def taken(self) -> set[Games]:
        """The scores that a dispute took away, and that do not stand now."""
        found = Match.objects.in_bulk(list(self.ended))
        return {
            scores
            for pk, disputed in self.ended.items()
            for scores in disputed
            if found[pk].status == MatchStatus.VOIDED or _scores(found[pk]) != scores
        }

    def content(self, games: Games) -> dict[str, Any]:
        return {
            "format": MatchFormat.DOUBLES,
            "team_a": self.players[:2],
            "team_b": self.players[2:],
            "games": games,
            "played_on": WORKFLOW_PLAYED_ON,
        }

    def live(self) -> list[Match]:
        return list(
            Match.objects.filter(participants__player=self.players[0])
            .exclude(status=MatchStatus.VOIDED)
            .order_by("pk")
        )

    def reports(self, *statuses: MatchStatus) -> list[Match]:
        return [m for m in self.live() if m.is_player_report and m.status in statuses]

    def step(self) -> None:
        kind = self.rng.choice(KINDS)
        self.log.append(kind)
        getattr(self, f"do_{kind}")()

    def do_report(self) -> None:
        reports = self.reports(*MatchStatus)
        named = [m.public_code or "" for m in reports if self.rng.random() < 0.5]
        games = self.rng.choice(SCORES)
        attempt(lambda: report(self.players, games, separate_from=named))

    def _app(self, sender: AppSender) -> None:
        number = f"ext-{self.rng.randint(1, 2)}"
        claims = self.claims[sender.application]
        games = claims.setdefault(number, self.rng.choice(SCORES))
        attempt(
            lambda: sender.send(self.players, games, f"{number}-{self.players[0].pk}")
        )

    def do_app(self) -> None:
        self._app(self.senders[0])

    def do_second_app(self) -> None:
        self._app(self.senders[1])

    def _file(self, event: Event) -> None:
        claims = self.claims[event]
        for number in (1, 2):
            claims.setdefault(number, self.rng.choice(SCORES))
        rows = [(games, number) for number, games in claims.items()]
        self.rng.shuffle(rows)
        ResultsSheet(event, self.member, rows).send_all(self.players)

    def do_file(self) -> None:
        self._file(self.events[0])

    def do_second_file(self) -> None:
        self._file(self.events[1])

    def do_confirm(self) -> None:
        for match in self.reports(MatchStatus.PENDING)[:1]:
            confirm_match(match, actor=self.players[2].account)

    def do_dispute(self) -> None:
        live = self.live()
        if live:
            match = self.rng.choice(live)
            if match.status != MatchStatus.DISPUTED:
                dispute_match(match, actor=self.players[2].account)

    def do_withdraw(self) -> None:
        for match in self.live():
            if match.status == MatchStatus.DISPUTED:
                withdraw_dispute(match, actor=self.players[2].account)
                return

    def do_settle(self) -> None:
        for match in self._trusted():
            if match.status == MatchStatus.DISPUTED and match.event in self.events:
                self._ended(match, _scores(match))
                resolve_dispute(
                    match,
                    actor=self.member,
                    outcome="confirmed",
                    reason=REASON,
                    as_organizer=True,
                )
                return

    def do_restore(self) -> None:
        voided = Match.objects.filter(
            participants__player=self.players[0],
            status=MatchStatus.VOIDED,
            match_number__isnull=False,
            corrected_by__isnull=True,
        )
        for match in voided.order_by("pk"):
            claims = self.claims[match.event]
            if match.match_number in claims:
                continue
            try:
                with transaction.atomic():
                    dispute_void(match, actor=self.players[2].account)
                    new = restore_voided_match(match, actor=self.member, reason=REASON)
            except (DuplicateMatchError, MatchStateError):
                return
            claims[match.match_number] = _scores(new)
            self._replaced(match, new)
            return

    def do_wrong_date(self) -> None:
        """The Organizer's application sends a match with the day before as
        its date, and corrects it, maybe after a dispute."""
        sender = self.senders[1]
        claims = self.claims[sender.application]
        key = f"ext-late{len(self.log)}"
        first, fixed = self.rng.choice(SCORES), self.rng.choice(SCORES)
        content: dict[str, Any] = self.content(first) | {"played_on": DAY_BEFORE}
        match = record_match(
            **content,
            submitted_by_application=sender.application,
            external_id=f"{key}-{self.players[0].pk}",
            event=sender.event,
        ).match
        disputed = self.rng.random() < 0.7
        if disputed:
            match = dispute_match(match, actor=self.players[2].account)
            self._ended(match, first)
        try:
            new = edit_match(
                match,
                actor=sender.application,
                reason=REASON if disputed else "",
                **self.content(fixed),
            )
        except DuplicateMatchError:
            organizer_void(match, self.member)
            return
        claims[key] = fixed
        self._replaced(match, new)

    def _trusted(self) -> list[Match]:
        return [m for m in self.live() if not m.is_player_report]

    def _application(self, match: Match) -> PartnerApplication:
        assert match.submitted_by_application is not None
        return match.submitted_by_application

    def _claim_of(self, match: Match) -> tuple[dict[Any, Games], Any]:
        if match.match_number is not None:
            return self.claims[match.event], match.match_number
        return self.claims[self._application(match)], match.external_id.rsplit("-", 1)[
            0
        ]

    def do_void(self) -> None:
        trusted = self._trusted()
        if not trusted:
            return
        match = self.rng.choice(trusted)
        if match.match_number is not None:
            self._ended(match, _scores(match))
            organizer_void(match, self.member)
        elif match.status != MatchStatus.DISPUTED:
            void_match(match, actor=self._application(match))
        else:
            return
        claims, key = self._claim_of(match)
        claims.pop(key, None)

    def do_fix(self) -> None:
        trusted = self._trusted()
        if not trusted:
            return
        match = self.rng.choice(trusted)
        games = self.rng.choice(SCORES)
        old = _scores(match)
        try:
            if match.match_number is not None:
                new = edit_match(
                    match,
                    actor=self.member,
                    reason=REASON,
                    as_organizer=True,
                    **self.content(games),
                )
            elif match.status != MatchStatus.DISPUTED:
                new = edit_match(
                    match,
                    actor=self._application(match),
                    **self.content(games),
                )
            else:
                return
        except DuplicateMatchError:
            return
        claims, key = self._claim_of(match)
        claims[key] = games
        self._ended(match, old)
        self._replaced(match, new)

    def do_player_fix(self) -> None:
        reports = self.reports(MatchStatus.PENDING, MatchStatus.DISPUTED)
        if not reports:
            return
        match = self.rng.choice(reports)
        try:
            edit_match(
                match,
                actor=self.players[self.rng.choice((0, 2))].account,
                as_player=True,
                **self.content(self.rng.choice(SCORES)),
            )
        except (DuplicateMatchError, MatchActionDenied, MatchStateError):
            return

    def check(self) -> None:
        live = self.live()
        counted = {m for m in live if m.is_counted()}
        assert counted == set(
            Match.objects.counted().filter(participants__player=self.players[0])
        ), self.log
        trusted = [m for m in counted if not m.is_player_report]
        most = max((len(said) for said in self.claims.values()), default=0)
        assert len(trusted) <= most, self.log
        reports = len([m for m in live if m.is_player_report])
        assert len(counted) <= max(most, reports), self.log

        shape: dict[str, Games] = {}
        for match in live:
            shape[match.fingerprint] = _scores(match)
        said = [Counter(claims.values()) for claims in self.claims.values()]
        for fingerprint, count in Counter(m.fingerprint for m in counted).items():
            if any(m.fingerprint == fingerprint for m in trusted):
                games_ = shape[fingerprint]
                assert count <= max(claims[games_] for claims in said), self.log

        if live:
            keys = [player.pk for player in self.players]
            day = _Day(
                Claim(
                    match=Match(played_on=WORKFLOW_PLAYED_ON),
                    keys_a=(keys[0], keys[1]),
                    keys_b=(keys[2], keys[3]),
                    acting=None,
                )
            )
            told = Match.objects.filter(told_again_q(), pk__in=[m.pk for m in live])
            assert day.told_again == {m.pk for m in told}, self.log
            assert not counted & set(told), self.log


def _flagged_pairs() -> set[frozenset[int | None]]:
    return {
        frozenset(pair)
        for pair in open_duplicate_flags().values_list("match_id", "duplicate_of_id")
    }


def _beside_a_dispute(
    day: Day,
    before: dict[int, tuple[Match, str, bool]],
    flagged: set[frozenset[int | None]],
) -> list[tuple[Match, Match]]:
    """The matches that the last step made count beside a live, disputed
    match of a trusted sender, with no open flag between the two. Two that
    stood side by side before the step, unflagged, are none of its doing."""
    now = _flagged_pairs()
    return [
        (match, disputed)
        for match, _status, counts in _states(day).values()
        if counts and not (match.pk in before and before[match.pk][2])
        for disputed in day.live()
        if disputed.status == MatchStatus.DISPUTED
        and not disputed.is_player_report
        and frozenset({match.pk, disputed.pk}) not in now
        and not (
            match.pk in before and frozenset({match.pk, disputed.pk}) not in flagged
        )
    ]


def _brought_back(day: Day, before: dict[int, tuple[Match, str, bool]]) -> list[Match]:
    """The matches that the last step recorded with a score that a dispute
    took away, and that count beside another match."""
    counted = [match for match, _status, counts in _states(day).values() if counts]
    taken = day.taken()
    return [
        match
        for match in counted
        if match.pk not in before and _scores(match) in taken and len(counted) > 1
    ]


def _states(day: Day) -> dict[int, tuple[Match, str, bool]]:
    return {m.pk: (m, m.status, m.is_counted()) for m in day.live()}


@pytest.mark.parametrize("sender_kind", ["direct", "event"])
@pytest.mark.parametrize("seed", SEEDS)
def test_no_order_counts_one_match_twice(
    seed: int, sender_kind: str, signals: SignalLog
) -> None:
    event = an_event()
    day = Day(
        four_players(),
        [event, EventFactory.create(organizer=event.organizer)],
        member_of(event),
        [
            direct_sender() if sender_kind == "direct" else event_sender(an_event()),
            event_sender(event),
        ],
        random.Random(seed),  # noqa: S311 - a fixed seed for the order of a test, not a secret
    )
    for _ in range(STEPS):
        before, flagged = _states(day), _flagged_pairs()
        signals.changed.clear()
        day.step()
        after = _states(day)
        day.check()
        if day.log[-1] in SUBMISSIONS:
            assert not _beside_a_dispute(day, before, flagged), day.log
            assert not _brought_back(day, before), day.log
        for pk, (match, status, counts) in after.items():
            if pk not in before or before[pk][1] != status:
                continue
            if before[pk][2] != counts:
                expected = MatchChange.RELEASE if counts else MatchChange.HOLD
                assert signals.changes(match)[-1:] == [expected], day.log
