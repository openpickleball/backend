"""Club self-service operations at /api/v1/clubs/ (#230).

Create, read, profile changes, admin invites and accepting, the admin
list and removal, and Club Organizer Grants, plus the Organizer side
grant list at /api/v1/organizer/. Every operation with a Club code in
its path that changes the Club or lists admin data answers a non-admin
and an unknown or malformed code with one identical 404, and an Account
without MFA with 403 ``mfa_required`` before any lookup. Made-up data
only.
"""

import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.db.models import Model
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import (
    Club,
    ClubInvite,
    ClubOrganizerGrant,
    ClubRole,
    MemberRole,
    Organizer,
    OrganizerInvite,
    OrganizerMember,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form_body,
    verification_request,
    verify,
)
from apps.emails.models import QueuedEmail
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.api import api
from config.auth import MFA_REQUIRED_MESSAGE

pytestmark = pytest.mark.django_db

BASE = "/api/v1/clubs"
MALFORMED_CODE = "not-a-code"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
INVITE_SENT = {
    "message": "If the address can be invited, an invite email is on its way."
}
MFA_REQUIRED = (
    403,
    {"code": "mfa_required", "message": MFA_REQUIRED_MESSAGE, "errors": []},
)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


def _account(*, mfa: bool = True, player: bool = True, verified: bool = True) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=verified, primary=True
    )
    if mfa:
        enroll_totp(account)
    if player:
        PlayerFactory.create(account=account)
    return account


def _unknown_code(code_type: CodeType = CodeType.CLUB) -> str:
    """A well-formed code no record has (the documentation's example)."""
    code = PublicCodePath(code_type).example
    assert not Club.objects.filter(public_code=code).exists()
    return code


def _send(account: User | None, method: str, path: str, body: object = None) -> Any:
    client = Client()
    if account is not None:
        client.force_login(account)
    kwargs: dict[str, Any] = {}
    if body is not None:
        kwargs = {"data": json.dumps(body), "content_type": "application/json"}
    return getattr(client, method)(path, **kwargs)


def _admin_of(club: Club) -> User:
    account = _account()
    ClubRoleFactory.create(club=club, account=account)
    return account


def _invite_key(admin: User, club: Club, email: str) -> str:
    response = _send(
        admin, "post", f"{BASE}/{club.public_code}/invites", {"email": email}
    )
    assert response.status_code == 202
    body = QueuedEmail.objects.filter(to=email).latest("pk").body
    return body.split("/clubs/invites/")[1].split()[0]


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _millis(moment: datetime) -> datetime:
    """``moment`` as the API renders it, to the millisecond."""
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


def _club_out(club: Club) -> dict[str, str | bool | None]:
    club.refresh_from_db()
    return {
        "club": club.public_code,
        "name": club.name,
        "city": club.city,
        "region": club.region,
        "taken_down": False,
        "picture": None,
    }


# Create (AC1)


def test_create_makes_the_account_the_only_admin() -> None:
    account = _account(mfa=False, player=False)

    response = _send(
        account,
        "post",
        BASE,
        {"name": " Made-up Courts ", "city": "Made-up City", "region": "MU"},
    )

    assert response.status_code == 201
    club = Club.objects.get()
    assert response.json() == {
        "club": club.public_code,
        "name": "Made-up Courts",
        "city": "Made-up City",
        "region": "MU",
        "taken_down": False,
        "picture": None,
    }
    assert list(ClubRole.objects.values_list("account_id", "role")) == [
        (account.pk, "admin")
    ]
    actions = sorted(AuditEvent.objects.values_list("action", flat=True))
    assert actions == ["club.create", "club_role.add"]


def test_create_needs_only_a_name() -> None:
    response = _send(_account(), "post", BASE, {"name": "Made-up Courts"})

    assert response.status_code == 201
    assert response.json()["city"] == ""
    assert response.json()["region"] == ""


def test_create_with_an_unverified_login_address_is_403_and_writes_nothing() -> None:
    response = _send(_account(verified=False), "post", BASE, {"name": "Made-up"})

    assert response.status_code == 403
    assert response.json()["message"] == (
        "Verify your email address before creating a club."
    )
    assert not Club.objects.exists()
    assert not AuditEvent.objects.exists()


def test_create_past_the_limit_is_409(settings: Any) -> None:
    settings.CLUB_CREATE_LIMIT_PER_ACCOUNT = 1
    account = _account()
    assert _send(account, "post", BASE, {"name": "One"}).status_code == 201

    response = _send(account, "post", BASE, {"name": "Two"})

    assert response.status_code == 409
    assert response.json()["code"] == "create_limit"
    assert Club.objects.count() == 1


def test_create_signed_out_is_401() -> None:
    assert _send(None, "post", BASE, {"name": "Made-up"}).status_code == 401


@pytest.mark.parametrize(
    ("body", "field", "message"),
    [
        ({"name": "   "}, "name", "Enter a name."),
        ({"name": "x" * 201}, "name", "Keep the name to 200 characters or fewer."),
        ({"name": "Made-up\x07Bell"}, "name", "Remove control or invalid characters."),
        ({"name": 12}, "name", "Enter text."),
        (
            {"name": "Made-up", "city": "x" * 101},
            "city",
            "Keep the city to 100 characters or fewer.",
        ),
        (
            {"name": "Made-up", "region": "Made-up\x00"},
            "region",
            "Remove control or invalid characters.",
        ),
    ],
)
def test_a_bad_value_is_422_with_fixed_text(
    body: dict[str, object], field: str, message: str
) -> None:
    response = _send(_account(), "post", BASE, body)

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["field"].endswith(field)
    assert error["message"] == message
    assert not Club.objects.exists()


def test_create_refuses_unknown_keys() -> None:
    response = _send(_account(), "post", BASE, {"name": "Made-up", "id": 1})

    assert response.status_code == 422
    assert not Club.objects.exists()


# Read (AC2)


def test_any_signed_in_account_reads_a_club() -> None:
    club = ClubFactory.create(name="Made-up Courts", city="Made-up City")

    response = _send(
        _account(mfa=False, player=False), "get", f"{BASE}/{club.public_code}"
    )

    assert response.status_code == 200
    # Club members are off in tests (#884).
    assert response.json() == {
        **_club_out(club),
        "member_count": None,
        "is_member": False,
    }


def test_reading_an_unknown_or_malformed_club_is_404_and_signed_out_401() -> None:
    account = _account()
    club = ClubFactory.create()

    for code in (_unknown_code(), MALFORMED_CODE):
        response = _send(account, "get", f"{BASE}/{code}")
        assert (response.status_code, response.json()) == (404, NOT_FOUND)
    assert _send(None, "get", f"{BASE}/{club.public_code}").status_code == 401


# Club-code operations: identical 404s, MFA first (AC8)


def _code_operations(
    code: str, player: str, organizer: str
) -> list[tuple[str, str, object]]:
    return [
        ("patch", f"{BASE}/{code}", {"name": "Made-up Rename"}),
        ("post", f"{BASE}/{code}/invites", {"email": "x@example.com"}),
        ("get", f"{BASE}/{code}/admins", None),
        ("delete", f"{BASE}/{code}/admins/{player}", None),
        ("get", f"{BASE}/{code}/organizer-grants", None),
        ("post", f"{BASE}/{code}/organizer-grants", {"organizer": organizer}),
        ("delete", f"{BASE}/{code}/organizer-grants/{organizer}", None),
    ]


def _refusals(
    actor: User, code: str, player: str, organizer: str
) -> list[tuple[int, Any]]:
    answers = []
    for method, path, body in _code_operations(code, player, organizer):
        response = _send(actor, method, path, body)
        answers.append((response.status_code, response.json()))
    return answers


def test_a_non_admin_unknown_and_malformed_codes_get_one_404() -> None:
    club = ClubFactory.create(name="Made-up Hidden")
    admin = _admin_of(club)
    organizer = OrganizerFactory.create()
    grant = ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    outsider = _account()
    player = admin.player.public_code
    code = organizer.public_code
    expected = [(404, NOT_FOUND)] * 7

    assert _refusals(outsider, club.public_code, player, code) == expected
    assert _refusals(admin, _unknown_code(), player, code) == expected
    assert _refusals(admin, MALFORMED_CODE, player, code) == expected
    club.refresh_from_db()
    assert club.name == "Made-up Hidden"
    assert not ClubInvite.objects.exists()
    assert ClubRole.objects.count() == 1
    assert list(ClubOrganizerGrant.objects.values_list("pk", flat=True)) == [grant.pk]
    assert not QueuedEmail.objects.exists()


def test_an_account_without_mfa_gets_mfa_required_on_every_code() -> None:
    club = ClubFactory.create()
    admin = _account(mfa=False)
    ClubRoleFactory.create(club=club, account=admin)
    organizer = OrganizerFactory.create().public_code
    player = admin.player.public_code

    for code in (club.public_code, _unknown_code()):
        assert _refusals(admin, code, player, organizer) == [MFA_REQUIRED] * 7


def test_an_unknown_admin_player_or_grant_is_the_same_404() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    elsewhere = _admin_of(ClubFactory.create())
    not_granted = OrganizerFactory.create()
    code = club.public_code

    for player in (elsewhere.player.public_code, _unknown_code(CodeType.PLAYER), "bad"):
        response = _send(admin, "delete", f"{BASE}/{code}/admins/{player}")
        assert (response.status_code, response.json()) == (404, NOT_FOUND)
    for organizer in (
        not_granted.public_code,
        _unknown_code(CodeType.ORGANIZER),
        "bad",
    ):
        response = _send(admin, "delete", f"{BASE}/{code}/organizer-grants/{organizer}")
        assert (response.status_code, response.json()) == (404, NOT_FOUND)


# Profile changes (AC3)


def test_an_admin_changes_the_profile_with_a_field_name_event() -> None:
    club = ClubFactory.create(name="Made-up Old", city="Made-up Town", region="AA")
    admin = _admin_of(club)

    response = _send(
        admin,
        "patch",
        f"{BASE}/{club.public_code}",
        {"name": "Made-up New", "region": ""},
    )

    assert response.status_code == 200
    assert response.json() == {
        "club": club.public_code,
        "name": "Made-up New",
        "city": "Made-up Town",
        "region": "",
        "taken_down": False,
        "picture": None,
    }
    [event] = AuditEvent.objects.filter(action=AuditAction.CLUB_CHANGE)
    assert event.before is None
    assert event.after == {"fields": ["name", "region"]}


def test_an_unchanged_or_empty_patch_records_nothing() -> None:
    club = ClubFactory.create(name="Made-up Same")
    admin = _admin_of(club)
    path = f"{BASE}/{club.public_code}"

    same = _send(admin, "patch", path, {"name": "Made-up Same"})
    empty = _send(admin, "patch", path, {})

    assert same.status_code == 200
    assert empty.status_code == 200
    assert empty.json() == _club_out(club)
    assert not AuditEvent.objects.filter(action=AuditAction.CLUB_CHANGE).exists()


def test_a_null_name_in_a_patch_changes_nothing() -> None:
    club = ClubFactory.create(name="Made-up Kept")
    admin = _admin_of(club)

    response = _send(admin, "patch", f"{BASE}/{club.public_code}", {"name": None})

    assert response.status_code == 200
    assert response.json()["name"] == "Made-up Kept"


def test_a_blank_name_in_a_patch_is_422() -> None:
    club = ClubFactory.create(name="Made-up Kept")
    admin = _admin_of(club)

    response = _send(admin, "patch", f"{BASE}/{club.public_code}", {"name": " "})

    assert response.status_code == 422
    assert response.json()["errors"][0]["message"] == "Enter a name."
    club.refresh_from_db()
    assert club.name == "Made-up Kept"


# Invites (AC4)


def test_the_invite_answer_is_the_same_for_any_address() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    with_account = _account()
    other_admin = _admin_of(club)
    path = f"{BASE}/{club.public_code}/invites"
    answers = []
    for email in (
        with_account.email,
        "nobody.made-up@example.com",
        other_admin.email,
        with_account.email,
    ):
        response = _send(admin, "post", path, {"email": email})
        answers.append((response.status_code, response.json()))

    assert answers == [(202, INVITE_SENT)] * 4
    assert QueuedEmail.objects.filter(to=with_account.email).count() == 2
    assert QueuedEmail.objects.filter(to="nobody.made-up@example.com").count() == 1
    assert not QueuedEmail.objects.filter(to=other_admin.email).exists()
    assert ClubInvite.objects.count() == 2
    for event in AuditEvent.objects.filter(action=AuditAction.CLUB_INVITE_CREATE):
        assert "@" not in json.dumps([event.before, event.after, event.reason])


def test_the_invite_email_has_the_code_and_link_and_no_inviter_or_name() -> None:
    club = ClubFactory.create(name="Made-up Secret Courts")
    admin = _admin_of(club)

    key = _invite_key(admin, club, "new.made-up@example.com")

    [email] = QueuedEmail.objects.all()
    assert f"/clubs/invites/{key}" in email.body
    assert club.public_code in email.body
    for part in (email.subject, email.body, email.html):
        assert admin.email not in part
        assert "Made-up Secret Courts" not in part
        assert admin.player.display_name not in part


def test_an_invalid_address_is_422_with_fixed_text() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)

    response = _send(
        admin, "post", f"{BASE}/{club.public_code}/invites", {"email": "not an address"}
    )

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["message"] == "Enter a valid email address."
    assert "not an address" not in json.dumps(response.json())


def test_open_invites_past_the_cap_are_409(settings: Any) -> None:
    settings.CLUB_OPEN_INVITES_LIMIT = 1
    club = ClubFactory.create()
    admin = _admin_of(club)
    path = f"{BASE}/{club.public_code}/invites"
    _send(admin, "post", path, {"email": "a@example.com"})

    response = _send(admin, "post", path, {"email": "b@example.com"})

    assert response.status_code == 409
    assert response.json()["code"] == "open_invites_limit"
    assert response.json()["message"] == (
        "This club has too many open invites. Wait until some are accepted or expire."
    )


def test_the_invite_has_its_own_day_throttle(settings: Any) -> None:
    settings.API_CLUB_INVITE_THROTTLE_PER_DAY = 2
    club = ClubFactory.create()
    admin = _admin_of(club)
    path = f"{BASE}/{club.public_code}/invites"
    statuses = [
        _send(admin, "post", path, {"email": f"t{n}@example.com"}).status_code
        for n in range(3)
    ]

    assert statuses == [202, 202, 429]
    # The Account's other operations are not counted against it.
    assert _send(admin, "get", f"{BASE}/{club.public_code}/admins").status_code == 200


# Accept (AC4)


def test_accept_makes_the_account_an_admin() -> None:
    club = ClubFactory.create(name="Made-up Courts")
    admin = _admin_of(club)
    invitee = _account(mfa=False)
    key = _invite_key(admin, club, invitee.email)

    response = _send(invitee, "post", f"{BASE}/invites/accept", {"key": key})

    assert response.status_code == 200
    assert response.json() == _club_out(club)
    assert ClubRole.objects.filter(club=club, account=invitee).exists()
    assert not ClubInvite.objects.exists()
    again = _send(invitee, "post", f"{BASE}/invites/accept", {"key": key})
    assert (again.status_code, again.json()) == (404, NOT_FOUND)


def test_every_accept_refusal_is_one_404() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    intended = _account()
    key = _invite_key(admin, club, intended.email)
    unverified = _account(verified=False)
    unverified_key = _invite_key(admin, club, unverified.email)
    no_player = _account(player=False)
    no_player_key = _invite_key(admin, club, no_player.email)
    path = f"{BASE}/invites/accept"

    answers = [
        _send(_account(), "post", path, {"key": key}),
        _send(intended, "post", path, {"key": "made-up-wrong"}),
        _send(intended, "post", path, {"key": "x" * 500}),
        _send(unverified, "post", path, {"key": unverified_key}),
        _send(no_player, "post", path, {"key": no_player_key}),
    ]

    assert [(a.status_code, a.json()) for a in answers] == [(404, NOT_FOUND)] * 5
    assert ClubRole.objects.count() == 1


def test_accept_by_an_admin_is_409_and_uses_the_invite() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    invitee = _account()
    key = _invite_key(admin, club, invitee.email)
    ClubRoleFactory.create(club=club, account=invitee)

    response = _send(invitee, "post", f"{BASE}/invites/accept", {"key": key})

    assert response.status_code == 409
    assert response.json()["code"] == "already_admin"
    assert response.json()["message"] == "You are already an admin of this club."
    assert not ClubInvite.objects.exists()


# Admins (AC4)


def test_the_admin_list_shows_players_and_never_an_email() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    other = _admin_of(club)

    response = _send(admin, "get", f"{BASE}/{club.public_code}/admins")

    assert response.status_code == 200
    expected = sorted(
        [
            {
                "player": admin.player.public_code,
                "display_name": admin.player.display_name,
                "you": True,
            },
            {
                "player": other.player.public_code,
                "display_name": other.player.display_name,
                "you": False,
            },
        ],
        key=lambda row: str(row["player"]),
    )
    assert response.json() == expected
    text = response.content.decode()
    assert admin.email not in text
    assert other.email not in text


def test_remove_an_admin_then_the_last_admin_is_409() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    other = _admin_of(club)
    _invite_key(other, club, "from.other@example.com")

    removed = _send(
        admin, "delete", f"{BASE}/{club.public_code}/admins/{other.player.public_code}"
    )
    last = _send(
        admin, "delete", f"{BASE}/{club.public_code}/admins/{admin.player.public_code}"
    )

    assert removed.status_code == 204
    assert not ClubRole.objects.filter(account=other).exists()
    assert not ClubInvite.objects.exists()
    assert last.status_code == 409
    assert last.json()["code"] == "last_admin"
    assert last.json()["message"] == (
        "A club must keep at least one admin with two-factor authentication."
    )
    assert ClubRole.objects.filter(account=admin).exists()


# Grants (AC5)


def test_grant_list_and_remove_an_organizer_from_the_club_side() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    organizer = OrganizerFactory.create(name="Made-up Hidden Organizer")
    path = f"{BASE}/{club.public_code}/organizer-grants"

    granted = _send(admin, "post", path, {"organizer": organizer.public_code.lower()})
    again = _send(admin, "post", path, {"organizer": organizer.public_code})
    listed = _send(admin, "get", path)

    assert granted.status_code == 201
    grant = ClubOrganizerGrant.objects.get()
    assert granted.json()["organizer"] == organizer.public_code
    assert _when(granted.json()["created_at"]) == _millis(grant.created_at)
    assert again.status_code == 409
    assert again.json()["code"] == "already_granted"
    assert listed.status_code == 200
    assert listed.json() == [granted.json()]
    assert "Made-up Hidden Organizer" not in listed.content.decode()

    removed = _send(admin, "delete", f"{path}/{organizer.public_code}")

    assert removed.status_code == 204
    assert not ClubOrganizerGrant.objects.exists()
    actions = list(
        AuditEvent.objects.filter(action__startswith="club_organizer_grant.")
        .order_by("pk")
        .values_list("action", "actor_user_id")
    )
    assert actions == [
        ("club_organizer_grant.add", admin.pk),
        ("club_organizer_grant.remove", admin.pk),
    ]


def test_granting_an_unknown_or_malformed_organizer_is_404() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    path = f"{BASE}/{club.public_code}/organizer-grants"

    for organizer in (_unknown_code(CodeType.ORGANIZER), "bad", ""):
        response = _send(admin, "post", path, {"organizer": organizer})
        assert (response.status_code, response.json()) == (404, NOT_FOUND)
    assert not ClubOrganizerGrant.objects.exists()


# The Organizer side (#230): either role reads it (#776)


def _member_of(
    organizer: Organizer, role: str = MemberRole.MATCH_MANAGER, **fields: Any
) -> User:
    account = _account()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=role, **fields
    )
    return account


def _club_grants_path(code: str) -> str:
    return f"/api/v1/organizer/organizers/{code}/club-grants"


@pytest.mark.parametrize("is_verified", [False, True])
def test_the_organizer_side_lists_club_grants_for_either_role(
    is_verified: bool,
) -> None:
    organizer = OrganizerFactory.create()
    if is_verified:
        verify(organizer)
    # Verifying builds a grant of its own; only the two below matter here.
    ClubOrganizerGrant.objects.all().delete()
    clubs = [
        ClubFactory.create(name="Made-up Courts", city="Made-up City", region="MU"),
        ClubFactory.create(name="Made-up Center", city="", region=""),
    ]
    grants = {
        club.public_code: ClubOrganizerGrantFactory.create(
            club=club, organizer=organizer
        )
        for club in clubs
    }
    ClubOrganizerGrantFactory.create()  # another Organizer's
    path = _club_grants_path(organizer.public_code)

    as_admin = _send(_member_of(organizer, MemberRole.ADMIN), "get", path)
    as_manager = _send(_member_of(organizer), "get", path)

    assert (as_admin.status_code, as_manager.status_code) == (200, 200)
    assert as_manager.json() == as_admin.json()
    rows = as_manager.json()
    for row in rows:
        created_at = _when(row.pop("created_at"))
        assert created_at == _millis(grants[row["club"]].created_at)
    assert rows == [
        {
            "club": club.public_code,
            "name": club.name,
            "city": club.city,
            "region": club.region,
        }
        for club in sorted(clubs, key=lambda club: club.public_code)
    ]


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_held_member_reads_the_club_grants_only_after_its_hold(role: str) -> None:
    organizer = verify(OrganizerFactory.create())
    held = _member_of(organizer, role, hold_ends_at=timezone.now() + timedelta(hours=1))
    path = _club_grants_path(organizer.public_code)
    unknown = _send(held, "get", _club_grants_path(_unknown_code(CodeType.ORGANIZER)))

    refused = _send(held, "get", path)

    assert (refused.status_code, refused.json()) == (404, NOT_FOUND)
    assert refused.content == unknown.content
    OrganizerMember.objects.filter(account=held).update(
        hold_ends_at=timezone.now() - timedelta(seconds=1)
    )
    response = _send(held, "get", path)
    assert response.status_code == 200
    assert len(response.json()) == 1


def test_an_outsider_gets_the_unknown_code_404_on_the_club_grants() -> None:
    organizer = OrganizerFactory.create()
    ClubOrganizerGrantFactory.create(organizer=organizer)
    path = _club_grants_path(organizer.public_code)
    elsewhere = OrganizerFactory.create()

    for actor in (
        _account(),
        _member_of(elsewhere),
        _member_of(elsewhere, MemberRole.ADMIN),
    ):
        refused = _send(actor, "get", path)
        unknown = _send(
            actor, "get", _club_grants_path(_unknown_code(CodeType.ORGANIZER))
        )
        malformed = _send(actor, "get", _club_grants_path(MALFORMED_CODE))
        assert (refused.status_code, refused.json()) == (404, NOT_FOUND)
        assert (unknown.status_code, unknown.content) == (404, refused.content)
        assert (malformed.status_code, malformed.content) == (404, refused.content)


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_without_mfa_gets_mfa_required_on_the_club_grants(role: str) -> None:
    organizer = OrganizerFactory.create()
    no_mfa = _account(mfa=False)
    OrganizerMemberFactory.create(
        organizer=organizer, account=no_mfa, role=role, mfa=False
    )

    for code in (organizer.public_code, _unknown_code(CodeType.ORGANIZER)):
        refused = _send(no_mfa, "get", _club_grants_path(code))
        assert (refused.status_code, refused.json()) == MFA_REQUIRED


# Reading the grants gives a match manager no admin operation (#776). The
# body builder takes the named Club's code.
_ADMIN_OPERATIONS: list[tuple[str, str, str, Callable[[str], object]]] = [
    ("rename", "patch", "", lambda club: {"name": "Made-up Rename"}),
    (
        "invite",
        "post",
        "/invites",
        lambda club: {"email": "made.up.invitee@example.com", "role": "admin"},
    ),
    ("members", "get", "/members", lambda club: None),
    ("role", "patch", "/members/{player}", lambda club: {"role": "admin"}),
    ("remove", "delete", "/members/{player}", lambda club: None),
    ("read request", "get", "/verification-request", lambda club: None),
    (
        "make request",
        "post",
        "/verification-request",
        lambda club: request_form_body(clubs=[club]),
    ),
    (
        "update request",
        "patch",
        "/verification-request",
        lambda club: request_form_body(clubs=[club]),
    ),
    ("withdraw request", "delete", "/verification-request", lambda club: None),
    ("checks", "post", "/verification-request/checks", lambda club: None),
    ("listing", "put", "/listing", lambda club: {"listed": False}),
]


def _organizer_state() -> list[list[dict[str, Any]]]:
    """Every row an admin operation could write."""
    models: tuple[type[Model], ...] = (
        Organizer,
        OrganizerMember,
        OrganizerInvite,
        OrganizerVerificationRequest,
        OrganizerVerificationQuestion,
        AuditEvent,
        QueuedEmail,
    )
    return [list(model._default_manager.order_by("pk").values()) for model in models]


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [operation[1:] for operation in _ADMIN_OPERATIONS],
    ids=[operation[0] for operation in _ADMIN_OPERATIONS],
)
def test_a_match_manager_who_reads_the_grants_is_refused_every_admin_operation(
    method: str, suffix: str, body: Callable[[str], object]
) -> None:
    organizer = OrganizerFactory.create()
    admin = _member_of(organizer, MemberRole.ADMIN)
    manager = _member_of(organizer)
    target = _member_of(organizer)
    club = ClubFactory.create()
    # An open request with an open question, so each operation has a target.
    OrganizerVerificationQuestion.objects.create(
        request=verification_request(organizer, clubs=[club]),
        note="Made-up question.",
    )
    path = f"/api/v1/organizer/organizers/{organizer.public_code}" + suffix.format(
        player=target.player.public_code
    )
    grants = _send(manager, "get", _club_grants_path(organizer.public_code))
    assert grants.status_code == 200
    before = _organizer_state()

    refused = _send(manager, method, path, body(club.public_code))

    assert (refused.status_code, refused.json()) == (404, NOT_FOUND)
    assert _organizer_state() == before
    # The same call reaches the admin, so the role is what refused it. Making
    # a second request is a 409 for the admin.
    allowed = _send(admin, method, path, body(club.public_code))
    assert allowed.status_code in {200, 201, 202, 204, 409}


def test_the_accept_path_does_not_collide_with_a_club_code() -> None:
    account = _account()

    as_code = _send(account, "get", f"{BASE}/invites")
    wrong_method = _send(account, "get", f"{BASE}/invites/accept")
    accept = _send(account, "post", f"{BASE}/invites/accept", {"key": "made-up"})

    assert (as_code.status_code, as_code.json()) == (404, NOT_FOUND)
    assert wrong_method.status_code == 405
    assert (accept.status_code, accept.json()) == (404, NOT_FOUND)


def test_the_invite_answer_has_its_own_schema() -> None:
    schema = api.get_openapi_schema()
    operation = schema["paths"]["/api/v1/clubs/{code}/invites"]["post"]
    accepted = operation["responses"][202]["content"]["application/json"]["schema"]

    assert accepted == {"$ref": "#/components/schemas/ClubInviteSentOut"}
