"""An Organizer's members see its trial in ``list_my_organizers`` (#371).

While an Organizer is in its trial (ADR 0064), each membership shows
``in_trial`` and the trial's progress: confirmed trial matches so far,
the matches required, and the earliest date it can end. Made-up data
only.
"""

from datetime import date, timedelta
from typing import Any

import pytest
from django.test import Client, override_settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat
from apps.matches.services import record_match
from apps.matches.workflow import confirm_match
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ORGANIZERS = "/api/v1/organizer/organizers"


def _member(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


def _list(account: User) -> list[dict[str, Any]]:
    client = Client()
    client.force_login(account)
    response = client.get(ORGANIZERS)
    assert response.status_code == 200
    rows: list[dict[str, Any]] = response.json()
    return rows


@override_settings(ORGANIZER_TRIAL_MATCHES=5, ORGANIZER_TRIAL_DAYS=30)
def test_a_member_sees_the_trial_progress() -> None:
    organizer = verified_organizer(trial=True, evidence_level="strong")
    member = _member(organizer)
    event = EventFactory.create(organizer=organizer)
    players = [PlayerFactory.create() for _ in range(4)]
    match = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=((11, 5), (11, 6)),
        played_on=date(2026, 5, 1),
        submitted_by_user=member,
        event=event,
    ).match
    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)
    [row] = _list(member)
    assert organizer.verified_at is not None
    assert row["in_trial"] is True
    assert row["trial"] == {
        "confirmed_matches": 1,
        "matches_required": 5,
        "earliest_end": (organizer.verified_at + timedelta(days=30)).date().isoformat(),
    }


def test_an_organizer_out_of_its_trial_shows_none() -> None:
    organizer = verified_organizer()
    [row] = _list(_member(organizer))
    assert row["in_trial"] is False
    assert row["trial"] is None


def test_an_unverified_organizer_shows_no_trial() -> None:
    [row] = _list(_member(OrganizerFactory.create()))
    assert row["in_trial"] is False
    assert row["trial"] is None
