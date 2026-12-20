"""Builders for the repeat match tests (#712, ADR 0148).

One lineup of four made-up players on one date. A sender is a direct
application, an application with an Organizer's grant, or an Organizer's
results file.
"""

import itertools
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date

from django.db.models import QuerySet

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.repeats import FileRow
from apps.matches.services import (
    DuplicateMatchError,
    match_fingerprint,
    record_match,
)
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import confirm_match, settle_restated
from apps.notifications.models import Notification
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

Games = tuple[tuple[int, int], ...]
S1: Games = ((11, 7), (11, 9))
S2: Games = ((11, 2), (11, 3))
S3: Games = ((4, 11), (5, 11))

_sequence = itertools.count(1)


def four_players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def member_of(event: Event, account: User | None = None) -> User:
    made: User = account if account is not None else UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=made)
    return made


def an_event(*, trial: bool = False) -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer(trial=trial))
    return made


def report(
    players: Sequence[Player],
    games: Games = S1,
    *,
    by: int = 0,
    separate_from: Sequence[str] = (),
) -> Match:
    """Player ``by``'s own report, confirmed for their team as the API
    does."""
    account = players[by].account
    made = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=games,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=account,
        separate_from=separate_from,
    ).match
    return confirm_match(made, actor=account)


def singles_report(players: Sequence[Player], games: Games) -> Match:
    """The first player's own singles report, on ``row``'s date
    (``results_file_builders``)."""
    account = players[0].account
    made = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=games,
        played_on=date(2026, 6, 1),
        submitted_by_user=account,
    ).match
    return confirm_match(made, actor=account)


def confirm_report(match: Match, players: Sequence[Player], by: int = 2) -> Match:
    """The other team confirms ``match``."""
    confirmed = confirm_match(match, actor=players[by].account)
    assert confirmed.status == MatchStatus.CONFIRMED
    return confirmed


def confirm_by_both(match: Match, players: Sequence[Player]) -> Match:
    """A player of each team confirms ``match``, a report that nobody
    confirmed for the sender's own team yet."""
    confirm_match(match, actor=players[0].account)
    return confirm_report(match, players)


@dataclass
class AppSender:
    """An application: each match it sends has its own external ID."""

    application: PartnerApplication
    event: Event | None = None
    batch: SubmissionBatch | None = None

    def send(
        self, players: Sequence[Player], games: Games = S1, external_id: str = ""
    ) -> Match:
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=games,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_application=self.application,
            external_id=external_id or f"made-up-{next(_sequence)}",
            event=self.event,
            match_type=None if self.event is not None else MatchType.TOURNAMENT,
            submission_batch=self.batch,
        ).match


def direct_sender() -> AppSender:
    return AppSender(direct_application(trial=False))


def event_sender(event: Event) -> AppSender:
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    return AppSender(application, event)


@dataclass
class ResultsSheet:
    """One results file of an Organizer, recorded row by row as the upload
    does: every row in one batch, and each knows the whole file."""

    event: Event
    member: User
    rows: Sequence[tuple[Games, int | None]]
    batch: SubmissionBatch = field(init=False)

    def __post_init__(self) -> None:
        self.batch = SubmissionBatch.objects.create(
            submitted_by_user=self.member, event=self.event
        )

    def send(self, players: Sequence[Player], index: int) -> Match:
        games, number = self.rows[index]
        keys = [player.pk for player in players]
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=games,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=self.member,
            event=self.event,
            submission_batch=self.batch,
            match_number=number,
            file_rows=[
                FileRow(
                    number_,
                    match_fingerprint(keys[:2], keys[2:], WORKFLOW_PLAYED_ON, games_),
                )
                for games_, number_ in self.rows
            ],
        ).match

    def send_all(self, players: Sequence[Player]) -> list[Match | None]:
        """Each row's match, or None for a row refused as a duplicate."""
        return [
            attempt(lambda index=index: self.send(players, index))  # type: ignore[misc]
            for index in range(len(self.rows))
        ]


def attempt(send: Callable[[], Match]) -> Match | None:
    """What a submission path does with a duplicate: it settles the hold
    the refusal answers, and records nothing."""
    try:
        return send()
    except DuplicateMatchError as error:
        settle_restated(error)
        return None


def _of(players: Sequence[Player] | None) -> QuerySet[Match]:
    matches = Match.objects.all()
    if players is None:
        return matches
    return matches.filter(participants__player=players[0])


def live(players: Sequence[Player] | None = None) -> int:
    return _of(players).exclude(status=MatchStatus.VOIDED).count()


def counted(players: Sequence[Player] | None = None) -> int:
    return _of(players).filter(pk__in=Match.objects.counted()).count()


def open_holds(players: Sequence[Player] | None = None) -> int:
    """Open flags between two live matches."""
    return (
        MatchFlag.objects.filter(
            reason=FlagReason.POSSIBLE_DUPLICATE,
            resolved_at__isnull=True,
            match__in=_of(players),
        )
        .exclude(match__status=MatchStatus.VOIDED)
        .exclude(duplicate_of__status=MatchStatus.VOIDED)
        .count()
    )


def hold_notices(match: Match) -> Counter[int]:
    """How many hold notices each account got for ``match``."""
    return Counter(
        Notification.objects.filter(kind="match_held", match=match).values_list(
            "account_id", flat=True
        )
    )
