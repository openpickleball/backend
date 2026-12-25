"""Revoking an application voids its trial matches still waiting for
confirmation (#559, ADR 0128, ADR 0125).

The revocation stores a ``BulkVoidRun`` with the ``revocation`` scope and
the background task voids each pending trial match, and each disputed one
that was pending when its dispute began. Until it has, no player can
confirm one. A match confirmed before the revocation is left alone, held
or not.
Made-up data only.
"""

from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import tasks, workflow
from apps.matches.models import (
    BulkVoidRun,
    BulkVoidScope,
    Match,
    MatchConfirmation,
    MatchFormat,
    MatchStatus,
    MatchType,
    NoticeDigestEntry,
)
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import WORKFLOW_GAMES, SignalLog
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import (
    direct_application,
    mark_confirmed,
    raw_update,
    void_for_test,
)
from apps.matches.tests.test_bulk_void_task import _clock_after
from apps.matches.workflow import (
    BulkReleaseResult,
    BulkVoidResult,
    MatchStateError,
    confirm_match,
    dispute_match,
    release_application_matches,
    withdraw_dispute,
)
from apps.partners.approval import revoke_application, suspend_application
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory, reviewer
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up revocation reason."
FIRST_DAY = date(2026, 2, 1)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def application() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def revoker() -> User:
    """Reviews applications, but is no match moderator."""
    account: User = reviewer()
    return account


def _record(
    application: PartnerApplication, players: list[Player], day: int = 0, **kwargs: Any
) -> Match:
    return record_match(
        **{
            "format": MatchFormat.DOUBLES,
            "team_a": players[:2],
            "team_b": players[2:],
            "games": WORKFLOW_GAMES,
            "played_on": FIRST_DAY + timedelta(days=day),
            "submitted_by_application": application,
            "match_type": MatchType.LEAGUE,
            **kwargs,
        }
    ).match


def _confirm(match: Match, players: list[Player]) -> None:
    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _revoke(application: PartnerApplication, actor: User) -> BulkVoidRun | None:
    """Revoke without running the task (its callback never fires here)."""
    assert revoke_application(application, actor=actor, reason=REASON)
    return BulkVoidRun.objects.filter(scope="revocation").first()


def _void_events(match: Match) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.MATCH_VOID,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        )
    )


def _bulk_events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_VOID))


# The stored run


def test_a_revocation_run_names_its_application_and_nothing_else(
    application: PartnerApplication, revoker: User
) -> None:
    values: dict[str, Any] = {
        "scope": BulkVoidScope.REVOCATION,
        "requested_by": revoker,
        "reason": REASON,
    }
    BulkVoidRun.objects.create(submitted_by_application=application, **values)

    for wrong in (
        {},
        {"submitted_by_user": revoker},
        {"submitted_by_application": application, "submitted_by_user": revoker},
        {"submitted_by_application": application, "recorded_since": FIRST_DAY},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            BulkVoidRun.objects.create(**values, **wrong)


def test_a_revocation_stores_one_run_for_its_trial_matches(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    _record(application, players)
    last = _record(application, players, 1)
    _confirm(_record(application, players, 2), players)

    run = _revoke(application, revoker)

    assert run is not None
    assert run.submitted_by_application_id == application.pk
    assert run.requested_by_id == revoker.pk
    assert run.reason == REASON
    assert run.recorded_since is None
    # The confirmed match after it needs no look.
    assert run.last_match_id == last.pk
    assert run.finished_at is None


def test_a_revocation_with_no_match_waiting_stores_no_run(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    _confirm(_record(application, players), players)
    void_for_test(_record(application, players, 1))
    _record(direct_application(), players, 2)

    assert _revoke(application, revoker) is None


# What the run voids


def test_a_revocation_voids_the_matches_still_waiting(
    application: PartnerApplication,
    players: list[Player],
    revoker: User,
    signals: SignalLog,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    waiting = _record(application, players)
    disputed = _record(application, players, 1)
    dispute_match(disputed, actor=players[2].account)

    with django_capture_on_commit_callbacks(execute=True):
        revoke_application(application, actor=revoker, reason=REASON)

    for match, before in ((waiting, "pending"), (disputed, "disputed")):
        assert _status(match) == MatchStatus.VOIDED
        [event] = _void_events(match)
        assert event.actor_user_id == revoker.pk
        assert event.reason == REASON
        assert event.before == {"status": before}
        assert event.after == {"status": "voided", "rule": "application_revoked"}
    # Neither was counting, so no rating changes.
    assert signals.changed == []
    [bulk] = _bulk_events()
    assert bulk.actor_user_id == revoker.pk
    assert bulk.target_object_id == str(application.pk)
    assert bulk.reason == REASON
    assert bulk.after == {
        "scope": "revocation",
        "recorded_since": None,
        "voided": 2,
        "skipped": 0,
        "refused": 0,
    }


def test_a_revocation_keeps_every_confirmed_match(
    application: PartnerApplication,
    players: list[Player],
    revoker: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    confirmed = _record(application, players)
    disputed = _record(application, players, 1)
    _confirm(confirmed, players)
    _confirm(disputed, players)
    dispute_match(disputed, actor=players[1].account)
    voided = _record(application, players, 2)
    _record(application, players, 3)
    with django_capture_on_commit_callbacks(execute=False):
        run = _revoke(application, revoker)
    assert run is not None
    void_for_test(voided)

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 3, 0)

    assert _status(confirmed) == MatchStatus.CONFIRMED
    assert _status(disputed) == MatchStatus.DISPUTED
    assert _void_events(confirmed) == _void_events(disputed) == []
    assert len(_void_events(voided)) == 1
    withdraw_dispute(disputed, actor=players[1].account)
    assert Match.objects.counted().filter(pk=disputed.pk).exists()


def test_only_the_latest_dispute_decides(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    """Disputed while pending, withdrawn, confirmed, then disputed again:
    it was confirmed, so it stays."""
    match = _record(application, players)
    dispute_match(match, actor=players[1].account)
    withdraw_dispute(match, actor=players[1].account)
    _confirm(match, players)
    dispute_match(match, actor=players[3].account)
    run = _revoke(application, revoker)
    assert run is not None

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(0, 1, 0)

    assert _status(match) == MatchStatus.DISPUTED


def test_a_disputed_match_with_no_known_dispute_is_left_alone(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    match = _record(application, players)
    raw_update(match, status=MatchStatus.DISPUTED)
    run = _revoke(application, revoker)
    assert run is not None

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(0, 1, 0)

    assert _status(match) == MatchStatus.DISPUTED
    with pytest.raises(MatchStateError):
        withdraw_dispute(match, actor=players[0].account)


def test_a_confirmed_match_on_hold_is_left_alone(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    held = _record(application, players)
    _confirm(held, players)
    # A player's own near duplicate, confirmed, holds it.
    other = _record(
        application,
        players,
        games=((11, 2), (11, 3)),
        submitted_by_application=None,
        submitted_by_user=players[0].account,
        match_type=None,
    )
    mark_confirmed(other)
    assert not held.is_counted()
    _record(application, players, 4)
    run = _revoke(application, revoker)
    assert run is not None

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 1, 0)

    assert _status(held) == MatchStatus.CONFIRMED
    assert _status(other) == MatchStatus.CONFIRMED


def test_voiding_a_trial_match_ends_its_hold_on_another_match(
    application: PartnerApplication,
    players: list[Player],
    revoker: User,
    signals: SignalLog,
) -> None:
    counted = _record(direct_application(trial=False), players)
    assert counted.is_counted()
    _record(application, players, games=((11, 2), (11, 3)))
    assert not counted.is_counted()
    run = _revoke(application, revoker)
    assert run is not None

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 0, 0)

    assert counted.is_counted()
    assert signals.changes(counted) == [MatchChange.HOLD, MatchChange.RELEASE]


def test_a_confirmed_match_the_run_frees_from_its_hold_counts(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    """Players on both teams confirmed it while it was held, so it does not
    rest on the application's word."""
    wrong = _record(application, players, games=((11, 2), (11, 3)))
    right = _record(application, players)
    _confirm(right, players)
    assert _status(right) == MatchStatus.CONFIRMED
    assert not right.is_counted()
    run = _revoke(application, revoker)
    assert run is not None
    assert not right.is_counted()

    # ``right`` is after the last waiting match, so the run never reads it.
    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 0, 0)

    assert _status(wrong) == MatchStatus.VOIDED
    assert _status(right) == MatchStatus.CONFIRMED
    assert Match.objects.counted().filter(pk=right.pk).exists()


def test_a_void_ends_a_hold_on_a_match_the_revoker_plays_in(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    """The bulk void refuses this (#326). A revocation does not: the other
    match was confirmed on its own (ADR 0128)."""
    Player.objects.filter(pk=players[0].pk).update(account=revoker)
    players = [Player.objects.get(pk=player.pk) for player in players]
    own = _record(direct_application(trial=False), players)
    waiting = _record(application, players, games=((11, 2), (11, 3)))
    assert _status(own) == MatchStatus.CONFIRMED
    assert not own.is_counted()
    run = _revoke(application, revoker)
    assert run is not None

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 0, 0)

    assert _status(waiting) == MatchStatus.VOIDED
    assert Match.objects.counted().filter(pk=own.pk).exists()


def test_a_revocation_never_touches_an_event_match_or_another_applications(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    event = EventFactory.create(
        organizer=verified_organizer(trial=True),
        start_date=FIRST_DAY,
        end_date=FIRST_DAY + timedelta(days=9),
    )
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    at_event = _record(application, players, 1, event=event, match_type=None)
    other = _record(direct_application(), players, 2)
    _record(application, players, 3)
    assert _status(at_event) == _status(other) == MatchStatus.PENDING
    run = _revoke(application, revoker)
    assert run is not None

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 0, 0)

    assert _status(at_event) == _status(other) == MatchStatus.PENDING


def test_the_revoker_playing_in_a_match_does_not_keep_it(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    """The void follows from the revocation, not from a judgement of the
    match, and the match was never confirmed."""
    Player.objects.filter(pk=players[0].pk).update(account=revoker)
    match = _record(application, [Player.objects.get(pk=p.pk) for p in players])
    run = _revoke(application, revoker)
    assert run is not None

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 0, 0)

    assert _status(match) == MatchStatus.VOIDED


# The background run


def test_the_run_goes_on_when_the_revoker_loses_every_role(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    match = _record(application, players)
    run = _revoke(application, revoker)
    assert run is not None
    revoker.user_permissions.clear()
    User.objects.filter(pk=revoker.pk).update(is_active=False)

    tasks.run_bulk_void.delay(run.pk)

    assert _status(match) == MatchStatus.VOIDED
    [bulk] = _bulk_events()
    assert isinstance(bulk.after, dict)
    assert bulk.after["refused"] == 0


def test_a_stopped_run_resumes_with_exact_counts(
    application: PartnerApplication,
    players: list[Player],
    revoker: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    matches = [_record(application, players, day) for day in range(4)]
    run = _revoke(application, revoker)
    assert run is not None
    with monkeypatch.context() as patch:
        patch.setattr(workflow, "monotonic", _clock_after(2))
        assert workflow.run_bulk_void(run.pk, deadline=1.0) is None

    run.refresh_from_db()
    assert (run.voided, run.done_through_match_id) == (2, matches[1].pk)
    assert _bulk_events() == []
    BulkVoidRun.objects.filter(pk=run.pk).update(
        progressed_at=timezone.now() - workflow.BULK_VOID_STALLED_AFTER
    )
    assert tasks.sweep_bulk_void_runs() == 1
    tasks.run_bulk_void.delay(run.pk)

    run.refresh_from_db()
    assert run.finished_at is not None
    assert (run.voided, run.skipped, run.refused) == (4, 0, 0)
    assert len(_bulk_events()) == 1
    assert [len(_void_events(match)) for match in matches] == [1, 1, 1, 1]


# Before the run has voided them


def test_no_player_confirms_a_trial_match_of_a_revoked_application(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    match = _record(application, players)
    confirm_match(match, actor=players[0].account)
    _revoke(application, revoker)

    for player in (players[0], players[2]):
        with pytest.raises(MatchStateError):
            confirm_match(match, actor=player.account)

    assert _status(match) == MatchStatus.PENDING
    assert MatchConfirmation.objects.filter(match=match).count() == 1


def test_a_withdrawn_dispute_does_not_let_players_confirm_it(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    match = _record(application, players)
    dispute_match(match, actor=players[1].account)
    run = _revoke(application, revoker)
    assert run is not None

    withdraw_dispute(match, actor=players[1].account)

    assert _status(match) == MatchStatus.PENDING
    with pytest.raises(MatchStateError):
        confirm_match(match, actor=players[0].account)
    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(1, 0, 0)


def test_no_release_or_resend_confirms_it(
    application: PartnerApplication,
    players: list[Player],
    revoker: User,
    moderator: User,
) -> None:
    match = _record(application, players)
    _revoke(application, revoker)

    assert release_application_matches(
        application,
        recorded_since=timezone.now().date(),
        actor=moderator,
        reason=REASON,
    ) == BulkReleaseResult(released=0, skipped=0, refused=1)
    with pytest.raises(DuplicateMatchError):
        _record(direct_application(trial=False), players)

    assert _status(match) == MatchStatus.PENDING


def test_a_player_still_confirms_a_match_that_counts(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    match = _record(application, players)
    _confirm(match, players)
    _revoke(application, revoker)

    assert confirm_match(match, actor=players[1].account).status == (
        MatchStatus.CONFIRMED
    )
    assert MatchConfirmation.objects.filter(match=match).count() == 3


def test_players_confirm_a_trial_match_while_the_application_is_suspended(
    application: PartnerApplication, players: list[Player], revoker: User
) -> None:
    match = _record(application, players)

    suspend_application(application, actor=revoker, reason=REASON)

    assert _status(match) == MatchStatus.PENDING
    assert not BulkVoidRun.objects.exists()
    _confirm(match, players)
    assert Match.objects.counted().filter(pk=match.pk).exists()


# What players and moderators see


@pytest.mark.digest_waits
def test_a_revocation_void_tells_no_player_and_drops_the_waiting_request(
    application: PartnerApplication,
    players: list[Player],
    revoker: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _record(application, players)
    assert NoticeDigestEntry.objects.count() == 4

    with django_capture_on_commit_callbacks(execute=True):
        revoke_application(application, actor=revoker, reason=REASON)
    assert NoticeDigestEntry.objects.count() == 4
    mail.outbox.clear()
    run_digests()

    assert NoticeDigestEntry.objects.count() == 0
    assert mail.outbox == []


def test_the_match_page_says_the_application_was_revoked(
    client: Client,
    application: PartnerApplication,
    players: list[Player],
    revoker: User,
) -> None:
    kept = _record(application, players)
    _confirm(kept, players)
    _record(application, players, 1)
    run = _revoke(application, revoker)
    assert run is not None
    staff: User = UserFactory.create(is_staff=True)
    staff.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client.force_login(staff)
    url = reverse("admin:matches_match_change", args=[kept.pk])

    queued = client.get(url).content.decode()
    tasks.run_bulk_void.delay(run.pk)
    finished = client.get(url).content.decode()

    assert f"Bulk void run {run.pk}, application revoked, queued or running" in queued
    assert f"Bulk void run {run.pk}, application revoked, finished" in finished
    # A match left alone here was not voided already.
    assert "1 voided, 1 left alone, 0 refused" in finished
