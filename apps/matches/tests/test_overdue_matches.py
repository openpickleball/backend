"""``overdue_matches``: what the daily expiry of disputes and holds would
void now (#789). Made-up data only.

Each case compares it with what ``expire_disputes_and_holds`` then really
voids, so the two cannot drift apart.
"""

from datetime import datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.audit.models import AuditAction
from apps.events.models import Event
from apps.matches.models import (
    FlagReason,
    FlagResolution,
    Match,
    MatchFlag,
    MatchStatus,
)
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    an_event,
    confirm_report,
    direct_sender,
    event_sender,
    report,
)
from apps.matches.tests.void_dispute_builders import (
    event_match,
    events_of,
    member_of,
    organizer_void,
)
from apps.matches.workflow import (
    dispute_match,
    dispute_void,
    expire_disputes_and_holds,
    overdue_matches,
    withdraw_dispute,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _default_periods(settings: Settings) -> None:
    settings.MATCH_DISPUTE_EXPIRY_DAYS = 30
    settings.MATCH_DUPLICATE_HOLD_DAYS = 14


def _in_days(days: int) -> datetime:
    return timezone.now() + timedelta(days=days)


def _live() -> set[int]:
    return set(
        Match.objects.exclude(status=MatchStatus.VOIDED).values_list("pk", flat=True)
    )


def _assert_same_as_the_job(now: datetime) -> set[int]:
    """The ids ``overdue_matches`` gives, which the job then voids."""
    found = overdue_matches(now)
    before = _live()
    expire_disputes_and_holds(now=now)
    assert found == before - _live()
    return found


def _confirmed(players: list[Player], games: tuple[tuple[int, int], ...]) -> Match:
    return confirm_report(report(players, games), players)


def test_a_dispute_past_its_period_is_overdue(players: list[Player]) -> None:
    match = _confirmed(players, S1)
    dispute_match(match, actor=players[0].account)

    assert _assert_same_as_the_job(_in_days(29)) == set()
    assert _assert_same_as_the_job(_in_days(31)) == {match.pk}


def test_a_withdrawn_dispute_is_not_overdue(players: list[Player]) -> None:
    match = _confirmed(players, S1)
    dispute_match(match, actor=players[0].account)
    withdraw_dispute(match, actor=players[0].account)

    assert _assert_same_as_the_job(_in_days(31)) == set()


def test_the_newer_match_of_a_hold_past_its_period_is_overdue(
    players: list[Player],
) -> None:
    _confirmed(players, S1)
    newer = _confirmed(players, S2)

    assert _assert_same_as_the_job(_in_days(13)) == set()
    assert _assert_same_as_the_job(_in_days(15)) == {newer.pk}


def test_a_hold_whose_other_match_the_same_run_voids_is_not_overdue(
    players: list[Player],
) -> None:
    """Three matches hold each other. The second is voided first, by its
    dispute, and the third by the first."""
    first, second, third = (_confirmed(players, games) for games in (S1, S2, S3))
    dispute_match(second, actor=players[0].account)

    found = _assert_same_as_the_job(_in_days(31))

    assert found == {second.pk, third.pk}
    assert first.pk in _live()


def test_a_chain_of_holds_stops_at_the_one_already_voided(
    players: list[Player],
) -> None:
    """The third match is held only by the second, which the run voids for
    the first, so nothing holds the third one after that."""
    first, second, third = (_confirmed(players, games) for games in (S1, S2, S3))
    MatchFlag.objects.filter(match=third, duplicate_of=first).update(
        resolution=FlagResolution.APPROVED, resolved_at=timezone.now()
    )

    assert _assert_same_as_the_job(_in_days(15)) == {second.pk}


def test_a_report_whose_twin_counts_only_after_the_run_voids_a_dispute(
    players: list[Player],
) -> None:
    """The twin is held by a disputed match. The run voids that one, so the
    twin counts again, and the report is voided in the same run."""
    told = report(players, S1)
    twin = event_sender(an_event()).send(players, S1)
    other = direct_sender().send(players, S2)
    assert (
        MatchFlag.objects.filter(reason=FlagReason.POSSIBLE_DUPLICATE, resolved_at=None)
        .filter(match=other, duplicate_of=twin)
        .exists()
    )
    dispute_match(other, actor=players[0].account)
    assert not twin.is_counted()

    assert _assert_same_as_the_job(_in_days(31)) == {other.pk, told.pk}


def test_a_match_loses_the_place_of_a_report_the_same_run_voids(
    players: list[Player],
) -> None:
    """One sender tells the report again as two matches. One of them counts,
    so the run voids the report. The other had the report's place before
    ``rival``, and is the newer one without it, so ``rival`` stays."""
    told = report(players, S1)
    rival = direct_sender().send(players, S2)
    sender = event_sender(an_event())
    second = sender.send(players, S1)
    counts = sender.send(players, S1)
    confirm_report(told, players)
    MatchFlag.objects.filter(match=counts, duplicate_of=rival).update(
        resolution=FlagResolution.APPROVED, resolved_at=timezone.now()
    )
    assert counts.is_counted()
    assert MatchFlag.objects.filter(
        match=second, duplicate_of=rival, resolved_at=None
    ).exists()

    assert _assert_same_as_the_job(_in_days(15)) == {told.pk}


def test_a_dispute_of_a_void_is_not_overdue(
    event: Event, players: list[Player]
) -> None:
    member = member_of(event)
    match = event_match(event, players, member)
    organizer_void(match, member)
    dispute_void(match, actor=players[0].account)

    assert _assert_same_as_the_job(_in_days(31)) == set()
    assert events_of(match, AuditAction.MATCH_VOID_DISPUTE_EXPIRE)


def test_it_writes_nothing(players: list[Player]) -> None:
    _confirmed(players, S1)
    newer = _confirmed(players, S2)
    dispute_match(newer, actor=players[0].account)

    with CaptureQueriesContext(connection) as captured:
        overdue_matches(_in_days(31))

    assert captured.captured_queries
    for query in captured.captured_queries:
        assert query["sql"].startswith("SELECT")
        assert "FOR UPDATE" not in query["sql"]
        assert "advisory" not in query["sql"]
