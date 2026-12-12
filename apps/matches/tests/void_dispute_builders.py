"""Builders for the void dispute tests (#586, ADR 0131). Made-up data only."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches.models import Match, MatchFormat, VoidDispute
from apps.matches.services import record_match
from apps.matches.tests.conftest import (
    WORKFLOW_GAMES,
    WORKFLOW_PLAYED_ON,
    audit_events_at,
)
from apps.matches.workflow import void_match
from apps.players.models import Player

REASON = "Made-up reason for a test."


def member_of(event: Event, account: User | None = None, **kwargs: Any) -> User:
    """A member of the Event's Organizer, ``account`` or a new Account."""
    member: User = account or UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member, **kwargs)
    return member


def event_match(
    event: Event, players: Sequence[Player], member: User, **overrides: Any
) -> Match:
    """A confirmed doubles match of ``event`` that ``member`` recorded."""
    fields: dict[str, Any] = {
        "format": MatchFormat.DOUBLES,
        "team_a": list(players[:2]),
        "team_b": list(players[2:]),
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
        "submitted_by_user": member,
        "event": event,
    }
    fields.update(overrides)
    return record_match(**fields).match


def organizer_void(match: Match, member: User, *, days_ago: int = 0) -> Match:
    """Void ``match`` through the Organizer's operation, ``days_ago`` days
    before now by the void's Audit Event."""
    with audit_events_at(timezone.now() - timedelta(days=days_ago)):
        return void_match(match, actor=member, reason=REASON, as_organizer=True)


def events_of(match: Match, action: str | None = None) -> list[AuditEvent]:
    """The match's Audit Events in order, all or of one action."""
    events = AuditEvent.objects.filter(
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id=str(match.pk),
    ).order_by("pk")
    return list(events if action is None else events.filter(action=action))


def age_disputes(match: Match, created_at: datetime) -> None:
    """Give every void dispute of ``match`` ``created_at`` as its time."""
    VoidDispute.objects.filter(match=match).update(created_at=created_at)


def unverify(organizer: Organizer) -> None:
    verifier = organizer.verified_by
    assert verifier is not None
    unverify_organizer(organizer, actor=verifier)


def back_to_trial(organizer: Organizer) -> None:
    """Put a verified Organizer in its trial again, as a raw write."""
    Organizer.objects.filter(pk=organizer.pk).update(trial_ended_at=None)
