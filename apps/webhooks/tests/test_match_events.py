"""Match events written by the real match services (#85, ADR 0135).

Each test runs the service that changes the match, never the receiver,
and reads the outbox of the application. Made-up data only.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.db import transaction
from django.test import override_settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.services import record_match
from apps.matches.signals import match_corrected, match_voided
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application, raw_update
from apps.matches.tests.void_dispute_builders import member_of, organizer_void
from apps.matches.workflow import (
    confirm_match,
    correct_voided_match,
    dispute_match,
    dispute_void,
    edit_match,
    expire_disputes_and_holds,
    expire_unconfirmed_matches,
    release_organizer_matches,
    resolve_dispute,
    restore_voided_match,
    void_match,
    void_submission_batch,
    withdraw_dispute,
)
from apps.partners.approval import revoke_application, set_scope_set
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
    reviewer,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.webhooks.models import WebhookEndpoint, WebhookEvent
from apps.webhooks.tests.builders import endpoint_for, link_player

pytestmark = pytest.mark.django_db

EXTERNAL_ID = "made-up-match-1"
REASON = "Made-up reason marker."


@dataclass
class Scene:
    """An application an Organizer granted, its endpoint for every event,
    a member of the Organizer, and four players."""

    event: Event
    member: User
    application: PartnerApplication
    players: list[Player]

    def submit(self, **overrides: Any) -> Match:
        fields: dict[str, Any] = {
            "format": MatchFormat.DOUBLES,
            "team_a": self.players[:2],
            "team_b": self.players[2:],
            "games": WORKFLOW_GAMES,
            "played_on": WORKFLOW_PLAYED_ON,
            "event": self.event,
            "submitted_by_application": self.application,
            "external_id": EXTERNAL_ID,
        }
        fields.update(overrides)
        return record_match(**fields).match

    def correct(self, match: Match, actor: Any, **options: Any) -> Match:
        return edit_match(
            match,
            actor=actor,
            format=MatchFormat.DOUBLES,
            team_a=self.players[:2],
            team_b=self.players[2:],
            games=((11, 2), (11, 3)),
            played_on=WORKFLOW_PLAYED_ON,
            **options,
        )


def _scene(*, trial: bool = False) -> Scene:
    organizer = verified_organizer(trial=trial)
    event = EventFactory.create(organizer=organizer)
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    endpoint_for(application)
    return Scene(
        event=event,
        member=member_of(event),
        application=application,
        players=[PlayerFactory.create() for _ in range(4)],
    )


@pytest.fixture
def scene() -> Scene:
    return _scene()


@pytest.fixture
def trial_scene() -> Scene:
    return _scene(trial=True)


@pytest.fixture
def moderator() -> User:
    account: User = UserFactory.create(mfa=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="matches", codename="moderate_match"
        )
    )
    return account


def _sent(application: PartnerApplication) -> list[tuple[str, dict[str, Any]]]:
    """The application's events so far, as (type, data), and forget them."""
    found = WebhookEvent.objects.filter(endpoint__application=application)
    events = [
        (event.event_type, event.payload["data"]) for event in found.order_by("pk")
    ]
    found.delete()
    return events


def _confirmed(match: Match) -> tuple[str, dict[str, Any]]:
    return (
        "match.confirmed",
        {
            "match": match.public_code,
            "external_id": EXTERNAL_ID,
            "status": "confirmed",
        },
    )


def _deleted(match: Match) -> tuple[str, dict[str, Any]]:
    return (
        "match.deleted",
        {"match": match.public_code, "external_id": EXTERNAL_ID, "status": "voided"},
    )


def _updated(match: Match, correction: Match) -> tuple[str, dict[str, Any]]:
    return (
        "match.updated",
        {
            "match": match.public_code,
            "external_id": EXTERNAL_ID,
            "status": "voided",
            "correction": correction.public_code,
            "correction_status": correction.status,
        },
    )


# match.confirmed


def test_a_confirmed_submission_is_one_event(scene: Scene) -> None:
    match = scene.submit()

    event = WebhookEvent.objects.get()
    assert (event.match, event.player) == (match, None)
    assert event.payload["id"] == str(event.event_id)
    assert event.payload["type"] == event.event_type
    assert event.payload["version"] == 2
    assert _sent(scene.application) == [_confirmed(match)]


def test_after_narrowing_to_results_only_a_new_match_is_no_event(scene: Scene) -> None:
    """Results only (#678) may submit and read the match, but holds no
    ``webhooks:manage``. The endpoint stays, for a later widening."""
    PartnerApplication.objects.filter(pk=scene.application.pk).update(
        requested_scope_set=ScopeSet.SUBMITTER
    )
    assert set_scope_set(
        scene.application,
        actor=reviewer(),
        scope_set=ScopeSet.RESULTS_ONLY,
        reason=REASON,
    )

    match = scene.submit()

    assert match.status == MatchStatus.CONFIRMED
    assert _sent(scene.application) == []
    endpoint = WebhookEndpoint.objects.get(application=scene.application)
    assert endpoint.disabled_at is None


def test_a_direct_match_is_one_event() -> None:
    scene = _scene()
    application = direct_application(trial=False)
    scene.application = application
    endpoint_for(application)

    match = scene.submit(event=None, match_type="tournament")

    assert _sent(application) == [_confirmed(match)]


def test_the_players_confirm_a_trial_match(trial_scene: Scene) -> None:
    scene = trial_scene
    match = scene.submit()
    confirm_match(match, actor=scene.players[0].account)
    assert _sent(scene.application) == []

    confirm_match(match, actor=scene.players[2].account)

    assert _sent(scene.application) == [_confirmed(match)]


def test_a_moderator_releases_a_trial_match(
    trial_scene: Scene, moderator: User
) -> None:
    scene = trial_scene
    match = scene.submit()

    release_organizer_matches(
        scene.event.organizer,
        recorded_since=date(2020, 1, 1),
        actor=moderator,
        reason=REASON,
    )

    assert _sent(scene.application) == [_confirmed(match)]


def test_a_withdrawn_dispute_confirms_the_match_again(scene: Scene) -> None:
    match = scene.submit()
    _sent(scene.application)
    dispute_match(match, actor=scene.players[0].account)
    assert _sent(scene.application) == []

    withdraw_dispute(match, actor=scene.players[0].account)

    assert _sent(scene.application) == [_confirmed(match)]


def test_a_dispute_settled_as_confirmed_confirms_the_match_again(
    scene: Scene,
) -> None:
    match = scene.submit()
    dispute_match(match, actor=scene.players[0].account)
    _sent(scene.application)

    resolve_dispute(
        match, actor=scene.member, outcome=MatchStatus.CONFIRMED, reason=REASON
    )

    assert _sent(scene.application) == [_confirmed(match)]


# match.updated


def test_the_applications_own_correction_is_one_event(scene: Scene) -> None:
    match = scene.submit()
    _sent(scene.application)

    correction = scene.correct(match, scene.application)

    assert correction.status == MatchStatus.CONFIRMED
    assert _sent(scene.application) == [_updated(match, correction)]


def test_an_organizers_correction_is_one_event(scene: Scene) -> None:
    match = scene.submit()
    _sent(scene.application)

    correction = scene.correct(match, scene.member, as_organizer=True, reason=REASON)

    assert _sent(scene.application) == [_updated(match, correction)]


def test_the_correction_of_a_disputed_match_is_one_event(scene: Scene) -> None:
    match = scene.submit()
    dispute_match(match, actor=scene.players[0].account)
    _sent(scene.application)

    correction = scene.correct(match, scene.member, reason=REASON)

    assert correction.status == MatchStatus.CONFIRMED
    assert _sent(scene.application) == [_updated(match, correction)]


def test_a_pending_correction_is_confirmed_later(trial_scene: Scene) -> None:
    scene = trial_scene
    match = scene.submit()

    correction = scene.correct(match, scene.application)

    assert correction.status == MatchStatus.PENDING
    assert _sent(scene.application) == [_updated(match, correction)]
    confirm_match(correction, actor=scene.players[0].account)
    confirmed = confirm_match(correction, actor=scene.players[2].account)
    assert _sent(scene.application) == [_confirmed(confirmed)]


# match.deleted


def test_the_applications_own_void_is_one_event(scene: Scene) -> None:
    match = scene.submit()
    _sent(scene.application)

    void_match(match, actor=scene.application)

    assert _sent(scene.application) == [_deleted(match)]


def test_the_void_of_a_pending_match_is_one_event(trial_scene: Scene) -> None:
    scene = trial_scene
    match = scene.submit()

    void_match(match, actor=scene.application)

    assert _sent(scene.application) == [_deleted(match)]


def test_an_organizers_void_is_one_event(scene: Scene) -> None:
    match = scene.submit()
    _sent(scene.application)

    organizer_void(match, scene.member)

    assert _sent(scene.application) == [_deleted(match)]


def test_a_dispute_settled_as_voided_is_one_event(scene: Scene) -> None:
    match = scene.submit()
    dispute_match(match, actor=scene.players[0].account)
    _sent(scene.application)

    resolve_dispute(
        match, actor=scene.member, outcome=MatchStatus.VOIDED, reason=REASON
    )

    assert _sent(scene.application) == [_deleted(match)]


def test_a_moderators_bulk_void_is_one_event_per_match(
    scene: Scene, moderator: User
) -> None:
    batch = SubmissionBatch.objects.create(
        submitted_by_application=scene.application, event=scene.event
    )
    match = scene.submit(submission_batch=batch)
    _sent(scene.application)

    void_submission_batch(batch, actor=moderator, reason=REASON)

    assert _sent(scene.application) == [_deleted(match)]


@override_settings(MATCH_CONFIRMATION_EXPIRY_DAYS=30)
def test_an_expired_pending_match_is_one_event(trial_scene: Scene) -> None:
    scene = trial_scene
    match = scene.submit()
    raw_update(match, created_at=datetime(2026, 1, 1, tzinfo=UTC))

    assert expire_unconfirmed_matches() == 1

    assert _sent(scene.application) == [_deleted(match)]


@override_settings(MATCH_DISPUTE_EXPIRY_DAYS=30)
def test_an_expired_dispute_is_one_event(scene: Scene) -> None:
    match = scene.submit()
    dispute_match(match, actor=scene.players[0].account)
    _sent(scene.application)

    later = datetime.now(UTC) + timedelta(days=31)
    assert expire_disputes_and_holds(now=later) == 1

    assert _sent(scene.application) == [_deleted(match)]


# Who gets nothing


def test_an_application_linked_to_the_players_gets_no_match_event(
    scene: Scene,
) -> None:
    other = approved_application()
    endpoint_for(other)
    for player in scene.players:
        link_player(other, player)

    void_match(scene.submit(), actor=scene.application)

    assert _sent(other) == []


def test_an_application_whose_grant_was_removed_gets_nothing(scene: Scene) -> None:
    match = scene.submit()
    _sent(scene.application)
    OrganizerApplicationGrant.objects.all().delete()

    organizer_void(match, scene.member)

    assert _sent(scene.application) == []


def test_a_revoked_application_gets_nothing(
    trial_scene: Scene, django_capture_on_commit_callbacks: Any
) -> None:
    scene = trial_scene
    application = direct_application()
    endpoint_for(application)
    scene.application = application
    match = scene.submit(event=None, match_type="tournament")

    with django_capture_on_commit_callbacks(execute=True):
        revoke_application(application, actor=reviewer(), reason=REASON)

    match.refresh_from_db()
    assert match.status == MatchStatus.VOIDED
    assert _sent(application) == []


def test_a_self_report_the_application_confirmed_is_not_its_match(
    scene: Scene,
) -> None:
    own = scene.submit(
        event=None,
        submitted_by_application=None,
        external_id="",
        submitted_by_user=scene.players[0].account,
    )

    # Only a match with no external ID confirms a report (#712).
    confirmed = scene.submit(external_id="")

    assert confirmed == own
    assert confirmed.status == MatchStatus.CONFIRMED
    assert _sent(scene.application) == []


@pytest.mark.parametrize("settle", ["restore", "correct"])
def test_a_match_made_after_a_void_dispute_is_not_the_applications(
    scene: Scene, settle: str
) -> None:
    match = scene.submit()
    organizer_void(match, scene.member)
    _sent(scene.application)
    dispute_void(match, actor=scene.players[0].account)

    if settle == "restore":
        made = restore_voided_match(match, actor=scene.member, reason=REASON)
    else:
        made = correct_voided_match(
            match,
            actor=scene.member,
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=scene.players[:2],
            team_b=scene.players[2:],
            games=((11, 2), (11, 3)),
            played_on=WORKFLOW_PLAYED_ON,
        )

    assert made.status == MatchStatus.CONFIRMED
    assert _sent(scene.application) == []


# One transaction, one event ID


def test_a_rolled_back_change_leaves_no_event(scene: Scene) -> None:
    with transaction.atomic():
        scene.submit()
        assert WebhookEvent.objects.count() == 1
        transaction.set_rollback(True)

    assert WebhookEvent.objects.count() == 0


def test_two_endpoints_of_one_application_share_the_event_id(scene: Scene) -> None:
    endpoint_for(scene.application)

    scene.submit()

    first, second = WebhookEvent.objects.order_by("pk")
    assert first.endpoint != second.endpoint
    assert first.event_id == second.event_id
    assert first.payload == second.payload


def test_no_event_holds_a_name_a_score_or_a_reason(scene: Scene) -> None:
    match = scene.submit()
    scene.correct(match, scene.member, as_organizer=True, reason=REASON)

    stored = "".join(str(event.payload) for event in WebhookEvent.objects.all())

    for player in scene.players:
        assert player.public_code not in stored
        assert player.display_name not in stored
    assert REASON not in stored
    assert "games" not in stored


# The signals


@pytest.fixture
def heard() -> Iterator[list[tuple[str, int, int | None]]]:
    log: list[tuple[str, int, int | None]] = []

    def on_voided(match: Match, **kwargs: Any) -> None:
        log.append(("voided", match.pk, None))

    def on_corrected(match: Match, correction: Match, **kwargs: Any) -> None:
        log.append(("corrected", match.pk, correction.pk))

    match_voided.connect(on_voided, weak=False)
    match_corrected.connect(on_corrected, weak=False)
    yield log
    match_voided.disconnect(on_voided)
    match_corrected.disconnect(on_corrected)


def test_a_correction_is_not_also_a_void(
    scene: Scene, heard: list[tuple[str, int, int | None]]
) -> None:
    match = scene.submit()

    correction = scene.correct(match, scene.application)
    void_match(correction, actor=scene.application)

    assert heard == [
        ("corrected", match.pk, correction.pk),
        ("voided", correction.pk, None),
    ]
