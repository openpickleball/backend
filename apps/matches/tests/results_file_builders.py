"""Builders for the results file fix tests (#71).

Made-up data only.
"""

import csv
import io
from collections.abc import Sequence
from datetime import date

from django.contrib.auth.models import Permission

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.csv_format import COLUMNS
from apps.matches.models import (
    GameTarget,
    Match,
    MatchFormat,
    MatchType,
    ResultsFile,
)
from apps.matches.results_files import create_results_file
from apps.matches.services import record_match
from apps.matches.tests.factories import direct_application
from apps.players.models import Player


def organizer_member() -> tuple[Event, User]:
    event: Event = EventFactory.create(organizer=verified_organizer())
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    return event, member


def moderator() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="matches", codename="moderate_match"
        )
    )
    return account


def row(a: Player, b: Player, loser: int, *, name_a: str | None = None) -> list[str]:
    return (
        ["S", "SIDEOUT", "", "2026-06-01"]
        + [a.display_name if name_a is None else name_a, a.public_code, "", ""]
        + [b.display_name, b.public_code, "", ""]
        + ["11", str(loser)]
        + [""] * 8
    )


def upload(member: User, event: Event, rows: Sequence[list[str]]) -> ResultsFile:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    return create_results_file(
        account=member,
        event=event,
        content=out.getvalue().encode(),
        game_target=GameTarget.ELEVEN,
        location="",
    )


def another_senders_match(a: Player, b: Player, loser: int = 3) -> Match:
    """A direct match of an application with ``row``'s players and date and
    other scores. It holds each row it may repeat, since nobody said they
    are two matches."""
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=[a],
        team_b=[b],
        games=((11, loser),),
        played_on=date(2026, 6, 1),
        submitted_by_application=direct_application(trial=False),
        external_id="made-up-other-sender",
        match_type=MatchType.TOURNAMENT,
    ).match
