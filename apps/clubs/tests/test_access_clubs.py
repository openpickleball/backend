"""Only a Club's or an Organizer's own people act for it (#978).

Each operation is called by people of several standings that are not enough: an
outsider, people who hold roles elsewhere, a member without two-factor
authentication, and one still in a New Member Hold. None reads or changes
anything, and the right person's same request goes through. A new
operation under ``/api/v1/organizer/organizers/{code}`` or
``/api/v1/clubs/{code}`` fails ``test_every_operation_is_listed`` until it is
added here. Made-up data only.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.apps import apps
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.invites import invite_handle
from apps.clubs.models import (
    Club,
    MemberRole,
    Organizer,
    OrganizerVerificationQuestion,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerInviteFactory,
    OrganizerMemberFactory,
    request_form_body,
    verification_request,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches.tests.factories import direct_application
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
)
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.tests.factories import PlayerFactory
from config.tests.endpoint_access import api_operations

pytestmark = pytest.mark.django_db

ORGANIZER_PATH = "/api/v1/organizer/organizers/{code}"
CLUB_PATH = "/api/v1/clubs/{code}"
JSON = "application/json"
EVENTS = "/api/v1/organizer/events"
NOT_FOUND = (404, "not_found")
MFA_REQUIRED = (403, "mfa_required")
DONE = {200, 201, 202, 204}
PLATFORM_ID = "made-up-platform-7731"
# What a refused request could have changed.
WATCHED_APPS = {"clubs", "events", "platform_links", "emails"}
WATCHED_MODELS = {"OrganizerApplicationGrant", "ClubApplicationGrant"}


def _account(*, mfa: bool = True) -> User:
    """An Account with a verified address and a Player."""
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _member(
    organizer: Organizer,
    role: MemberRole = MemberRole.ADMIN,
    *,
    mfa: bool = True,
    **fields: Any,
) -> User:
    account = _account(mfa=mfa)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=role, mfa=mfa, **fields
    )
    return account


def _held(organizer: Organizer) -> User:
    """An admin still in the New Member Hold."""
    return _member(organizer, hold_ends_at=timezone.now() + timedelta(hours=5))


def _club_admin(club: Club, *, mfa: bool = True) -> User:
    account = _account(mfa=mfa)
    ClubRoleFactory.create(club=club, account=account)
    return account


def _rows() -> dict[str, list[tuple[Any, ...]]]:
    """Every row a refused request could have changed."""
    return {
        model._meta.label: list(model._base_manager.order_by("pk").values_list())
        for model in apps.get_models()
        if model._meta.app_label in WATCHED_APPS or model.__name__ in WATCHED_MODELS
    }


def _send(
    account: User, operation_id: str, call: "Call", values: dict[str, str]
) -> Any:
    found = api_operations()[operation_id]
    client = Client()
    client.force_login(account)
    body = call.body(values) if call.body else None
    return client.generic(
        found.operation.methods[0],
        found.path.format(**values) + call.query.format(**values),
        "" if body is None else json.dumps(body),
        content_type=JSON,
    )


def _answer(response: Any) -> tuple[int, str]:
    """A refusal's status and error code; the message is fixed text."""
    return response.status_code, response.json().get("code", "")


@dataclass(frozen=True)
class Call:
    """How to call one operation, filled from a world's ``values``."""

    body: Callable[[dict[str, str]], dict[str, Any]] | None = None
    query: str = ""
    # A match manager may use it too, not only an admin.
    any_member: bool = False
    world: str = "verified"


# Organizers.

ORGANIZER_CALLS = {
    "update_organizer": Call(
        lambda v: {"name": "Made-up Taken Name"}, world="unverified"
    ),
    "set_organizer_listing": Call(lambda v: {"listed": False}),
    "invite_organizer_member": Call(
        lambda v: {"email": "invited.player@example.org", "role": "admin"}
    ),
    "list_organizer_invites": Call(),
    "cancel_organizer_invite": Call(),
    "list_organizer_members": Call(),
    "change_organizer_member_role": Call(lambda v: {"role": "match_manager"}),
    "remove_organizer_member": Call(),
    "close_organizer": Call(world="unverified"),
    "request_organizer_verification": Call(
        lambda v: request_form_body(), world="unverified"
    ),
    "get_organizer_verification_request": Call(world="requested"),
    "update_organizer_verification_request": Call(
        lambda v: request_form_body(), world="requested"
    ),
    "withdraw_organizer_verification_request": Call(world="requested"),
    "check_organizer_verification_request": Call(world="requested"),
    "grant_organizer_application": Call(
        lambda v: {"application": v["new_application"]}
    ),
    "remove_organizer_application_grant": Call(),
    "list_organizer_club_grants": Call(any_member=True),
    "list_organizer_partner_applications": Call(any_member=True),
    "list_platform_player_links": Call(any_member=True),
    "create_platform_player_link": Call(
        lambda v: {
            "application": v["application"],
            "platform_player_id": "made-up-platform-8842",
            "player": v["new_player"],
        },
        any_member=True,
    ),
    "confirm_platform_player_link": Call(
        lambda v: {
            "application": v["application"],
            "platform_player_id": PLATFORM_ID,
        },
        any_member=True,
    ),
    "remove_platform_player_link": Call(
        query="?application={application}", any_member=True
    ),
}


def _organizer(world: str) -> Organizer:
    if world == "verified":
        return verified_organizer()
    organizer: Organizer = OrganizerFactory.create()
    if world == "requested":
        request = verification_request(organizer, website="https://example.org/made-up")
        # An update only answers a moderator's question.
        OrganizerVerificationQuestion.objects.create(
            request=request, note="Made-up question?"
        )
    return organizer


def _organizer_values(organizer: Organizer, operation_id: str) -> dict[str, str]:
    """The Organizer's own records, which the path and body name."""
    application = PartnerApplicationFactory.create()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    linked = PlayerFactory.create()
    PlatformPlayerLink.objects.create(
        application=application,
        platform_player_id=PLATFORM_ID,
        player=linked,
        source=LinkSource.ORGANIZER_CONFIRMED,
        organizer=organizer,
    )
    a_member = _member(organizer).player
    return {
        "code": str(organizer.public_code),
        "player": str(
            linked.public_code if "platform" in operation_id else a_member.public_code
        ),
        "application": application.client_id,
        "new_application": approved_application().client_id,
        "new_player": PlayerFactory.create().public_code,
        "invite": invite_handle(OrganizerInviteFactory.create(organizer=organizer)),
    }


@pytest.mark.parametrize("operation_id", sorted(ORGANIZER_CALLS))
def test_only_the_organizers_own_members_act_for_it(operation_id: str) -> None:
    call = ORGANIZER_CALLS[operation_id]
    organizer = _organizer(call.world)
    values = _organizer_values(organizer, operation_id)
    other = verified_organizer()
    refused = {
        "outsider": _account(),
        "admin of another Organizer": _member(other),
        "manager of another Organizer": _member(other, MemberRole.MATCH_MANAGER),
        "admin in the hold": _held(organizer),
        "Club admin": _club_admin(ClubFactory.create()),
    }
    manager = _member(organizer, MemberRole.MATCH_MANAGER)
    if not call.any_member:
        refused["match manager"] = manager
    no_mfa = _member(organizer, mfa=False)
    admin = _member(organizer)
    before = _rows()

    answers = {
        who: _answer(_send(account, operation_id, call, values))
        for who, account in refused.items()
    }

    assert answers == dict.fromkeys(refused, NOT_FOUND)
    assert _answer(_send(no_mfa, operation_id, call, values)) == MFA_REQUIRED
    assert _rows() == before
    allowed = _send(manager if call.any_member else admin, operation_id, call, values)
    assert allowed.status_code in DONE, allowed.content


# Clubs.

CLUB_CALLS = {
    "update_club": Call(lambda v: {"name": "Made-up Taken Name"}),
    "invite_club_admin": Call(lambda v: {"email": "invited.player@example.org"}),
    "list_club_invites": Call(),
    "cancel_club_invite": Call(),
    "list_club_admins": Call(),
    "remove_club_admin": Call(),
    "list_club_organizer_grants": Call(),
    "grant_club_organizer": Call(lambda v: {"organizer": v["new_organizer"]}),
    "remove_club_organizer_grant": Call(),
    "list_club_application_grants": Call(),
    "grant_club_application": Call(lambda v: {"application": v["new_application"]}),
    "remove_club_application_grant": Call(),
    "delete_club_picture": Call(),
}
# Any signed-in Account may use these, and an upload is not JSON:
# test_club_picture_api.py tests it.
NOT_ADMIN_ONLY = {
    "get_club",
    "get_club_picture",
    "join_club",
    "leave_club",
    "list_club_events",
    "list_club_matches",
    "list_club_members",
    "list_club_rankings",
    "report_club",
    "report_club_picture",
    "upload_club_picture",
}


@pytest.mark.parametrize("operation_id", sorted(CLUB_CALLS))
def test_only_the_clubs_own_admins_act_for_it(operation_id: str) -> None:
    call = CLUB_CALLS[operation_id]
    club = ClubFactory.create()
    organizer = OrganizerFactory.create()
    ClubOrganizerGrantFactory.create(organizer=organizer, club=club)
    grant = ClubApplicationGrantFactory.create(club=club)
    values = {
        "code": str(club.public_code),
        "player": str(_club_admin(club).player.public_code),
        "organizer": str(organizer.public_code),
        "application": grant.application.client_id,
        "new_organizer": str(OrganizerFactory.create().public_code),
        "new_application": direct_application().client_id,
        "invite": invite_handle(ClubInviteFactory.create(club=club)),
    }
    a_player = _account()
    joined = Client()
    joined.force_login(a_player)
    path = api_operations()["join_club"].path.format(**values)
    assert joined.put(path).status_code in DONE
    refused = {
        "outsider": _account(),
        "admin of another Club": _club_admin(ClubFactory.create()),
        "admin of a granted Organizer": _member(organizer),
        "Club member": a_player,
    }
    no_mfa, admin = _club_admin(club, mfa=False), _club_admin(club)
    before = _rows()

    answers = {
        who: _answer(_send(account, operation_id, call, values))
        for who, account in refused.items()
    }

    assert answers == dict.fromkeys(refused, NOT_FOUND)
    assert _answer(_send(no_mfa, operation_id, call, values)) == MFA_REQUIRED
    assert _rows() == before
    allowed = _send(admin, operation_id, call, values)
    assert allowed.status_code in DONE, allowed.content


def test_every_operation_is_listed() -> None:
    live = api_operations()

    def under(path: str) -> set[str]:
        return {name for name, found in live.items() if found.path.startswith(path)}

    assert under(ORGANIZER_PATH) == ORGANIZER_CALLS.keys()
    assert under(CLUB_PATH) == CLUB_CALLS.keys() | NOT_ADMIN_ONLY


# The lists an admin reads, and the key that names each row.
ORGANIZER_LISTS = {
    "list_organizer_invites": "invite",
    "list_organizer_members": "player",
    "list_organizer_club_grants": "club",
    "list_organizer_partner_applications": "application",
    "list_platform_player_links": "player",
}
CLUB_LISTS = {
    "list_club_invites": "invite",
    "list_club_admins": "player",
    "list_club_organizer_grants": "organizer",
    "list_club_application_grants": "application",
}


def _listed(account: User, operation_id: str, code: object, key: str) -> set[str]:
    response = _send(account, operation_id, Call(), {"code": str(code)})
    assert response.status_code == 200, response.content
    return {row[key] for row in response.json()}


@pytest.mark.parametrize("operation_id", sorted(ORGANIZER_LISTS))
def test_each_organizers_list_holds_only_its_own_rows(operation_id: str) -> None:
    worlds = []
    for _ in range(2):
        organizer = verified_organizer()
        admin = _member(organizer)
        ClubOrganizerGrantFactory.create(organizer=organizer, club=ClubFactory.create())
        _organizer_values(organizer, operation_id)
        worlds.append((organizer, admin))
    lists = [
        _listed(
            admin, operation_id, organizer.public_code, ORGANIZER_LISTS[operation_id]
        )
        for organizer, admin in worlds
    ]

    # Each has the same number of rows, and none in common.
    assert len(lists[0]) == len(lists[1]) > 0
    assert lists[0].isdisjoint(lists[1])


@pytest.mark.parametrize("operation_id", sorted(CLUB_LISTS))
def test_each_clubs_list_holds_only_its_own_rows(operation_id: str) -> None:
    worlds = []
    for _ in range(2):
        club = ClubFactory.create()
        ClubOrganizerGrantFactory.create(club=club, organizer=OrganizerFactory.create())
        ClubApplicationGrantFactory.create(club=club)
        ClubInviteFactory.create(club=club)
        worlds.append((club, _club_admin(club)))
    lists = [
        _listed(admin, operation_id, club.public_code, CLUB_LISTS[operation_id])
        for club, admin in worlds
    ]

    assert len(lists[0]) == len(lists[1]) == 1
    assert lists[0].isdisjoint(lists[1])


def test_my_clubs_leave_out_another_players_club() -> None:
    mine, theirs = ClubFactory.create(), ClubFactory.create()
    clients = []
    for club in (mine, theirs):
        client = Client()
        client.force_login(_account())
        path = api_operations()["join_club"].path.format(code=club.public_code)
        assert client.put(path).status_code in DONE
        clients.append(client)

    listed = clients[0].get("/api/v1/me/clubs")

    assert listed.status_code == 200
    assert mine.public_code in listed.content.decode()
    assert theirs.public_code not in listed.content.decode()


# Events.


def test_only_the_organizers_own_members_manage_its_events() -> None:
    organizer = verified_organizer()
    event = EventFactory.create(organizer=organizer)
    path = f"{EVENTS}/{event.public_code}"
    refused = [
        _account(),
        _member(verified_organizer()),
        _held(organizer),
        _member(organizer, mfa=False),
        _club_admin(ClubFactory.create()),
    ]
    member = _member(organizer, MemberRole.MATCH_MANAGER)
    body = {
        "organizer": organizer.public_code,
        "name": "Made-up Winter Ladder",
        "kind": "league",
        "start_date": event.start_date.isoformat(),
        "end_date": event.end_date.isoformat(),
    }
    before = _rows()

    def answers(account: User) -> list[int]:
        client = Client()
        client.force_login(account)
        return [
            client.post(EVENTS, body, content_type=JSON).status_code,
            client.patch(
                path, {"name": "Made-up New Name"}, content_type=JSON
            ).status_code,
            client.delete(path).status_code,
        ]

    for account in refused:
        assert answers(account) == [403, 404, 404]
    assert _rows() == before
    assert answers(member) == [201, 200, 204]
