"""A change to an application that commits while its vouch, its void or
correction of a disputed match, or its confirming duplicate waits is seen
(#558, ADR 0128).

Each reads direct authority and the trial again under the application
row's ``FOR KEY SHARE`` lock (``hold_direct_authority``). The change holds
the row ``FOR UPDATE`` until it commits, so the action waits and then
finds the application suspended, without its approval, or in a new trial.
Runs in real transactions, as ``test_direct_authority_race.py`` does.
Made-up data only.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.matches import services, workflow
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType, MatchVouch
from apps.matches.permissions import MatchActionDenied, MatchPermissionDenied
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.tests.test_direct_authority_race import _waits_on_a_lock
from apps.matches.workflow import (
    MatchStateError,
    confirm_match,
    dispute_match,
    edit_match,
    void_match,
    vouch_for_match,
)
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import services as rating_services

pytestmark = pytest.mark.django_db(transaction=True)

REASON = "Made-up reason."
OTHER_GAMES = ((11, 1), (11, 2))

# What commits while the action waits, and the error the action then gets.
CHANGES: dict[str, tuple[Callable[[], dict[str, Any]], str]] = {
    "suspended": (lambda: {"suspended_at": timezone.now()}, "refused"),
    "withdrawn": (
        lambda: {
            "direct_approved_at": None,
            "direct_approved_by": None,
            "direct_trial_ended_at": None,
        },
        "refused",
    ),
    "new_trial": (lambda: {"direct_trial_ended_at": None}, "state"),
}


def _race(
    application: PartnerApplication,
    change: Callable[[], dict[str, Any]],
    act: Callable[[], object],
) -> tuple[list[str], bool]:
    """Run ``act`` while another transaction holds ``application``'s row,
    wait until ``act`` waits on a lock, then write ``change`` and commit.
    Returns ``act``'s outcome and whether it was seen waiting."""
    locked = threading.Event()
    release = threading.Event()
    outcome: list[str] = []

    def write() -> None:
        try:
            with transaction.atomic():
                row = PartnerApplication.objects.select_for_update()
                row.get(pk=application.pk)
                locked.set()
                release.wait(timeout=15)
                PartnerApplication.objects.filter(pk=application.pk).update(**change())
        finally:
            connection.close()

    def run() -> None:
        try:
            act()
            outcome.append("done")
        except (MatchPermissionDenied, MatchActionDenied):
            outcome.append("refused")
        except MatchStateError:
            outcome.append("state")
        except DuplicateMatchError:
            outcome.append("duplicate")
        finally:
            connection.close()

    writer = threading.Thread(target=write)
    runner = threading.Thread(target=run)
    writer.start()
    assert locked.wait(timeout=10)
    runner.start()
    waited = _waits_on_a_lock()
    release.set()
    writer.join(timeout=30)
    runner.join(timeout=30)
    return outcome, waited


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The audit table refuses the teardown's flush once it has a row.
    for module in (services, workflow, rating_services):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def application() -> PartnerApplication:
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


def _send(application: PartnerApplication, players: list[Player]) -> Match:
    return record_match(
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        **_content(players),
    ).match


def _report(players: list[Player], **values: Any) -> Match:
    match = record_match(
        submitted_by_user=players[0].account, **_content(players, **values)
    ).match
    return confirm_match(match, actor=players[0].account)


@pytest.mark.parametrize("change", CHANGES)
def test_a_vouch_that_waits_is_refused(
    change: str, application: PartnerApplication, players: list[Player]
) -> None:
    confirm_match(_report(players, games=OTHER_GAMES), actor=players[2].account)
    match = _send(application, players)
    values, expected = CHANGES[change]

    outcome, waited = _race(
        application, values, lambda: vouch_for_match(match, actor=application)
    )

    assert waited
    assert outcome == [expected]
    assert not MatchVouch.objects.exists()


@pytest.mark.parametrize("how", ["void", "correct"])
@pytest.mark.parametrize("change", CHANGES)
def test_a_dispute_the_app_ends_while_it_waits_stays(
    change: str, how: str, application: PartnerApplication, players: list[Player]
) -> None:
    match = dispute_match(_send(application, players), actor=players[2].account)
    values, expected = CHANGES[change]

    def void() -> None:
        void_match(match, actor=application, reason=REASON)

    def correct() -> None:
        edit_match(match, actor=application, reason=REASON, **_content(players))

    outcome, waited = _race(application, values, void if how == "void" else correct)

    assert waited
    assert outcome == [expected]
    assert Match.objects.get().status == MatchStatus.DISPUTED


@pytest.mark.parametrize(
    ("change", "expected"),
    [("suspended", "refused"), ("withdrawn", "refused"), ("new_trial", "duplicate")],
)
def test_a_duplicate_that_waits_confirms_no_report(
    change: str, expected: str, application: PartnerApplication, players: list[Player]
) -> None:
    report = _report(players)

    outcome, waited = _race(
        application, CHANGES[change][0], lambda: _send(application, players)
    )

    assert waited
    assert outcome == [expected]
    assert Match.objects.get(pk=report.pk).status == MatchStatus.PENDING


def test_two_apps_confirm_one_report_once(players: list[Player]) -> None:
    """Both wait for nothing but the lineup lock: one confirms the report,
    the other finds an exact duplicate, and neither deadlocks."""
    report = _report(players)
    apps = [direct_application(trial=False) for _ in range(2)]
    barrier = threading.Barrier(2)
    outcome: list[str] = []

    def send(application: PartnerApplication) -> None:
        try:
            barrier.wait(timeout=10)
            assert _send(application, players).pk == report.pk
            outcome.append("confirmed")
        except DuplicateMatchError:
            outcome.append("duplicate")
        finally:
            connection.close()

    threads = [threading.Thread(target=send, args=(app,)) for app in apps]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(outcome) == ["confirmed", "duplicate"]
    assert Match.objects.get().status == MatchStatus.CONFIRMED
