"""The trial's Organizer lock comes after the Players' locks (#371).

Account deletion locks the Player ``FOR UPDATE`` and then each Organizer
of the Account's memberships and reports ``FOR UPDATE``. So
``record_match`` and ``edit_match`` must take the Organizer share lock
after the Players' share locks, or the two can deadlock. Made-up data
only.
"""

from typing import Any
from unittest import mock

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import services, workflow
from apps.matches.models import MatchFormat
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _recorder(module: Any, calls: list[str]) -> list[Any]:
    real_hold = module.hold_organizer_trial
    real_refuse = module.refuse_inactive_players

    def hold(*args: Any, **kwargs: Any) -> Any:
        calls.append("organizer")
        return real_hold(*args, **kwargs)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("lock"):
            calls.append("players")
        return real_refuse(*args, **kwargs)

    return [
        mock.patch.object(module, "hold_organizer_trial", hold),
        mock.patch.object(module, "refuse_inactive_players", refuse),
    ]


def _setup() -> tuple[Any, Any, list[Any]]:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    return event, member, [PlayerFactory.create() for _ in range(4)]


def test_record_match_locks_the_players_before_the_organizer() -> None:
    event, member, players = _setup()
    calls: list[str] = []
    first, second = _recorder(services, calls)
    with first, second:
        record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=WORKFLOW_GAMES,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=member,
            event=event,
        )
    assert calls == ["players", "organizer"]


def test_edit_match_locks_the_players_before_the_organizer() -> None:
    event, member, players = _setup()
    match = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    ).match
    calls: list[str] = []
    first, second = _recorder(workflow, calls)
    with first, second:
        workflow.edit_match(
            match,
            actor=member,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 1), (11, 2)),
            played_on=WORKFLOW_PLAYED_ON,
        )
    assert calls == ["players", "organizer"]
