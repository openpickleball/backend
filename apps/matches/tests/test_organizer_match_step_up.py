"""The Organizer's match changes need a recent two-factor step (#566).

``create_event_match``, ``correct_event_match``, and ``void_event_match``
call ``config.auth.require_step_up`` before any lookup, as
``create_results_file`` does. A session whose latest step is older than
``ORGANIZER_STEP_UP_SECONDS`` gets 403 ``reauthentication_required`` and
nothing is written, for a known code and an unknown one alike. A recent
step succeeds. ``list_event_matches`` does not need one. Made-up data
only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.conf import settings
from django.core import mail
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.admin import age_mfa_steps
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.emails.models import QueuedEmail
from apps.events.models import Event
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.notifications.models import Notification
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from config.auth import STEP_UP_MESSAGE

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up reason for a test."
STEP_UP = {
    "code": "reauthentication_required",
    "message": STEP_UP_MESSAGE,
    "errors": [],
}


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


@pytest.fixture
def match(players: list[Player], event: Event, member: User) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    ).match


def _client(account: User, *, stale: bool) -> Client:
    client = Client()
    client.force_login(account)
    if stale:
        age_mfa_steps(client.session, settings.ORGANIZER_STEP_UP_SECONDS + 1)
    return client


def _new_players() -> list[str]:
    return [PlayerFactory.create().public_code for _ in range(4)]


def _body(codes: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "format": "doubles",
        "team_a": codes[:2],
        "team_b": codes[2:],
        "games": [{"team_a": 11, "team_b": 3}, {"team_a": 11, "team_b": 5}],
        "played_on": WORKFLOW_PLAYED_ON.isoformat(),
        **extra,
    }


def _post(client: Client, path: str, body: dict[str, Any]) -> Any:
    return client.post(
        f"/api/v1/organizer{path}", body, content_type="application/json"
    )


def _requests(event: Event, match: Match, players: list[Player]) -> list[Any]:
    """(path, body) for each operation, on known and unknown codes."""
    same = [p.public_code for p in players]
    # Well-formed codes no record has.
    unknown_event = generate(CodeType.EVENT)
    unknown_match = generate(CodeType.MATCH)
    return [
        (f"/events/{event.public_code}/matches", _body(_new_players())),
        (f"/events/{unknown_event}/matches", _body(_new_players())),
        (f"/matches/{match.public_code}/correction", _body(same, reason=REASON)),
        (f"/matches/{unknown_match}/correction", _body(same, reason=REASON)),
        (f"/matches/{match.public_code}/void", {"reason": REASON}),
        (f"/matches/{unknown_match}/void", {"reason": REASON}),
    ]


def _written() -> tuple[int, int, int, int]:
    return (
        Match.objects.count(),
        AuditEvent.objects.count(),
        QueuedEmail.objects.count() + len(mail.outbox),
        Notification.objects.count(),
    )


def test_an_old_step_gets_403_before_any_lookup_and_writes_nothing(
    event: Event,
    match: Match,
    member: User,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    client = _client(member, stale=True)
    requests = _requests(event, match, players)
    before = _written()

    with django_capture_on_commit_callbacks(execute=True):
        responses = [_post(client, path, body) for path, body in requests]

    for (path, _), response in zip(requests, responses, strict=True):
        assert response.status_code == 403, path
        assert response.json() == STEP_UP, path
    assert _written() == before
    assert Match.objects.get(pk=match.pk).status == MatchStatus.CONFIRMED


def test_the_list_needs_no_recent_step(event: Event, member: User) -> None:
    client = _client(member, stale=True)

    response = client.get(f"/api/v1/organizer/events/{event.public_code}/matches")

    assert response.status_code == 200


def test_a_recent_step_adds_corrects_and_voids(
    event: Event, match: Match, member: User, players: list[Player]
) -> None:
    client = _client(member, stale=False)
    same = [p.public_code for p in players]

    added = _post(client, f"/events/{event.public_code}/matches", _body(_new_players()))
    corrected = _post(
        client, f"/matches/{match.public_code}/correction", _body(same, reason=REASON)
    )
    correction = Match.objects.get(public_code=corrected.json()["code"])
    voided = _post(
        client, f"/matches/{correction.public_code}/void", {"reason": REASON}
    )

    assert added.status_code == 201, added.json()
    assert corrected.status_code == 200, corrected.json()
    assert voided.status_code == 200, voided.json()
    assert voided.json()["status"] == MatchStatus.VOIDED
