"""No order of reports, submissions, confirmations, voids, and corrections
makes one match count twice (#712, ADR 0148). Made-up data only.

Each case plays a fixed random sequence (its seed) on one lineup and date,
and checks after every step:

- the trusted matches that count are no more than one sender reports;
- with one score, all matches that count, reports included, are no more
  than one sender reports with it, once a trusted one of them counts;
- each match whose counting another match's change changed got its signal;
- ``counted()``, ``is_counted()``, and both forms of "told again" agree.

Vouches are left out: they say that two matches are two.
"""

import random
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pytest

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    told_again_q,
)
from apps.matches.permissions import MatchActionDenied
from apps.matches.repeats import Claim, _Day
from apps.matches.services import DuplicateMatchError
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
    edit_match,
    void_match,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

SCORES = (S1, S2, S3)
STEPS = 10
KINDS = (
    *("report", "app", "app", "file", "file", "confirm", "confirm"),
    *("void", "fix", "player_fix", "dispute"),
)


@dataclass
class Day:
    """One lineup's day. ``app`` and ``file`` are what each sender says it
    played: the scores of each external ID, and of each file row."""

    players: list[Player]
    event: Event
    member: User
    sender: AppSender
    rng: random.Random
    app: dict[str, Games] = field(default_factory=dict)
    file: dict[int, Games] = field(default_factory=dict)
    made: dict[str, Match] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)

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

    def do_app(self) -> None:
        number = f"ext-{self.rng.randint(1, 2)}"
        games = self.app.setdefault(number, self.rng.choice(SCORES))
        made = attempt(
            lambda: self.sender.send(
                self.players, games, f"{number}-{self.players[0].pk}"
            )
        )
        if made is not None:
            self.made[number] = made

    def do_file(self) -> None:
        for number in (1, 2):
            self.file.setdefault(number, self.rng.choice(SCORES))
        rows = [(games, number) for number, games in self.file.items()]
        self.rng.shuffle(rows)
        sheet = ResultsSheet(self.event, self.member, rows)
        sheet.send_all(self.players)

    def do_confirm(self) -> None:
        for match in self.reports(MatchStatus.PENDING)[:1]:
            confirm_match(match, actor=self.players[2].account)

    def do_dispute(self) -> None:
        live = self.live()
        if live:
            match = self.rng.choice(live)
            if match.status != MatchStatus.DISPUTED:
                dispute_match(match, actor=self.players[2].account)

    def _trusted(self) -> list[Match]:
        return [m for m in self.live() if not m.is_player_report]

    def _claim_of(self, match: Match) -> tuple[dict[Any, Games], Any]:
        if match.match_number is not None:
            return self.file, match.match_number
        return self.app, match.external_id.rsplit("-", 1)[0]

    def do_void(self) -> None:
        trusted = self._trusted()
        if not trusted:
            return
        match = self.rng.choice(trusted)
        if match.match_number is not None:
            organizer_void(match, self.member)
        elif match.status != MatchStatus.DISPUTED:
            void_match(match, actor=self.sender.application)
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
        try:
            if match.match_number is not None:
                edit_match(
                    match,
                    actor=self.member,
                    reason=REASON,
                    as_organizer=True,
                    **self.content(games),
                )
            elif match.status != MatchStatus.DISPUTED:
                edit_match(match, actor=self.sender.application, **self.content(games))
            else:
                return
        except DuplicateMatchError:
            return
        claims, key = self._claim_of(match)
        claims[key] = games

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
        most = max(len(self.app), len(self.file))
        assert len(trusted) <= most, self.log
        reports = len([m for m in live if m.is_player_report])
        assert len(counted) <= max(most, reports), self.log

        shape: dict[str, Games] = {}
        for match in live:
            games = match.games.order_by("game_number")
            shape[match.fingerprint] = tuple(
                (game.team_a_score, game.team_b_score) for game in games
            )
        said = [Counter(self.app.values()), Counter(self.file.values())]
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


def _states(day: Day) -> dict[int, tuple[Match, str, bool]]:
    return {m.pk: (m, m.status, m.is_counted()) for m in day.live()}


@pytest.mark.parametrize("sender_kind", ["direct", "event"])
@pytest.mark.parametrize("seed", range(12))
def test_no_order_counts_one_match_twice(
    seed: int, sender_kind: str, signals: SignalLog
) -> None:
    event = an_event()
    day = Day(
        four_players(),
        event,
        member_of(event),
        direct_sender() if sender_kind == "direct" else event_sender(an_event()),
        random.Random(seed),
    )
    for _ in range(STEPS):
        before = _states(day)
        signals.changed.clear()
        day.step()
        after = _states(day)
        day.check()
        for pk, (match, status, counts) in after.items():
            if pk not in before or before[pk][1] != status:
                continue
            if before[pk][2] != counts:
                expected = MatchChange.RELEASE if counts else MatchChange.HOLD
                assert signals.changes(match)[-1:] == [expected], day.log
