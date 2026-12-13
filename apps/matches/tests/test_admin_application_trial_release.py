"""The match admin's release of an application's trial matches (#557,
ADR 0128), next to the Organizer trial's actions (#371).

For one selected direct trial match: release its upload batch, or every
trial match of its application recorded since its day. The first POST
shows a confirmation page that names the application by ``client_id``
only and changes nothing. Made-up data only.
"""

from datetime import date, timedelta

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.admin import NO_BATCH, NOT_APPLICATION_TRIAL, NOT_ORGANIZER_TRIAL
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.permissions import MODERATOR_GROUP, MatchActionDenied
from apps.matches.services import record_match
from apps.matches.tests.factories import direct_application
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:matches_match_changelist"
BATCH_ACTION = "release_batch_selected"
ORGANIZER_ACTION = "release_organizer_selected"
APPLICATION_ACTION = "release_application_selected"
REASON = "Made-up release reason."
APP_NAME = "Zanzibarro Quillfeather"


@pytest.fixture
def moderator_client(client: Client) -> Client:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client.force_login(account)
    return client


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _direct(
    application: PartnerApplication,
    players: list[Player],
    day: int = 0,
    batch: SubmissionBatch | None = None,
) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=((11, 7), (11, 9)),
        played_on=date(2026, 3, 1) + timedelta(days=day),
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        submission_batch=batch,
        sequence=day,
    ).match


def _post(
    client: Client, action: str, match: Match, *, confirm: bool = False
) -> tuple[str, list[str]]:
    """The page, and the messages not shown on an earlier one."""
    data: dict[str, object] = {
        "action": action,
        "_selected_action": [str(match.pk)],
        "reason": REASON,
    }
    if confirm:
        data["post"] = "yes"
    response = client.post(reverse(CHANGELIST), data)
    sent = [str(message) for message in get_messages(response.wsgi_request)]
    return response.content.decode(), sent


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


@pytest.mark.parametrize("action", [BATCH_ACTION, APPLICATION_ACTION])
def test_the_page_comes_first_and_the_confirm_post_releases(
    action: str, moderator_client: Client, players: list[Player]
) -> None:
    application = direct_application(name=APP_NAME)
    batch = SubmissionBatch.objects.create(submitted_by_application=application)
    matches = [_direct(application, players, day, batch) for day in range(2)]

    page, _sent = _post(moderator_client, action, matches[0])
    assert "Pending trial matches to release: 2" in page
    assert "Zanzibarro" not in page
    assert (application.client_id in page) is (action == APPLICATION_ACTION)
    assert {_status(match) for match in matches} == {MatchStatus.PENDING}

    _page, sent = _post(moderator_client, action, matches[0], confirm=True)
    assert sent == ["2 match(es) released, 0 not pending, 0 refused."]
    assert {_status(match) for match in matches} == {MatchStatus.CONFIRMED}
    [run] = AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE)
    assert run.reason == REASON


def test_a_direct_match_with_no_batch_has_no_batch_release(
    moderator_client: Client, players: list[Player]
) -> None:
    match = _direct(direct_application(), players)
    _page, sent = _post(moderator_client, BATCH_ACTION, match, confirm=True)
    assert sent == [NO_BATCH]
    assert _status(match) == MatchStatus.PENDING


def test_each_action_takes_its_own_kind_of_trial_match(
    moderator_client: Client, players: list[Player]
) -> None:
    direct = _direct(direct_application(), players)
    event = EventFactory.create(organizer=verified_organizer(trial=True))
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    organized = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=((11, 7), (11, 9)),
        played_on=date(2026, 3, 9),
        event=event,
        submitted_by_user=member,
    ).match

    for action, match, text in (
        (ORGANIZER_ACTION, direct, NOT_ORGANIZER_TRIAL),
        (APPLICATION_ACTION, organized, NOT_APPLICATION_TRIAL),
    ):
        _page, sent = _post(moderator_client, action, match, confirm=True)
        assert sent[-1] == text
        assert _status(match) == MatchStatus.PENDING


def test_the_release_is_offered_to_moderators_only(
    client: Client, players: list[Player]
) -> None:
    match = _direct(direct_application(), players)
    client.force_login(UserFactory.create(is_staff=True, is_superuser=False))
    page = client.get(reverse(CHANGELIST)).content.decode()
    _post(client, APPLICATION_ACTION, match, confirm=True)
    assert APPLICATION_ACTION not in page
    assert _status(match) == MatchStatus.PENDING
    assert MatchActionDenied.message not in page


def test_the_flag_shows_and_filters(
    moderator_client: Client, players: list[Player]
) -> None:
    trial = _direct(direct_application(), players)
    trusted = _direct(direct_application(trial=False), players, 4)

    url = reverse("admin:matches_match_change", args=[trial.pk])
    assert "Application trial" in moderator_client.get(url).content.decode()
    listed = moderator_client.get(
        reverse(CHANGELIST), {"application_trial__exact": "1"}
    ).content.decode()
    assert str(trial.public_code) in listed
    assert str(trusted.public_code) not in listed
