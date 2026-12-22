"""Builders for the tests of an Organizer's void of a results file (#761).

Made-up data only.
"""

from collections.abc import Sequence
from datetime import timedelta
from unittest import mock

from allauth.mfa.models import Authenticator
from django.utils import timezone

from apps.accounts.models import User
from apps.clubs.models import OrganizerMember
from apps.events.models import Event
from apps.matches import tasks
from apps.matches.models import (
    BulkVoidRun,
    Match,
    MatchStatus,
    ResultsFile,
)
from apps.matches.results_files import process_results_file
from apps.matches.tests.results_file_builders import row, upload
from apps.matches.tests.void_dispute_builders import unverify
from apps.matches.workflow import confirm_match, start_results_file_void
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

REASON = "Made-up reason: the wrong file."

# What can take a member's authority away, by name (``take_away``).
AUTHORITY_LOSSES = (
    "unverified",
    "membership removed",
    "two-factor removed",
    "new member hold",
    "deactivated",
)


def pairs(count: int) -> list[Player]:
    """``count`` pairs of new Players, two in a row for each match."""
    return [PlayerFactory.create() for _ in range(count * 2)]


def uploaded(
    member: User,
    event: Event,
    players: Sequence[Player],
    *,
    loser: int = 7,
    process: bool = True,
) -> ResultsFile:
    """A results file with one singles match for each pair of ``players``,
    processed unless ``process`` is False."""
    rows = [
        row(players[n], players[n + 1], loser) for n in range(0, len(players) - 1, 2)
    ]
    with mock.patch.object(tasks.process_results_file, "delay"):
        results_file = upload(member, event, rows)
    if process:
        process_results_file(results_file.pk)
    return ResultsFile.objects.get(pk=results_file.pk)


def matches_of(results_file: ResultsFile) -> list[Match]:
    """The file's matches, in its order, read again."""
    return list(
        Match.objects.filter(
            submission_batch_id=results_file.submission_batch_id
        ).order_by("sequence", "pk")
    )


def statuses(results_file: ResultsFile) -> list[str]:
    return [match.status for match in matches_of(results_file)]


def confirm_by_players(match: Match) -> Match:
    """Confirm a pending singles match for both teams."""
    accounts = [
        participant.player.account
        for participant in match.participants.select_related("player__account")
    ]
    for account in accounts:
        match = confirm_match(match, actor=account)
    assert match.status == MatchStatus.CONFIRMED
    return match


def start(results_file: ResultsFile, member: User) -> BulkVoidRun:
    return start_results_file_void(results_file, actor=member, reason=REASON)


def take_away(loss: str, event: Event, member: User) -> None:
    """End ``member``'s authority over ``event``'s matches."""
    membership = OrganizerMember.objects.filter(
        organizer_id=event.organizer_id, account=member
    )
    match loss:
        case "unverified":
            unverify(event.organizer)
        case "membership removed":
            membership.delete()
        case "two-factor removed":
            Authenticator.objects.filter(user=member).delete()
        case "new member hold":
            membership.update(hold_ends_at=timezone.now() + timedelta(hours=5))
        case "deactivated":
            User.objects.filter(pk=member.pk).update(is_active=False)
        case _:
            raise ValueError(loss)
