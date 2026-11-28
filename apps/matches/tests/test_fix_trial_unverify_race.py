"""An unverify that commits mid-submission refuses it (#371).

The trial is read under the Organizer's share lock. An Organizer found
unverified there never makes the match trusted: ``record_match`` refuses
it with ``MatchPermissionDenied`` and ``edit_match`` with
``MatchActionDenied``. Made-up data only.
"""

from typing import Any
from unittest import mock

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import services, workflow
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.permissions import MatchActionDenied, MatchPermissionDenied
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _unverify_after(module: Any, organizer: Organizer) -> Any:
    real = module.hold_event

    def hold_then_unverify(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        # Stands in for an unverify that commits while this call waits on
        # the Organizer's lock.
        Organizer.objects.filter(pk=organizer.pk).update(
            verified_at=None, verified_by=None
        )
        return result

    return mock.patch.object(module, "hold_event", hold_then_unverify)


def _setup(*, trial: bool) -> tuple[Any, Any, Any, list[Any]]:
    organizer = verified_organizer(trial=trial)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    return organizer, event, member, [PlayerFactory.create() for _ in range(4)]


def _record(event: Any, member: Any, players: list[Any], **kwargs: Any) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
        **kwargs,
    ).match


@pytest.mark.parametrize("trial", [False, True])
def test_record_match_refuses_an_organizer_unverified_under_the_lock(
    trial: bool,
) -> None:
    organizer, event, member, players = _setup(trial=trial)
    with (
        _unverify_after(services, organizer),
        pytest.raises(MatchPermissionDenied),
    ):
        _record(event, member, players)
    assert not Match.objects.exists()


@pytest.mark.parametrize("trial", [False, True])
def test_edit_match_refuses_an_organizer_unverified_under_the_lock(
    trial: bool,
) -> None:
    organizer, event, member, players = _setup(trial=trial)
    match = _record(event, member, players)
    with _unverify_after(workflow, organizer), pytest.raises(MatchActionDenied):
        workflow.edit_match(
            match,
            actor=member,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 1), (11, 2)),
            played_on=WORKFLOW_PLAYED_ON,
        )
    match.refresh_from_db()
    assert match.status != MatchStatus.VOIDED
    assert Match.objects.count() == 1
