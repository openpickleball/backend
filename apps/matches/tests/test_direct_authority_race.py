"""A suspension that commits while a direct match's write waits refuses it
(#555, ADR 0128).

``record_match``, ``edit_match``, and ``void_match`` read direct
authority again under the application row's ``FOR KEY SHARE`` lock
(``hold_direct_authority``). A suspension holds the row ``FOR UPDATE``
until it commits, so the write waits (seen in ``pg_stat_activity``) and
then finds the application suspended. Runs in real transactions; the
suspension is a raw write and the workflow's Audit Events are switched
off, so no audit row is left for the teardown's flush. Made-up data
only.
"""

import threading
import time
from collections.abc import Callable

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.matches import services, workflow
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.permissions import (
    MatchActionDenied,
    MatchPermissionDenied,
    has_direct_authority,
)
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application, end_direct_trial_for_test
from apps.matches.workflow import edit_match, void_match
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)


def _waits_on_a_lock(timeout: float = 10.0) -> bool:
    """True once another backend of this database waits on a lock; False
    when none does within ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )
            row = cursor.fetchone()
        if row is not None and row[0] > 0:
            return True
        time.sleep(0.05)
    return False


def _race(
    application: PartnerApplication, act: Callable[[], object]
) -> tuple[list[str], bool]:
    """Run ``act`` while another transaction holds ``application``'s row
    ``FOR UPDATE``, wait until ``act`` waits on a lock, then suspend the
    application and commit. Returns ``act``'s outcome and whether it was
    seen waiting."""
    locked = threading.Event()
    release = threading.Event()
    outcome: list[str] = []

    def suspend() -> None:
        try:
            with transaction.atomic():
                PartnerApplication.objects.select_for_update().get(pk=application.pk)
                locked.set()
                release.wait(timeout=15)
                PartnerApplication.objects.filter(pk=application.pk).update(
                    suspended_at=timezone.now()
                )
        finally:
            connection.close()

    def run() -> None:
        try:
            locked.wait(timeout=10)
            act()
            outcome.append("done")
        except (MatchPermissionDenied, MatchActionDenied):
            outcome.append("refused")
        finally:
            connection.close()

    suspender = threading.Thread(target=suspend)
    runner = threading.Thread(target=run)
    suspender.start()
    locked.wait(timeout=10)
    runner.start()
    waited = _waits_on_a_lock()
    release.set()
    suspender.join(timeout=30)
    runner.join(timeout=30)
    return outcome, waited


def _record(application: PartnerApplication, players: list[Player]) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_application=application,
        match_type=MatchType.TOURNAMENT,
    ).match


@pytest.fixture
def no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The audit table refuses the teardown's flush once it has a row.
    for module in (services, workflow):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)


def test_a_suspension_committed_while_record_match_waits_refuses_it() -> None:
    application = direct_application()
    players = [PlayerFactory.create() for _ in range(4)]

    outcome, waited = _race(application, lambda: _record(application, players))

    assert waited
    assert outcome == ["refused"]
    assert not Match.objects.exists()
    assert not has_direct_authority(application)


@pytest.mark.usefixtures("no_audit")
def test_a_suspension_committed_while_void_match_waits_refuses_it() -> None:
    application = direct_application()
    match = _record(application, [PlayerFactory.create() for _ in range(4)])
    end_direct_trial_for_test(application)

    outcome, waited = _race(application, lambda: void_match(match, actor=application))

    assert waited
    assert outcome == ["refused"]
    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING


@pytest.mark.usefixtures("no_audit")
def test_a_suspension_committed_while_edit_match_waits_refuses_it() -> None:
    application = direct_application()
    players = [PlayerFactory.create() for _ in range(4)]
    match = _record(application, players)
    end_direct_trial_for_test(application)

    outcome, waited = _race(
        application,
        lambda: edit_match(
            match,
            actor=application,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 1), (11, 2)),
            played_on=WORKFLOW_PLAYED_ON,
        ),
    )

    assert waited
    assert outcome == ["refused"]
    assert Match.objects.count() == 1
    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING
