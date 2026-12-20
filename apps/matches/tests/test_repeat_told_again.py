"""What a player's report beside its twin, a trusted match with the same
scores, does when one of the two changes (#712, ADR 0148). Made-up data
only.

The report waits while a twin is live, and wakes once the last one is gone:
its other flags hold from then on, and their period begins then.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from itertools import product
from typing import Any

import pytest
from django.conf import settings
from django.utils import timezone

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches.emails import render_hold_notice
from apps.matches.models import (
    FlagReason,
    FlagResolution,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    told_again_q,
)
from apps.matches.services import DuplicateMatchError
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import (
    WORKFLOW_PLAYED_ON,
    SignalLog,
    audit_events_at,
)
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    AppSender,
    Games,
    ResultsSheet,
    an_event,
    attempt,
    confirm_report,
    direct_sender,
    event_sender,
    four_players,
    hold_notices,
    member_of,
    open_holds,
    report,
)
from apps.matches.tests.void_dispute_builders import organizer_void
from apps.matches.workflow import (
    dispute_match,
    edit_match,
    expire_disputes_and_holds,
    matches_vouched_at_own_level,
    vouch_for_match,
    vouchable_holds,
    withdraw_dispute,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason."
HOLD_DAYS: int = settings.MATCH_DUPLICATE_HOLD_DAYS


@pytest.fixture
def players() -> list[Player]:
    return four_players()


@pytest.fixture
def event() -> Event:
    return an_event()


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


def _counted() -> set[Match]:
    return set(Match.objects.counted())


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _expire_in(days: int) -> int:
    return expire_disputes_and_holds(now=timezone.now() + timedelta(days=days))


def _content(
    players: Sequence[Player], games: Games, played_on: date = WORKFLOW_PLAYED_ON
) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": games,
        "played_on": played_on,
    }


def _edit(
    app: AppSender, match: Match, players: Sequence[Player], games: Games
) -> Match:
    return edit_match(match, actor=app.application, **_content(players, games))


# A report confirmed before the Organizer's file


@pytest.mark.parametrize("order", [(0, 1), (1, 0)], ids=["same_first", "other_first"])
def test_a_file_that_lists_a_confirmed_report_adds_only_the_other_row(
    order: tuple[int, int], event: Event, member: User, players: list[Player]
) -> None:
    reported = confirm_report(report(players, S1), players)
    rows = ((S1, None), (S2, None))
    sheet = ResultsSheet(event, member, [rows[index] for index in order])

    made = [match for match in sheet.send_all(players) if match is not None]

    assert len(made) == 1
    assert _counted() == {reported, made[0]}
    assert open_holds() == 0


# Corrections beside a report told again


def test_correcting_only_the_court_keeps_the_report_told_again(
    players: list[Player],
) -> None:
    app = direct_sender()
    reported = report(players, S1)
    trusted = app.send(players, S1)
    confirm_report(reported, players)

    corrected = edit_match(
        trusted, actor=app.application, location="Court 4", **_content(players, S1)
    )

    assert _counted() == {corrected}
    assert reported.is_told_again()


def test_a_second_match_is_corrected_to_the_scores_of_a_report_told_again(
    players: list[Player],
) -> None:
    app = direct_sender()
    reported = report(players, S1)
    first, second = app.send(players, S1), app.send(players, S2)
    confirm_report(reported, players)

    corrected = _edit(app, second, players, S1)

    assert _counted() == {first, corrected}


# The hold period


def test_a_newer_report_named_apart_is_not_lost_with_the_trusted_match(
    event: Event, players: list[Player]
) -> None:
    reported = confirm_report(report(players, S1), players)
    # Named before the dispute: a report named apart from a disputed one is
    # held with it.
    other = report(players, S2, separate_from=[reported.public_code or ""])
    confirm_report(other, players)
    dispute_match(reported, actor=players[2].account)
    trusted = event_sender(event).send(players, S1)
    withdraw_dispute(reported, actor=players[2].account)
    assert _counted() == set()

    _expire_in(HOLD_DAYS + 1)
    _expire_in(HOLD_DAYS + 1)

    assert _status(trusted) == MatchStatus.VOIDED
    assert _counted() == {reported, other}


def test_the_place_of_a_report_begins_the_period_at_its_confirmation(
    event: Event, players: list[Player]
) -> None:
    reported = report(players, S1)
    other = direct_sender().send(players, S2)
    event_sender(event).send(players, S1)
    MatchFlag.objects.update(created_at=timezone.now() - timedelta(days=HOLD_DAYS + 5))
    confirm_report(reported, players)

    assert _expire_in(HOLD_DAYS - 1) == 0
    assert _status(other) == MatchStatus.CONFIRMED


def test_a_report_told_again_waits_while_its_twin_does_not_count(
    event: Event, players: list[Player]
) -> None:
    reported = report(players, S1)
    trusted = event_sender(event).send(players, S1)
    confirm_report(reported, players)
    with audit_events_at(timezone.now() + timedelta(days=HOLD_DAYS)):
        dispute_match(trusted, actor=players[2].account)

    assert _expire_in(HOLD_DAYS + 1) == 0

    withdraw_dispute(trusted, actor=players[2].account)
    assert _expire_in(HOLD_DAYS + 1) == 1
    assert _status(reported) == MatchStatus.VOIDED


def test_the_hold_notice_says_whose_place_counts(players: list[Player]) -> None:
    match = direct_sender().send(players, S1)

    message = render_hold_notice(
        players[0].account, match, team="A", ends_on=date(2026, 7, 1)
    )

    [(html, _mimetype)] = message.alternatives
    for text in (str(message.body), str(html)):
        assert (
            "A match that its players told OPEN about first, and confirmed, keeps "
            "that earlier place." in text
        )


# The report wakes


Wake = Callable[[Match, User, list[Player]], Any]


def _expired(match: Match, member: User, players: list[Player]) -> None:
    with audit_events_at(timezone.now() - timedelta(days=60)):
        dispute_match(match, actor=players[2].account)
    expire_disputes_and_holds()


def _corrected(games: Games, played_on: date = WORKFLOW_PLAYED_ON) -> Wake:
    return lambda match, member, players: edit_match(
        match,
        actor=member,
        reason=REASON,
        as_organizer=True,
        **_content(players, games, played_on),
    )


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda match, member, _: organizer_void(match, member), id="void"),
        pytest.param(_expired, id="expired"),
        pytest.param(_corrected(S3), id="other_scores"),
        pytest.param(
            _corrected(S1, WORKFLOW_PLAYED_ON - timedelta(days=1)), id="other_day"
        ),
    ],
)
def test_a_report_that_wakes_holds_from_then_on(
    change: Wake,
    event: Event,
    member: User,
    players: list[Player],
    signals: SignalLog,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    reported = report(players, S1)
    first, second = ResultsSheet(event, member, ((S1, 1), (S2, 2))).send_all(players)
    assert first is not None
    assert second is not None
    confirm_report(reported, players)
    MatchFlag.objects.update(created_at=timezone.now() - timedelta(days=HOLD_DAYS + 5))
    raw_update(first, created_at=timezone.now() - timedelta(days=61))
    assert _counted() == {first, second}
    signals.changed.clear()

    with django_capture_on_commit_callbacks(execute=True):
        change(first, member, players)

    assert second not in _counted()
    assert signals.changes(second) == [MatchChange.HOLD]
    # One notice for each recipient and match, whatever woke the report.
    assert hold_notices(reported) == Counter(player.account_id for player in players)
    assert hold_notices(second) == Counter([member.pk])

    # Nothing is voided until a full period after it woke.
    assert expire_disputes_and_holds() == 0
    assert _expire_in(HOLD_DAYS - 1) == 0
    assert _expire_in(HOLD_DAYS + 1) >= 1
    assert _status(second) == MatchStatus.VOIDED


def test_a_trusted_match_lets_one_go_that_the_report_held(
    event: Event, member: User, players: list[Player], signals: SignalLog
) -> None:
    """A report of the same scores held the players' other report. The file
    sends both matches, so the first report is told again."""
    other = confirm_report(report(players, S2), players)
    report(players, S1)
    assert _counted() == set()
    signals.changed.clear()

    made = ResultsSheet(event, member, ((S1, 1), (S2, 2))).send_all(players)

    assert made[0] is not None
    assert _counted() == {made[0], other}
    assert signals.changes(other) == [MatchChange.RELEASE]


# Who is asked to vouch


@pytest.mark.parametrize("games", [S1, S2], ids=["same_scores", "other_scores"])
def test_a_report_asks_for_no_vouch_until_it_holds_by_itself(
    games: Games, players: list[Player]
) -> None:
    account = players[0].account
    assert account is not None
    reported = report(players, games)
    trusted = direct_sender().send(players, S1)
    assert set(vouchable_holds(account)) == set()

    confirm_report(reported, players)

    held = set() if games == S1 else {reported, trusted}
    assert set(vouchable_holds(account)) == held
    if held:
        vouch_for_match(reported, actor=account)
        assert matches_vouched_at_own_level(held, account) == {reported.pk}


# Pairs decided before a correction


def test_a_vouched_pair_stays_two_whatever_the_scores_become(
    players: list[Player],
) -> None:
    one, two = direct_sender(), direct_sender()
    first, other = one.send(players, S1), two.send(players, S2)
    vouch_for_match(first, actor=one.application)
    vouch_for_match(other, actor=two.application)

    for games in (S2, S3, S2):
        first = _edit(one, first, players, games)
        assert _counted() == {first, other}


def test_a_pair_another_sender_settled_is_judged_again_when_equal(
    players: list[Player],
) -> None:
    """Only a vouch, not a sender's word, makes two senders' equal matches
    two."""
    one, two = direct_sender(), direct_sender()
    other = one.send(players, S1)
    mine = two.send(players, S2)
    assert attempt(lambda: two.send(players, S1)) is None
    assert _counted() == {other, mine}

    with pytest.raises(DuplicateMatchError):
        _edit(two, mine, players, S1)


def test_an_equal_pair_stays_two_when_one_gets_other_scores(
    players: list[Player],
) -> None:
    app = direct_sender()
    first, second = app.send(players, S1), app.send(players, S1)

    corrected = _edit(app, first, players, S3)

    assert _counted() == {corrected, second}
    assert open_holds() == 0


def test_the_senders_equal_disputed_match_refuses_also_when_vouched_apart(
    event: Event, players: list[Player]
) -> None:
    app = event_sender(event)
    first = app.send(players, S1)
    dispute_match(first, actor=players[2].account)
    second = app.send(players, S2)
    withdraw_dispute(first, actor=players[2].account)
    for match in (first, second):
        vouch_for_match(match, actor=app.application)
    assert _counted() == {first, second}
    dispute_match(first, actor=players[3].account)
    assert _status(first) == MatchStatus.DISPUTED

    with pytest.raises(DuplicateMatchError):
        _edit(app, second, players, S1)


# The two forms of "told again"


@pytest.mark.parametrize("report_is_match", [True, False], ids=["match", "duplicate"])
def test_the_two_forms_of_told_again_agree(report_is_match: bool) -> None:
    """Over every state a report and another match can be in."""
    prints = [("a" * 64, "a" * 64), ("a" * 64, "b" * 64), ("", "")]
    states = list(
        product(MatchStatus, MatchStatus, prints, [False, True], [False, True])
    )
    told = 0
    one = MatchFactory.create(format=MatchFormat.SINGLES)
    assert one.is_player_report
    others = {
        trusted: MatchFactory.create(format=MatchFormat.SINGLES, direct=trusted)
        for trusted in (False, True)
    }
    for report_status, other_status, scores, trusted, resolved in states:
        other = others[trusted]
        assert other.is_player_report != trusted
        sides = (one, other) if report_is_match else (other, one)
        MatchFlag.objects.filter(reason=FlagReason.POSSIBLE_DUPLICATE).update(
            resolution=FlagResolution.APPROVED, resolved_at=timezone.now()
        )
        flag, _made = MatchFlag.objects.update_or_create(
            match=sides[0],
            duplicate_of=sides[1],
            reason=FlagReason.POSSIBLE_DUPLICATE,
            defaults={
                "resolution": FlagResolution.APPROVED if resolved else "",
                "resolved_at": timezone.now() if resolved else None,
            },
        )
        raw_update(one, status=report_status, fingerprint=scores[0], repeat=one.pk)
        raw_update(other, status=other_status, fingerprint=scores[1], repeat=other.pk)

        stored = MatchFlag.objects.get(pk=flag.pk)
        expected = (
            trusted
            and not resolved
            and other_status != MatchStatus.VOIDED
            and scores[0] == scores[1] != ""
        )
        assert stored.twins == ((one, other) if expected else None)
        found = set(Match.objects.filter(told_again_q(), pk__in=[one.pk, other.pk]))
        assert found == ({one} if expected else set())
        assert one.is_told_again() == expected
        counted = set(Match.objects.counted())
        for match in (one, other):
            assert match.is_counted() == (match in counted)
        told += expected
    # Every report status, and every other one but voided.
    assert told == len(MatchStatus) * (len(MatchStatus) - 1)
