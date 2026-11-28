"""The moderator's bulk release actions in the match admin (#371).

Two actions, for one selected trial match: release every pending trial
match of its upload batch, or of its Organizer recorded since its day.
The first POST shows a confirmation page and changes nothing; the
confirm POST runs the service. Made-up data only.
"""

from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.contrib.messages.storage.base import Message
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.admin import NOT_TRIAL, RELEASE_CONFIRMATION
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.services import record_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:matches_match_changelist"
BATCH_ACTION = "release_batch_selected"
ORGANIZER_ACTION = "release_organizer_selected"
REASON = "Made-up release reason."
GAMES = ((11, 7), (11, 9))


@pytest.fixture
def moderator_client(client: Client) -> Client:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client.force_login(account)
    return client


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create(display_name=f"Zqtrial{n} Made-up") for n in range(2)]


def _event(*, trial: bool) -> tuple[Event, User]:
    event: Event = EventFactory.create(organizer=verified_organizer(trial=trial))
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    return event, member


def _batch(players: list[Player], event: Event, member: User) -> list[Match]:
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    return [
        record_match(
            format=MatchFormat.SINGLES,
            team_a=players[:1],
            team_b=players[1:2],
            games=GAMES,
            played_on=date(2026, 3, 1) + timedelta(days=day),
            event=event,
            submitted_by_user=member,
            submission_batch=batch,
            sequence=day,
        ).match
        for day in range(2)
    ]


def _post(
    client: Client, action: str, match: Match, *, confirm: bool = False
) -> tuple["_MonkeyPatchedWSGIResponse", list[Message]]:
    data: dict[str, object] = {
        "action": action,
        "_selected_action": [str(match.pk)],
        "reason": REASON,
    }
    if confirm:
        data["post"] = "yes"
    response = client.post(reverse(CHANGELIST), data)
    return response, list(get_messages(response.wsgi_request))


def _statuses(matches: list[Match]) -> set[str]:
    return set(
        Match.objects.filter(pk__in=[m.pk for m in matches]).values_list(
            "status", flat=True
        )
    )


def test_a_moderator_sees_both_release_actions(
    moderator_client: Client, players: list[Player]
) -> None:
    _batch(players, *_event(trial=True))
    page = moderator_client.get(reverse(CHANGELIST)).content.decode()
    assert BATCH_ACTION in page
    assert ORGANIZER_ACTION in page


def test_staff_without_the_group_cannot_release(
    client: Client, players: list[Player]
) -> None:
    matches = _batch(players, *_event(trial=True))
    client.force_login(UserFactory.create(is_staff=True))
    page = client.get(reverse(CHANGELIST)).content.decode()
    _post(client, BATCH_ACTION, matches[0], confirm=True)
    assert BATCH_ACTION not in page
    assert _statuses(matches) == {MatchStatus.PENDING}


@pytest.mark.parametrize("action", [BATCH_ACTION, ORGANIZER_ACTION])
def test_the_first_post_shows_the_page_and_changes_nothing(
    moderator_client: Client, players: list[Player], action: str
) -> None:
    matches = _batch(players, *_event(trial=True))
    response, _messages = _post(moderator_client, action, matches[0])
    names = [t.name for t in getattr(response, "templates", []) if t.name]
    assert RELEASE_CONFIRMATION in names
    page = response.content.decode()
    assert "Pending trial matches to release: 2" in page
    assert "Zqtrial" not in page
    assert _statuses(matches) == {MatchStatus.PENDING}


@pytest.mark.parametrize("action", [BATCH_ACTION, ORGANIZER_ACTION])
def test_the_confirm_post_releases(
    moderator_client: Client, players: list[Player], action: str
) -> None:
    matches = _batch(players, *_event(trial=True))
    _response, messages = _post(moderator_client, action, matches[0], confirm=True)
    assert _statuses(matches) == {MatchStatus.CONFIRMED}
    assert [str(m) for m in messages] == [
        "2 match(es) released, 0 not pending, 0 refused."
    ]
    assert AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE).count() == 1


def test_a_match_that_is_not_a_trial_match_is_refused(
    moderator_client: Client, players: list[Player]
) -> None:
    matches = _batch(players, *_event(trial=False))
    _response, messages = _post(moderator_client, BATCH_ACTION, matches[0])
    assert [str(m) for m in messages] == [NOT_TRIAL]
    assert not AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE).exists()


def test_the_trial_flag_shows_on_the_match_page(
    moderator_client: Client, players: list[Player]
) -> None:
    [match, _other] = _batch(players, *_event(trial=True))
    url = reverse("admin:matches_match_change", args=[match.pk])
    page = moderator_client.get(url).content.decode()
    assert "Organizer trial" in page
