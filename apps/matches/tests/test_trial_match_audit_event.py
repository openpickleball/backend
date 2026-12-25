"""A trial match gets an Audit Event when it is recorded (#32, owner's
decision on ADR 0085, 2026-12-01). Every path records through
``record_match()``: a member, a Partner Application, and a CSV upload.
A confirmed match keeps its ``match.confirm`` event and gets no trial
event. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import tasks
from apps.matches.models import Match, MatchFormat, ResultsFile
from apps.matches.results_files import process_results_file
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.results_file_builders import row, upload
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

TRIAL_RECORD = "match.trial_record"


@pytest.fixture(autouse=True)
def no_results_file_queue() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


def _member_of(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


def _record(event: Event, **submitter: Any) -> Match:
    players = [PlayerFactory.create() for _ in range(4)]
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        event=event,
        **submitter,
    ).match


def _events(match: Match, action: str = TRIAL_RECORD) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=action,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        )
    )


def test_a_members_trial_match_records_one_event_naming_the_member() -> None:
    organizer = verified_organizer(trial=True)
    member = _member_of(organizer)

    match = _record(EventFactory.create(organizer=organizer), submitted_by_user=member)

    (event,) = _events(match)
    assert event.actor_user_id == member.pk
    assert event.actor_application_id is None
    assert event.target == match
    assert event.before is None
    assert event.after == {"status": "pending", "rule": "trial"}
    assert _events(match, "match.confirm") == []


def test_an_applications_trial_match_names_the_application() -> None:
    organizer = verified_organizer(trial=True)
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )

    match = _record(
        EventFactory.create(organizer=organizer),
        submitted_by_application=application,
    )

    (event,) = _events(match)
    assert event.actor_application_id == application.pk
    assert event.actor_user_id is None
    assert event.after == {"status": "pending", "rule": "trial"}


def test_each_trial_match_of_a_csv_upload_records_its_event() -> None:
    organizer = verified_organizer(trial=True)
    member = _member_of(organizer)
    event = EventFactory.create(organizer=organizer)
    a, b, c, d = (PlayerFactory.create() for _ in range(4))
    results_file: ResultsFile = upload(member, event, [row(a, b, 5), row(c, d, 7)])

    process_results_file(results_file.pk)

    matches = list(Match.objects.filter(event=event))
    assert len(matches) == 2
    for match in matches:
        (recorded,) = _events(match)
        assert recorded.actor_user_id == member.pk


def test_a_match_after_the_trial_records_no_trial_event() -> None:
    organizer = verified_organizer()
    member = _member_of(organizer)

    match = _record(EventFactory.create(organizer=organizer), submitted_by_user=member)

    assert _events(match) == []
    assert len(_events(match, "match.confirm")) == 1
