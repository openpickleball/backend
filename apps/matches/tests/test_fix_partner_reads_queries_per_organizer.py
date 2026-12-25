"""A page of partner reads runs a fixed number of queries however many
Organizers its matches belong to (#32 review). The platform IDs were
read with one query per Organizer on the page. Made-up data only.
"""

import secrets
from datetime import timedelta

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.submission_format import (
    MatchSubmissionIn,
    record_submission,
    resolve_submission,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

MATCHES = "/api/v1/partner/matches"


def _granted_event(application: PartnerApplication) -> Event:
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    event: Event = EventFactory.create(organizer=organizer)
    return event


def _submit(application: PartnerApplication, event: Event, number: int) -> None:
    submission = MatchSubmissionIn.model_validate(
        {
            "external_id": f"made-up-{number}",
            "event": event.public_code,
            "played_on": "2026-06-01",
            "format": "singles",
            "team_a": [{"code": PlayerFactory.create().public_code}],
            "team_b": [{"code": PlayerFactory.create().public_code}],
            "games": [{"team_a": 11, "team_b": 7}],
        }
    )
    record_submission(
        submission,
        resolve_submission(submission),
        submitted_by_application=application,
    )


def _queries(application: PartnerApplication) -> int:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=application,
        scope="matches:read",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    with CaptureQueriesContext(connection) as queries:
        response = Client().get(MATCHES, headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200
    return len(queries)


def test_the_list_runs_the_same_queries_for_one_or_three_organizers() -> None:
    one = approved_application()
    _submit(one, _granted_event(one), 1)
    three = approved_application()
    for number in (1, 2, 3):
        _submit(three, _granted_event(three), number)

    assert _queries(three) == _queries(one)
