"""One change tells each recipient once of each match it holds (#712).

A change can begin several holds on one match: a void wakes two player
reports, or a correction is a new match and wakes a report too. The holds
that began together are one piece of news, so none of them counts as one
the match was told of before, and nobody is told twice. Made-up data only.
"""

from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest

from apps.matches.models import Match, MatchFormat
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    ResultsSheet,
    an_event,
    confirm_report,
    direct_sender,
    four_players,
    member_of,
    report,
)
from apps.matches.workflow import edit_match, void_match
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]


def _told(match: Match) -> Counter[int]:
    """How many hold notices each account got for ``match``."""
    return Counter(
        Notification.objects.filter(kind="match_held", match=match).values_list(
            "account_id", flat=True
        )
    )


def test_a_match_two_reports_hold_at_once_is_told_once(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = four_players()
    everyone = Counter(player.account_id for player in players)
    with django_capture_on_commit_callbacks(execute=True):
        one = report(players, S1)
        two = report(players, S1, separate_from=[one.public_code or ""])
    app = direct_sender()
    with django_capture_on_commit_callbacks(execute=True):
        twin, held = app.send(players, S1), app.send(players, S2)
    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(one, players)
    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(two, players)
    assert not _told(held)

    with django_capture_on_commit_callbacks(execute=True):
        void_match(twin, actor=app.application)

    assert not held.is_counted()
    assert _told(held) == everyone
    assert _told(one) == everyone
    assert _told(two) == everyone


def test_a_match_two_confirmations_hold_is_told_once_when_both_commit_first(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = four_players()
    everyone = Counter(player.account_id for player in players)
    one = report(players, S1)
    two = report(players, S1, separate_from=[one.public_code or ""])
    held = direct_sender().send(players, S2)

    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(one, players)
        confirm_report(two, players)

    assert not held.is_counted()
    assert _told(held) == everyone


def test_a_correction_that_wakes_a_report_tells_each_side_once(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = four_players()
    event = an_event()
    member = member_of(event)
    with django_capture_on_commit_callbacks(execute=True):
        reported = report(players, S1)
        [twin] = ResultsSheet(event, member, ((S1, 1),)).send_all(players)
    assert twin is not None
    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(reported, players)
    assert not _told(reported)

    with django_capture_on_commit_callbacks(execute=True):
        corrected = edit_match(
            twin,
            actor=member,
            reason="Made-up reason.",
            as_organizer=True,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=S3,
            played_on=WORKFLOW_PLAYED_ON,
        )

    assert _told(reported) == Counter(player.account_id for player in players)
    assert _told(corrected) == Counter([member.pk])
