"""Writes that race the application's trial and its direct authority (#557,
ADR 0128).

``record_match`` and a moderator's release read the application's trial
and direct authority under its row's ``FOR KEY SHARE`` lock, and the
trial end and the approval service take that row ``FOR UPDATE``. So each
waits for the other (seen in ``pg_stat_activity``) and then sees what it
committed. Runs in real transactions with the Audit Events switched off,
so no audit row is left for the teardown's flush. Made-up data only.
"""

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches import services, workflow
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import BulkReleaseResult, release_application_matches
from apps.partners import trials
from apps.partners.models import PartnerApplication
from apps.partners.trials import end_direct_trials
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import services as rating_services

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (services, workflow, trials, rating_services):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def _waits_on_a_lock(timeout: float = 10.0) -> bool:
    """True once another backend of this database waits on a lock."""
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


def _race(first: Callable[[], object], second: Callable[[], object]) -> bool:
    """Run ``first`` in a transaction held open until ``second`` waits on a
    lock, then commit it. Returns whether ``second`` was seen waiting."""
    started = threading.Event()
    release = threading.Event()
    errors: list[Exception] = []

    def hold() -> None:
        try:
            with transaction.atomic():
                first()
                started.set()
                release.wait(timeout=15)
        except Exception as exc:
            errors.append(exc)
        finally:
            started.set()
            connection.close()

    def run() -> None:
        try:
            second()
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    holder = threading.Thread(target=hold)
    runner = threading.Thread(target=run)
    holder.start()
    started.wait(timeout=10)
    runner.start()
    waited = _waits_on_a_lock()
    release.set()
    holder.join(timeout=30)
    runner.join(timeout=30)
    assert errors == []
    return waited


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


def _change(application: PartnerApplication, **values: Any) -> Callable[[], object]:
    """A change of the row as the approval service makes it: under its
    ``FOR UPDATE`` lock."""

    def change() -> None:
        PartnerApplication.objects.select_for_update().get(pk=application.pk)
        PartnerApplication.objects.filter(pk=application.pk).update(**values)

    return change


def test_a_trial_end_committed_while_record_match_waits_is_seen(
    players: list[Player], settings: Any
) -> None:
    settings.PARTNER_TRIAL_MATCHES = 0
    application = direct_application()
    later = timezone.now() + timedelta(days=31)

    waited = _race(
        lambda: end_direct_trials(now=later), lambda: _record(application, players)
    )

    assert waited
    match = Match.objects.get()
    assert match.status == MatchStatus.CONFIRMED
    assert match.application_trial is False


def test_a_trial_end_waits_for_a_match_being_recorded(
    players: list[Player], settings: Any
) -> None:
    settings.PARTNER_TRIAL_MATCHES = 0
    application = direct_application()
    later = timezone.now() + timedelta(days=31)

    waited = _race(
        lambda: _record(application, players), lambda: end_direct_trials(now=later)
    )

    assert waited
    match = Match.objects.get()
    assert match.status == MatchStatus.PENDING
    assert match.application_trial is True
    application.refresh_from_db()
    assert application.direct_trial_ended_at == later


def test_a_withdrawal_committed_while_the_trial_end_waits_keeps_it_from_ending(
    settings: Any,
) -> None:
    settings.PARTNER_TRIAL_MATCHES = 0
    application = direct_application()
    later = timezone.now() + timedelta(days=31)
    ended: list[int] = []

    waited = _race(
        _change(application, direct_approved_at=None, direct_approved_by=None),
        lambda: ended.append(end_direct_trials(now=later)),
    )

    assert waited
    assert ended == [0]
    application.refresh_from_db()
    assert application.direct_trial_ended_at is None


def test_a_withdrawal_committed_while_a_release_waits_refuses_it(
    players: list[Player],
) -> None:
    application = direct_application()
    match = _record(application, players)
    moderator: User = UserFactory.create(mfa=True)
    # An earlier transactional test's flush can leave no permission rows.
    permission, _created = Permission.objects.get_or_create(
        codename="moderate_match",
        content_type=ContentType.objects.get_for_model(Match),
        defaults={"name": "Can moderate matches"},
    )
    moderator.user_permissions.add(permission)
    results: list[BulkReleaseResult] = []

    waited = _race(
        _change(application, direct_approved_at=None, direct_approved_by=None),
        lambda: results.append(
            release_application_matches(
                application,
                recorded_since=timezone.now().date(),
                actor=moderator,
                reason="Made-up release reason.",
            )
        ),
    )

    assert waited
    assert results == [BulkReleaseResult(released=0, skipped=0, refused=1)]
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
