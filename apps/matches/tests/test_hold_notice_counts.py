"""How often a change that begins or undoes holds tells people (#712).

One app's match ``held`` stands beside two confirmed player reports, each
told again by a twin of the same app. When a twin goes away its report
wakes and holds ``held``. Every recipient gets one notice for each match,
and none from a change that is rolled back. Made-up data only.
"""

from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.matches import notices
from apps.matches.models import Match, MatchStatus, SubmissionBatch
from apps.matches.tests.conftest import audit_events_at
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    AppSender,
    confirm_report,
    direct_sender,
    four_players,
    hold_notices,
    report,
)
from apps.matches.workflow import (
    dispute_match,
    expire_disputes_and_holds,
    void_match,
    void_submission_batch,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]


class Rollback(Exception):
    pass


@dataclass
class Case:
    players: list[Player]
    app: AppSender
    batch: SubmissionBatch
    reports: list[Match]
    twins: list[Match]
    held: Match

    @property
    def everyone(self) -> Counter[int]:
        return Counter(player.account_id for player in self.players)

    def void_twin(self, index: int = 0) -> None:
        void_match(self.twins[index], actor=self.app.application)


def _case() -> Case:
    players = four_players()
    one = report(players, S1)
    two = report(players, S3, separate_from=[one.public_code or ""])
    app = direct_sender()
    batch = SubmissionBatch.objects.create(submitted_by_application=app.application)
    batched = AppSender(app.application, batch=batch)
    twins = [batched.send(players, S1), batched.send(players, S3)]
    held = app.send(players, S2)
    for reported in (one, two):
        confirm_report(reported, players)
    assert held.is_counted()
    return Case(players, app, batch, [one, two], twins, held)


def _assert_told_once(case: Case) -> None:
    for twin in case.twins:
        assert Match.objects.get(pk=twin.pk).status == MatchStatus.VOIDED
        assert max(hold_notices(twin).values(), default=0) <= 1
    assert not case.held.is_counted()
    for match in (case.held, *case.reports):
        assert hold_notices(match) == case.everyone


def _void_then_fail(case: Case) -> None:
    with transaction.atomic():
        case.void_twin()
        raise Rollback


@pytest.fixture(params=["after_each_match", "after_the_run"])
def run_callbacks(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Capture,
) -> Capture:
    """Run the notice callbacks as each match commits, as one worker does,
    or after the whole run, as a slow one may beside another."""
    if request.param == "after_the_run":
        return django_capture_on_commit_callbacks
    at_once = {**vars(transaction), "on_commit": lambda callback: callback()}

    @contextmanager
    def capture(*, execute: bool) -> Iterator[None]:
        assert execute
        with monkeypatch.context() as patched:
            patched.setattr(notices, "transaction", SimpleNamespace(**at_once))
            yield

    return capture


def test_a_rolled_back_void_tells_nobody(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    case = _case()

    with django_capture_on_commit_callbacks(execute=True), pytest.raises(Rollback):
        _void_then_fail(case)

    assert case.held.is_counted()
    assert not hold_notices(case.held)


def test_a_rolled_back_savepoint_neither_tells_nor_hides_a_hold(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    case = _case()

    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        with pytest.raises(Rollback):
            _void_then_fail(case)
        case.void_twin(1)

    assert hold_notices(case.held) == case.everyone
    assert hold_notices(case.reports[1]) == case.everyone
    assert not hold_notices(case.reports[0])


def test_a_bulk_void_of_two_twins_tells_each_recipient_once(
    moderator: User, run_callbacks: Capture
) -> None:
    case = _case()

    with run_callbacks(execute=True):
        void_submission_batch(case.batch, actor=moderator, reason="Made-up reason.")

    _assert_told_once(case)


def test_one_expiry_run_over_two_twins_tells_each_recipient_once(
    run_callbacks: Capture,
) -> None:
    case = _case()
    with audit_events_at(timezone.now() - timedelta(days=60)):
        for twin in case.twins:
            dispute_match(twin, actor=case.players[2].account)

    with run_callbacks(execute=True):
        assert expire_disputes_and_holds() == 2

    _assert_told_once(case)
