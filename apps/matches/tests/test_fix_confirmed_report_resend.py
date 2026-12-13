"""A player's report that an app's duplicate confirmed, then disputed, is
not sent again past its players (#558, ADR 0128).

The app did not submit the report, but it made the report count
(``match.confirm``, rule ``direct_duplicate``). Once a player disputes it,
the same result from that app, as a near copy, a resend, or a correction,
waits for its players, as a repeat of the app's own disputed match does.
A report the app never confirmed stays outside the rule, so a ``pending``
answer never tells an app about another's dispute. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.matches import services
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import (
    confirm_match,
    dispute_match,
    edit_match,
    expire_disputes_and_holds,
    withdraw_dispute,
)
from apps.partners.models import PartnerApplication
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
    """Player 0's report, which the app's exact copy confirmed."""
    made = _report(players)
    assert _send(app, players).pk == made.pk
    made.refresh_from_db()
    assert made.status == MatchStatus.CONFIRMED
    return made


def _waits(match: Match) -> None:
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
    assert match.application_trial is True


COPIES: dict[str, Any] = {
    "day_before": lambda players: {"played_on": WORKFLOW_PLAYED_ON - DAY},
    "other_scores": lambda players: {"games": OTHER_GAMES},
    "swapped_partners": lambda players: {
        "team_a": [players[0], players[2]],
        "team_b": [players[1], players[3]],
    },
}


@pytest.mark.parametrize("copy", COPIES)
def test_a_copy_of_the_disputed_report_waits(
    copy: str, app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)

    _waits(_send(app, players, **COPIES[copy](players)))


def test_a_resend_after_the_dispute_expired_waits(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    assert expire_disputes_and_holds(now=timezone.now() + 31 * DAY) == 1

    _waits(_send(app, players))


def test_a_resend_after_the_disputer_corrected_it_waits(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    edit_match(
        report,
        actor=players[3].account,
        as_player=True,
        **_content(players, games=OTHER_GAMES),
    )

    _waits(_send(app, players))


def test_an_unrelated_match_corrected_into_it_waits(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    unrelated = _send(app, [PlayerFactory.create() for _ in range(4)])
    assert unrelated.status == MatchStatus.CONFIRMED

    corrected = edit_match(unrelated, actor=app, **_content(players, games=OTHER_GAMES))

    _waits(corrected)


# What stays outside the rule.


def test_an_undisputed_report_holds_back_nothing(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    copy = _send(app, players, games=OTHER_GAMES)

    assert copy.status == MatchStatus.CONFIRMED


def test_a_withdrawn_dispute_holds_back_nothing(
    app: PartnerApplication, report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)
    withdraw_dispute(report, actor=players[3].account)

    assert _send(app, players, games=OTHER_GAMES).status == MatchStatus.CONFIRMED


def test_another_apps_confirmed_report_is_not_told(
    report: Match, players: list[Player]
) -> None:
    dispute_match(report, actor=players[3].account)

    copy = _send(direct_application(trial=False), players, games=OTHER_GAMES)

    assert copy.status == MatchStatus.CONFIRMED


def test_a_report_its_players_confirmed_is_not_told(
    app: PartnerApplication, players: list[Player]
) -> None:
    made = _report(players)
    for player in (players[0], players[2]):
        confirm_match(made, actor=player.account)
    dispute_match(made, actor=players[3].account)

    copy = _send(app, players, games=OTHER_GAMES)

    assert copy.status == MatchStatus.CONFIRMED
