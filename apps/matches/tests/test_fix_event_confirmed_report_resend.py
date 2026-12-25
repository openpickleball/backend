"""A player's report that an app confirmed through an Event, then
disputed, is not sent again past its players (#558, ADR 0128).

An app approved for direct submission may also act for a verified
Organizer. Its Event submission then confirms a player's identical report
(``match.confirm``, with no rule). Once a player disputes that report, the
app's direct submission of the same result waits for its players, as it
does when a direct submission confirmed the report. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import services
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import (
    dispute_match,
    edit_match,
    expire_disputes_and_holds,
    withdraw_dispute,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OTHER_GAMES = ((11, 1), (11, 2))
DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def _real_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real length of "near" dates, with the age limit still off."""
    monkeypatch.setattr(services, "MATCH_MAX_AGE_DAYS", 30)
    monkeypatch.setattr(services, "earliest_played_on", lambda received_on: date.min)


@pytest.fixture
def app() -> PartnerApplication:
    return direct_application(trial=False)


def _content(players: list[Player], **values: Any) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
        **values,
    }


def _send(
    application: PartnerApplication, players: list[Player], **values: Any
) -> Match:
    return record_match(
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        **_content(players, **values),
    ).match


def _report(players: list[Player]) -> Match:
    return record_match(submitted_by_user=players[0].account, **_content(players)).match


@pytest.fixture
def report(app: PartnerApplication, players: list[Player]) -> Match:
    """Player 0's report, which the app's Event submission confirmed."""
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=app)
    made = _report(players)
    recorded = record_match(
        submitted_by_application=app,
        event=EventFactory.create(organizer=organizer),
        **_content(players),
    )
    assert (recorded.match.pk, recorded.created) == (made.pk, False)
    made.refresh_from_db()
    assert made.status == MatchStatus.CONFIRMED
    assert made.event_id is None
    event = AuditEvent.objects.get(
        action=AuditAction.MATCH_CONFIRM, target_object_id=str(made.pk)
    )
    assert event.after == {"status": "confirmed"}
    return made


def _waits(match: Match) -> None:
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
    assert match.application_trial is True


def test_a_near_copy_of_the_disputed_report_waits(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)

    _waits(_send(app, players, played_on=WORKFLOW_PLAYED_ON - DAY))


def test_a_resend_after_the_dispute_expired_waits(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    assert expire_disputes_and_holds(now=timezone.now() + 31 * DAY) == 1

    _waits(_send(app, players))


def test_a_new_report_after_the_dispute_expired_is_not_confirmed(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    assert expire_disputes_and_holds(now=timezone.now() + 31 * DAY) == 1
    again = _report(players)

    with pytest.raises(DuplicateMatchError):
        _send(app, players)

    again.refresh_from_db()
    assert again.status == MatchStatus.PENDING


def test_an_unrelated_match_corrected_into_it_waits(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    unrelated = _send(app, [PlayerFactory.create() for _ in range(4)])
    assert unrelated.status == MatchStatus.CONFIRMED

    _waits(edit_match(unrelated, actor=app, **_content(players, games=OTHER_GAMES)))


# What stays outside the rule.


def test_a_withdrawn_dispute_holds_back_nothing(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    withdraw_dispute(report, actor=players[3].account)

    assert _send(app, players, games=OTHER_GAMES).status == MatchStatus.CONFIRMED


def test_another_app_is_not_told(report: Match, players: list[Player]) -> None:
    dispute_match(report, actor=players[3].account)

    copy = _send(direct_application(trial=False), players, games=OTHER_GAMES)

    assert copy.status == MatchStatus.CONFIRMED
