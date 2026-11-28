"""A release never confirms a match of an unverified Organizer (#371).

After a moderator unverifies a trial Organizer, its pending trial
matches must not count through a bulk release. Each release refuses a
match whose Organizer is not verified. Made-up data only.
"""

from datetime import date, timedelta

import pytest
from django.contrib.auth.models import Permission
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES
from apps.matches.workflow import (
    BulkReleaseResult,
    release_organizer_matches,
    release_submission_batch,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

REASON = "Made-up release reason."


def _unverified_trial_matches() -> tuple[object, SubmissionBatch, list[Match]]:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    players = [PlayerFactory.create() for _ in range(4)]
    matches = [
        record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=WORKFLOW_GAMES,
            played_on=date(2026, 3, 1) + timedelta(days=day),
            submitted_by_user=member,
            event=event,
            submission_batch=batch,
            sequence=day,
        ).match
        for day in range(2)
    ]
    verifier = UserFactory.create()
    verifier.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    unverify_organizer(organizer, actor=verifier)
    return organizer, batch, matches


def _statuses(matches: list[Match]) -> set[str]:
    return set(
        Match.objects.filter(pk__in=[m.pk for m in matches]).values_list(
            "status", flat=True
        )
    )


def test_a_batch_release_refuses_an_unverified_organizers_matches(
    moderator: User,
) -> None:
    _organizer, batch, matches = _unverified_trial_matches()
    result = release_submission_batch(batch, actor=moderator, reason=REASON)
    assert result == BulkReleaseResult(released=0, skipped=0, refused=2)
    assert _statuses(matches) == {MatchStatus.PENDING}


def test_an_organizer_release_refuses_an_unverified_organizers_matches(
    moderator: User,
) -> None:
    organizer, _batch, matches = _unverified_trial_matches()
    result = release_organizer_matches(
        organizer,  # type: ignore[arg-type]
        recorded_since=timezone.now().date(),
        actor=moderator,
        reason=REASON,
    )
    assert result == BulkReleaseResult(released=0, skipped=0, refused=2)
    assert _statuses(matches) == {MatchStatus.PENDING}
