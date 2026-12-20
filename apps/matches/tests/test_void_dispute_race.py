"""Concurrent changes to one disputed void give one outcome (#586, ADR
0131).

Two sessions act on the same void at once. The first holds its locks
until the second is seen waiting for one (in ``pg_stat_activity``), then
commits, so the second decides on what the first wrote. Whatever the pair,
the dispute ends one way, at most one match corrects the void, and no
result counts twice. The expiry only tries the locks, so it never waits.

Runs in real transactions. The audit table refuses the teardown's flush
once it has a row, so no Audit Event is written here, and the Organizer is
verified by a raw write. Made-up data only.
"""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerFactory, OrganizerMemberFactory
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import counting, services, workflow
from apps.matches.models import Match, MatchFormat, MatchStatus, VoidDispute
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import DoublesMatchFactory
from apps.matches.tests.test_direct_authority_race import _waits_on_a_lock
from apps.matches.tests.void_dispute_builders import REASON, age_disputes
from apps.matches.workflow import (
    MatchStateError,
    correct_voided_match,
    expire_disputes_and_holds,
    restore_voided_match,
    uphold_void,
    withdraw_void_dispute,
)
from apps.players.models import Player
from apps.ratings import tasks as rating_tasks

pytestmark = pytest.mark.django_db(transaction=True)


class Case:
    """One voided match with one open dispute, and who acts on it."""

    def __init__(self) -> None:
        organizer: Organizer = OrganizerFactory.create()
        now = timezone.now()
        Organizer.objects.filter(pk=organizer.pk).update(
            verified_at=now,
            verified_by=UserFactory.create(),
            evidence_level="basic",
            trial_ended_at=now,
        )
        self.event: Event = EventFactory.create(organizer=organizer)
        self.members: list[User] = [UserFactory.create() for _ in range(2)]
        for member in self.members:
            OrganizerMemberFactory.create(organizer=organizer, account=member)
        self.match: Match = DoublesMatchFactory.create(
            event=self.event,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=self.members[0],
            status=MatchStatus.VOIDED,
        )
        rows = self.match.participants.select_related("player").order_by("pk")
        self.players: list[Player] = [row.player for row in rows]
        VoidDispute.objects.create(match=self.match, player=self.players[0])

    def restore(self, member: int = 0) -> object:
        return restore_voided_match(
            self.match, actor=self.members[member], reason=REASON
        )

    def correct(self, member: int = 0) -> object:
        return correct_voided_match(
            self.match,
            actor=self.members[member],
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=self.players[:2],
            team_b=self.players[2:],
            games=WORKFLOW_GAMES,
            played_on=WORKFLOW_PLAYED_ON,
        )

    def uphold(self, member: int = 0) -> object:
        return uphold_void(self.match, actor=self.members[member], reason=REASON)

    def withdraw(self, member: int = 0) -> object:
        return withdraw_void_dispute(self.match, actor=self.players[0].account)

    def record_again(self, member: int = 0) -> object:
        games = self.match.games.order_by("game_number")
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=self.players[:2],
            team_b=self.players[2:],
            games=list(games.values_list("team_a_score", "team_b_score")),
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=self.members[member],
            event=self.event,
        )

    def expire(self, member: int = 0) -> object:
        expired = expire_disputes_and_holds()
        if expired == 0:
            raise MatchStateError
        return expired

    def outcome(self) -> str:
        return VoidDispute.objects.get(match=self.match).outcome

    def standing(self) -> int:
        """How many matches of this lineup are not voided."""
        return Match.objects.exclude(status=MatchStatus.VOIDED).count()


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Case:
    for module in (services, workflow):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)
    for module, name in (
        (services, "schedule_recorded_notice"),
        (counting, "schedule_hold_notices"),
    ):
        monkeypatch.setattr(module, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rating_tasks.update_ratings_for_match, "delay", lambda *args: None
    )
    return Case()


type Step = Callable[[], object]


def _outcome(step: Step) -> str:
    try:
        step()
    except MatchStateError:
        return "state"
    except DuplicateMatchError:
        return "duplicate"
    except Exception as error:
        # A deadlock or a broken constraint: fail with its class.
        return type(error).__name__
    return "done"


def _race(
    monkeypatch: pytest.MonkeyPatch, first: Step, second: Step, *, waits: bool = True
) -> tuple[str, str]:
    """Run ``first`` up to its last write, then ``second``, and let both end.

    Returns both outcomes. ``second`` must wait on a lock when ``waits``,
    and end while ``first`` still holds its locks when not."""
    holding, release = threading.Event(), threading.Event()
    results: dict[str, str] = {}
    first_id: list[int] = []

    def pausing(original: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            result = original(*args, **kwargs)
            if threading.get_ident() in first_id and not holding.is_set():
                holding.set()
                release.wait(timeout=15)
            return result

        return call

    for module, name in (
        (workflow, "_close_void_disputes"),
        (services, "insert_draft"),
    ):
        monkeypatch.setattr(module, name, pausing(getattr(module, name)))

    def run(name: str, step: Step) -> None:
        if name == "first":
            first_id.append(threading.get_ident())
        try:
            results[name] = _outcome(step)
        finally:
            connection.close()

    one = threading.Thread(target=run, args=("first", first))
    two = threading.Thread(target=run, args=("second", second))
    one.start()
    assert holding.wait(timeout=15)
    two.start()
    if waits:
        assert _waits_on_a_lock()
    else:
        two.join(timeout=15)
        assert not two.is_alive()
    release.set()
    one.join(timeout=30)
    two.join(timeout=30)
    return results["first"], results["second"]


SETTLED = {"restore": "restored", "correct": "corrected", "uphold": "upheld"}


@pytest.mark.parametrize("second", ["restore", "correct", "uphold"])
@pytest.mark.parametrize("first", ["restore", "correct", "uphold"])
def test_two_settlements_give_one_outcome(
    case: Case, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    results = _race(
        monkeypatch,
        lambda: getattr(case, first)(0),
        lambda: getattr(case, second)(1),
    )

    assert results == ("done", "state")
    assert case.outcome() == SETTLED[first]
    made = 0 if first == "uphold" else 1
    assert Match.objects.filter(corrects=case.match).count() == made
    assert case.standing() == made


@pytest.mark.parametrize("settle", ["restore", "correct", "uphold"])
@pytest.mark.parametrize("settle_first", [True, False])
def test_a_withdrawal_and_a_settlement_give_one_outcome(
    case: Case, monkeypatch: pytest.MonkeyPatch, settle: str, settle_first: bool
) -> None:
    steps: list[Step] = [getattr(case, settle), case.withdraw]
    first, second = steps if settle_first else reversed(steps)

    assert _race(monkeypatch, first, second) == ("done", "state")

    assert case.outcome() == (SETTLED[settle] if settle_first else "withdrawn")
    assert case.standing() == (1 if settle_first and settle != "uphold" else 0)


@pytest.mark.parametrize("settle", ["restore", "correct", "uphold"])
@pytest.mark.parametrize("settle_first", [True, False])
def test_an_expiry_and_a_settlement_give_one_outcome(
    case: Case, monkeypatch: pytest.MonkeyPatch, settle: str, settle_first: bool
) -> None:
    age_disputes(case.match, datetime.now(UTC) - timedelta(days=400))
    steps: list[Step] = [getattr(case, settle), case.expire]
    first, second = steps if settle_first else reversed(steps)

    # The expiry never waits: it leaves a held match for its next run.
    results = _race(monkeypatch, first, second, waits=not settle_first)

    assert results == ("done", "state")
    assert case.outcome() == (SETTLED[settle] if settle_first else "expired")
    assert case.standing() == (1 if settle_first and settle != "uphold" else 0)


@pytest.mark.parametrize("restore_first", [True, False])
def test_a_restore_and_the_same_result_recorded_again_give_one_match(
    case: Case, monkeypatch: pytest.MonkeyPatch, restore_first: bool
) -> None:
    steps: list[Step] = [case.restore, lambda: case.record_again(1)]
    first, second = steps if restore_first else reversed(steps)

    assert _race(monkeypatch, first, second) == ("done", "duplicate")

    assert case.standing() == 1
    # A refused restore leaves the dispute open.
    assert case.outcome() == ("restored" if restore_first else "")
