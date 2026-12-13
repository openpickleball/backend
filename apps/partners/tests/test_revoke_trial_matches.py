"""Revoking an application queues the void of its trial matches (#559,
ADR 0128): once, on commit, and only when one is waiting. Made-up data
only.
"""

from collections.abc import Callable
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
from django.db import transaction

from apps.matches import tasks
from apps.matches.models import (
    BulkVoidRun,
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
)
from apps.matches.services import record_match
from apps.matches.tests.factories import direct_application
from apps.partners.approval import (
    NotAllowedToReview,
    revoke_application,
    suspend_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import reviewer
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up revocation reason."


@pytest.fixture
def application() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def moderator() -> "_User":
    return reviewer()


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """What the task was queued with."""
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(tasks.run_bulk_void, "delay", lambda *a: calls.append(a))
    return calls


def _trial_match(application: PartnerApplication) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=[PlayerFactory.create()],
        team_b=[PlayerFactory.create()],
        games=((11, 7), (11, 9)),
        played_on=date(2026, 2, 1),
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
    ).match


def test_a_revocation_queues_one_run_on_commit(
    application: PartnerApplication,
    moderator: "_User",
    sent: list[tuple[Any, ...]],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _trial_match(application)

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        revoke_application(application, actor=moderator, reason=REASON)

    run = BulkVoidRun.objects.get()
    assert sent == []
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
    for callback in callbacks:
        callback()
    assert sent == [(run.pk,)]


def test_revoking_again_starts_no_second_run(
    application: PartnerApplication,
    moderator: "_User",
    sent: list[tuple[Any, ...]],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    _trial_match(application)

    with django_capture_on_commit_callbacks(execute=True):
        assert revoke_application(application, actor=moderator, reason=REASON)
        assert not revoke_application(application, actor=moderator, reason=REASON)

    assert BulkVoidRun.objects.count() == len(sent) == 1


def test_a_rolled_back_revocation_leaves_no_run_and_queues_nothing(
    application: PartnerApplication,
    moderator: "_User",
    sent: list[tuple[Any, ...]],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    _trial_match(application)

    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        revoke_application(application, actor=moderator, reason=REASON)
        assert BulkVoidRun.objects.count() == 1
        transaction.set_rollback(True)

    assert not BulkVoidRun.objects.exists()
    assert sent == []
    application = PartnerApplication.objects.get(pk=application.pk)
    assert application.revoked_at is None


def test_a_refused_revocation_starts_no_run(
    application: PartnerApplication, moderator: "_User"
) -> None:
    _trial_match(application)
    PartnerApplication.objects.filter(pk=application.pk).update(user=moderator)

    with pytest.raises(NotAllowedToReview):
        revoke_application(application, actor=moderator, reason=REASON)

    assert not BulkVoidRun.objects.exists()


def test_revoking_a_suspended_application_voids_its_trial_matches(
    application: PartnerApplication,
    moderator: "_User",
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _trial_match(application)
    suspend_application(application, actor=moderator, reason=REASON)

    with django_capture_on_commit_callbacks(execute=True):
        revoke_application(application, actor=moderator, reason=REASON)

    match.refresh_from_db()
    assert match.status == MatchStatus.VOIDED
