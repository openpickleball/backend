"""What a taken-down Club hides and refuses, and that a put back undoes
it (#888, ADR 0171).

The rule is in ``apps.clubs.visibility``. Every read of a Club is tried
while it is shown, taken down, and put back. Recorded matches, existing
Events, and the player's own data export keep naming it. Made-up data
only.
"""

import json
import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.storage import InMemoryStorage
from django.db import transaction
from django.db.models import QuerySet
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditEvent
from apps.clubs import self_service
from apps.clubs.club_picture_reports import ClubPictureReportRefused
from apps.clubs.club_self_service import CLUB_TAKEN_DOWN_MESSAGE
from apps.clubs.invites import hash_invite_key
from apps.clubs.models import (
    Club,
    ClubInvite,
    ClubOrganizerGrant,
    ClubRole,
    MemberRole,
    Organizer,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form,
    request_form_body,
    verification_request,
    verified_organizer,
    verify_login_address,
)
from apps.clubs.tests.picture_support import (
    club_pictures_on,
    picture_objects,
    picture_report,
    upload,
)
from apps.clubs.verification_requests import evidence_level_met, granted_club_codes
from apps.clubs.visibility import clubs_readable_by, hold_shown_club, shown_clubs
from apps.events.tests.factories import EventFactory
from apps.exports.builder import build_export
from apps.matches.models import Match
from apps.matches.permissions import (
    MatchPermissionDenied,
    MatchSubmission,
    can_create_match,
    can_submit_direct,
    club_grants_application,
    may_name_its_club_q,
)
from apps.matches.services import MatchValidationError, hold_direct_authority
from apps.matches.submission_format import MatchSubmissionIn, resolve_submission
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.partners.club_grants import clubs_for_application
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.tests.factories import ClubApplicationGrantFactory
from apps.players.models import Player
from apps.players.services import UNKNOWN_CLUB_MESSAGE, update_profile
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import picture_storage, stored_names
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType

__all__ = ["club_pictures_on", "picture_storage"]

pytestmark = pytest.mark.django_db

BASE = "/api/v1/clubs"
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create(name="Made-up Riverside Club")
    return made


@pytest.fixture
def club_members_on(settings: Any) -> None:
    settings.CLUB_MEMBERS_ENABLED = True


def _take_down(club: Club) -> None:
    Club.objects.filter(pk=club.pk).update(taken_down_at=timezone.now())


def _put_back(club: Club) -> None:
    Club.objects.filter(pk=club.pk).update(taken_down_at=None)


def _send(account: User, method: str, path: str, body: object = None) -> Any:
    client = Client()
    client.force_login(account)
    kwargs: dict[str, Any] = {}
    if body is not None:
        kwargs = {"data": json.dumps(body), "content_type": "application/json"}
    return getattr(client, method)(path, **kwargs)


def _admin_of(club: Club) -> User:
    account: User = UserFactory.create()
    verify_login_address(account)
    enroll_totp(account)
    PlayerFactory.create(account=account)
    ClubRoleFactory.create(club=club, account=account)
    return account


def _organizer_admin(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _home_player(club: Club) -> Player:
    player: Player = PlayerFactory.create(account=UserFactory.create(), home_club=club)
    player.privacy.club_visibility = "signed_in"
    player.privacy.save()
    return player


def _granted_event(club: Club) -> Any:
    organizer = verified_organizer()
    account = _organizer_admin(organizer)
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    return EventFactory.create(club=club, organizer=organizer), account


# One function per read or rule: it prepares its records while the Club is
# shown, and returns a check that is True while the Club is there for it.
Check = Callable[[], bool]


def _get_club(club: Club) -> Check:
    account = UserFactory.create()
    return lambda: (
        _send(account, "get", f"{BASE}/{club.public_code}").status_code == 200
    )


def _list_club_events(club: Club) -> Check:
    event, _ = _granted_event(club)
    account = UserFactory.create()

    def check() -> bool:
        response = _send(account, "get", f"{BASE}/{club.public_code}/events")
        if response.status_code == 404:
            return False
        return [item["code"] for item in response.json()["items"]] == [
            event.public_code
        ]

    return check


def _profile_of_another(club: Club) -> Check:
    player = _home_player(club)
    viewer = UserFactory.create()
    path = f"/api/v1/players/{player.public_code}"
    return lambda: _send(viewer, "get", path).json()["home_club"] is not None


def _own_profile(club: Club) -> Check:
    player = _home_player(club)
    return lambda: (
        _send(player.account, "get", "/api/v1/me/player").json()["home_club"]
        is not None
    )


def _choose_home_club(club: Club) -> Check:
    player = PlayerFactory.create(account=UserFactory.create())

    def check() -> bool:
        response = _send(
            player.account,
            "patch",
            "/api/v1/me/player",
            {"home_club": club.public_code},
        )
        if response.status_code == 422:
            (error,) = response.json()["errors"]
            assert error["message"] == UNKNOWN_CLUB_MESSAGE
            return False
        return bool(response.status_code == 200)

    return check


def _choose_home_club_service(club: Club) -> Check:
    """The rule under the lock, for a take down after the API's read."""
    player = PlayerFactory.create(account=UserFactory.create())

    def check() -> bool:
        try:
            with transaction.atomic():
                update_profile(
                    player=player, actor=player.account, changes={"home_club": club}
                )
        except ValidationError as error:
            # False for the one refusal expected, as for an unknown Club.
            return error.message_dict != {"home_club": [UNKNOWN_CLUB_MESSAGE]}
        return True

    return check


def _name_on_event_api(club: Club) -> Check:
    organizer = verified_organizer()
    account = _organizer_admin(organizer)
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    today = timezone.now().date().isoformat()

    def check() -> bool:
        response = _send(
            account,
            "post",
            "/api/v1/organizer/events",
            {
                "organizer": organizer.public_code,
                "club": club.public_code,
                "name": "Made-up Open",
                "kind": "tournament",
                "start_date": today,
                "end_date": today,
            },
        )
        assert response.status_code in {201, 422}, response.content
        return bool(response.status_code == 201)

    return check


def _name_on_event_model(club: Club) -> Check:
    organizer = verified_organizer()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)

    def check() -> bool:
        event = EventFactory.build(club=club, organizer=organizer)
        return not event._club_needs_grant()

    return check


def _match_on_existing_event(club: Club) -> Check:
    event, account = _granted_event(club)
    submission = MatchSubmission(event=event, club=club, player_ids=frozenset())
    return lambda: can_create_match(account, submission)


def _application(club: Club) -> PartnerApplication:
    application = direct_application()
    ClubApplicationGrantFactory.create(club=club, application=application)
    return application


def _submit_direct(club: Club) -> Check:
    application = _application(club)
    return lambda: can_submit_direct(application, club=club.public_code)


def _application_grant(club: Club) -> Check:
    application = _application(club)
    return lambda: club_grants_application(application, club.pk)


def _direct_authority(club: Club) -> Check:
    application = _application(club)

    def check() -> bool:
        try:
            with transaction.atomic():
                hold_direct_authority(application, club_id=club.pk)
        except MatchPermissionDenied:
            return False
        return True

    return check


def _may_name_its_club(club: Club) -> Check:
    match = MatchFactory.create(
        direct=True, club=club, submitted_by_application=_application(club)
    )
    return lambda: Match.objects.filter(may_name_its_club_q(), pk=match.pk).exists()


def _resolve_submission(club: Club) -> Check:
    players = [PlayerFactory.create(account=UserFactory.create()) for _ in range(2)]
    submission = MatchSubmissionIn.model_validate(
        {
            "external_id": "made-up-1",
            "match_type": "league",
            "played_on": "2026-06-01",
            "format": "singles",
            "team_a": [{"code": players[0].public_code}],
            "team_b": [{"code": players[1].public_code}],
            "games": [{"team_a": 11, "team_b": 7}],
            "club": club.public_code,
        }
    )

    def check() -> bool:
        try:
            resolved = resolve_submission(submission)
        except MatchValidationError as error:
            return [issue.code for issue in error.issues] != ["unknown_club"]
        return resolved.club == club

    return check


def _name_on_request_api(club: Club) -> Check:
    organizer = OrganizerFactory.create()
    account = _organizer_admin(organizer)
    path = f"/api/v1/organizer/organizers/{organizer.public_code}/verification-request"

    def check() -> bool:
        response = _send(
            account, "post", path, request_form_body(clubs=[club.public_code])
        )
        if response.status_code == 422:
            return False
        assert response.status_code in {201, 202}, response.content
        self_service.withdraw_verification_request(organizer.pk, actor=account)
        return True

    return check


def _name_on_request_service(club: Club) -> Check:
    organizer = OrganizerFactory.create()
    account = _organizer_admin(organizer)

    def check() -> bool:
        try:
            self_service.request_verification(
                organizer.pk,
                actor=account,
                form=request_form(club_codes=(club.public_code,)),
            )
        except self_service.UnknownClub:
            return False
        self_service.withdraw_verification_request(organizer.pk, actor=account)
        return True

    return check


def _request_form(club: Club) -> Check:
    organizer = OrganizerFactory.create()
    account = _organizer_admin(organizer)
    verification_request(organizer, clubs=[club])
    path = f"/api/v1/organizer/organizers/{organizer.public_code}/verification-request"
    return lambda: (
        club.public_code in _send(account, "get", path).json()["form"]["clubs"]
    )


def _request_evidence(club: Club) -> Check:
    request = verification_request(OrganizerFactory.create(), clubs=[club])
    return lambda: (
        granted_club_codes(request) == {club.public_code}
        and evidence_level_met(request) is not None
    )


def _partner_clubs(club: Club) -> Check:
    application = _application(club)
    return lambda: clubs_for_application(application).exists()


def _organizer_club_grants(club: Club) -> Check:
    organizer = OrganizerFactory.create()
    account = _organizer_admin(organizer)
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    path = f"/api/v1/organizer/organizers/{organizer.public_code}/club-grants"
    return lambda: (
        [grant["club"] for grant in _send(account, "get", path).json()]
        == [club.public_code]
    )


def _picture_on_the_page(club: Club) -> Check:
    upload(club)
    account = UserFactory.create()

    def check() -> bool:
        response = _send(account, "get", f"{BASE}/{club.public_code}")
        return response.json().get("picture") is not None

    return check


def _picture_route(club: Club) -> Check:
    upload(club)
    account = UserFactory.create()
    path = f"{BASE}/{club.public_code}/picture/{club.picture_version}/512"
    return lambda: _send(account, "get", path).status_code == 200


def _report_picture_api(club: Club) -> Check:
    upload(club)
    path = f"{BASE}/{club.public_code}/picture/reports"

    def check() -> bool:
        # A new reporter each time: an Account has one open report.
        reporter = PlayerFactory.create().account
        response = _send(reporter, "post", path, {"reason": "other"})
        assert response.status_code in {201, 404}, response.content
        return bool(response.status_code == 201)

    return check


def _report_picture_service(club: Club) -> Check:
    """The rule under the lock, for a take down after the API's read."""
    upload(club)

    def check() -> bool:
        try:
            picture_report(club)
        except ClubPictureReportRefused:
            return False
        return True

    return check


def _member_list(club: Club) -> Check:
    _home_player(club)
    account = UserFactory.create()
    path = f"{BASE}/{club.public_code}/members"
    return lambda: _send(account, "get", path).status_code == 200


def _own_clubs(club: Club) -> Check:
    player = _home_player(club)
    return lambda: _send(player.account, "get", "/api/v1/me/clubs").json() != []


def _join(club: Club) -> Check:
    path = f"{BASE}/{club.public_code}/membership"

    def check() -> bool:
        # A new player each time, so a repeat never decides the answer.
        response = _send(PlayerFactory.create().account, "put", path)
        assert response.status_code in {200, 404}, response.content
        return bool(response.status_code == 200)

    return check


READS = {
    "get_club": _get_club,
    "list_club_events": _list_club_events,
    "another player's profile": _profile_of_another,
    "own profile": _own_profile,
    "home club choice": _choose_home_club,
    "home club choice under the lock": _choose_home_club_service,
    "new Event through the API": _name_on_event_api,
    "new Event through the model": _name_on_event_model,
    "match on an Event that names it": _match_on_existing_event,
    "direct submission": _submit_direct,
    "application grant": _application_grant,
    "direct authority under the lock": _direct_authority,
    "stored direct match": _may_name_its_club,
    "submission format": _resolve_submission,
    "verification request through the API": _name_on_request_api,
    "verification request under the lock": _name_on_request_service,
    "verification request form": _request_form,
    "verification evidence": _request_evidence,
    "partner clubs": _partner_clubs,
    "organizer club grants": _organizer_club_grants,
    "picture on the page": _picture_on_the_page,
    "picture route": _picture_route,
    "picture report through the API": _report_picture_api,
    "picture report under the lock": _report_picture_service,
    "member list": _member_list,
    "own clubs": _own_clubs,
    "joining": _join,
}


@pytest.mark.usefixtures("club_pictures_on", "club_members_on")
@pytest.mark.parametrize("read", READS.values(), ids=READS.keys())
def test_a_take_down_hides_the_club_and_a_put_back_shows_it_again(
    read: Callable[[Club], Check], club: Club
) -> None:
    check = read(club)

    assert check() is True
    _take_down(club)
    assert check() is False
    _put_back(club)
    assert check() is True


# The rule itself


def test_shown_clubs_leaves_out_only_the_taken_down(club: Club) -> None:
    other = ClubFactory.create()
    _take_down(other)

    assert list(shown_clubs()) == [club]


def test_an_admin_still_reads_a_taken_down_club_once(club: Club) -> None:
    account = UserFactory.create()
    ClubRoleFactory.create(club=club, account=account)
    ClubRoleFactory.create(club=club)
    ClubRoleFactory.create(club=ClubFactory.create(), account=account)
    _take_down(club)

    def codes(found: "QuerySet[Club]") -> list[str]:
        return [row.public_code for row in found.filter(pk=club.pk)]

    assert codes(clubs_readable_by(account)) == [club.public_code]
    assert codes(clubs_readable_by(UserFactory.create())) == []


def test_hold_shown_club(club: Club) -> None:
    assert hold_shown_club(club.pk) is True
    assert hold_shown_club(club.pk + 1000) is False
    _take_down(club)
    assert hold_shown_club(club.pk) is False


@pytest.mark.parametrize("path", ["", "/events"])
def test_a_taken_down_club_answers_like_an_unknown_one(club: Club, path: str) -> None:
    account = UserFactory.create()
    _take_down(club)
    unknown = PublicCodePath(CodeType.CLUB).example

    taken_down = _send(account, "get", f"{BASE}/{club.public_code}{path}")
    missing = _send(account, "get", f"{BASE}/{unknown}{path}")

    assert taken_down.status_code == missing.status_code == 404
    assert taken_down.json() == missing.json()


# The Club's own admins


def test_an_admin_sees_that_the_club_is_taken_down(club: Club) -> None:
    event, _ = _granted_event(club)
    admin = _admin_of(club)
    path = f"{BASE}/{club.public_code}"
    assert _send(admin, "get", path).json()["taken_down"] is False

    _take_down(club)

    assert _send(admin, "get", path).json() == {
        "club": club.public_code,
        "name": club.name,
        "city": club.city,
        "region": club.region,
        "taken_down": True,
        "picture": None,
        # Club members are off in tests.
        "member_count": None,
        "is_member": False,
    }
    (listed,) = _send(admin, "get", BASE).json()
    assert listed["club"] == club.public_code
    assert listed["taken_down"] is True
    events = _send(admin, "get", f"{path}/events").json()
    assert [item["code"] for item in events["items"]] == [event.public_code]


def _update(club: Club) -> tuple[str, str, object]:
    return "patch", "", {"city": "Made-up City"}


def _empty_update(club: Club) -> tuple[str, str, object]:
    return "patch", "", {}


def _invite(club: Club) -> tuple[str, str, object]:
    return "post", "/invites", {"email": "made-up@example.com"}


def _grant_organizer(club: Club) -> tuple[str, str, object]:
    return (
        "post",
        "/organizer-grants",
        {"organizer": OrganizerFactory.create().public_code},
    )


def _grant_application(club: Club) -> tuple[str, str, object]:
    return (
        "post",
        "/application-grants",
        {"application": direct_application().client_id},
    )


@pytest.fixture
def _stepped_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two-factor step is tested elsewhere."""
    monkeypatch.setattr("apps.clubs.club_api.require_step_up", lambda request: None)
    monkeypatch.setattr("apps.partners.club_api.require_step_up", lambda request: None)


CHANGES = [_update, _empty_update, _invite, _grant_organizer, _grant_application]


@pytest.mark.usefixtures("_stepped_up")
@pytest.mark.parametrize("change", CHANGES)
def test_an_admin_cannot_change_a_taken_down_club(
    change: Callable[[Club], tuple[str, str, object]], club: Club
) -> None:
    admin = _admin_of(club)
    method, path, body = change(club)
    _take_down(club)
    events = AuditEvent.objects.count()

    response = _send(admin, method, f"{BASE}/{club.public_code}{path}", body)

    assert response.status_code == 409, response.content
    assert response.json() == {
        "code": "club_taken_down",
        "message": CLUB_TAKEN_DOWN_MESSAGE,
        "errors": [],
    }
    assert AuditEvent.objects.count() == events
    assert not ClubInvite.objects.exists()
    assert not ClubOrganizerGrant.objects.exists()
    assert not ClubApplicationGrant.objects.exists()

    _put_back(club)
    response = _send(admin, method, f"{BASE}/{club.public_code}{path}", body)
    assert response.status_code in {200, 201, 202}, response.content


@pytest.mark.usefixtures("_stepped_up")
@pytest.mark.parametrize("change", CHANGES)
def test_an_account_that_is_no_admin_learns_nothing(
    change: Callable[[Club], tuple[str, str, object]], club: Club
) -> None:
    outsider = _admin_of(ClubFactory.create())
    method, path, body = change(club)
    _take_down(club)

    response = _send(outsider, method, f"{BASE}/{club.public_code}{path}", body)

    assert response.status_code == 404


@pytest.mark.usefixtures("_stepped_up")
def test_an_admin_still_reads_and_removes_admins_and_grants(club: Club) -> None:
    admin, other = _admin_of(club), _admin_of(club)
    organizer = OrganizerFactory.create()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    application = _application(club)
    _take_down(club)
    path = f"{BASE}/{club.public_code}"

    for part, count in (
        ("admins", 2),
        ("organizer-grants", 1),
        ("application-grants", 1),
    ):
        response = _send(admin, "get", f"{path}/{part}")
        assert response.status_code == 200
        assert len(response.json()) == count
    for part in (
        f"admins/{other.player.public_code}",
        f"organizer-grants/{organizer.public_code}",
        f"application-grants/{application.client_id}",
    ):
        assert _send(admin, "delete", f"{path}/{part}").status_code == 204
    assert ClubRole.objects.filter(club=club).count() == 1


def test_an_admin_still_sees_and_removes_the_picture(
    club: Club, club_pictures_on: InMemoryStorage
) -> None:
    upload(club)
    admin = _admin_of(club)
    path = f"{BASE}/{club.public_code}"
    _take_down(club)

    picture = _send(admin, "get", path).json()["picture"]

    assert picture is not None
    assert _send(admin, "get", picture["large"]).status_code == 200
    # Still stored, for a put back.
    assert stored_names(club_pictures_on) == picture_objects(club)
    assert _send(admin, "delete", f"{path}/picture").status_code == 204
    assert _send(admin, "get", path).json()["picture"] is None


def test_an_invite_waits_for_the_put_back(club: Club) -> None:
    sender = _admin_of(club)
    invitee = UserFactory.create()
    verify_login_address(invitee)
    PlayerFactory.create(account=invitee)
    key = "made-up-invite-key"
    invite = ClubInviteFactory.create(
        club=club,
        email=invitee.email,
        invited_by=sender,
        key_hash=hash_invite_key(key),
        expires_at=timezone.now() + timedelta(days=1),
    )
    _take_down(club)

    refused = _send(invitee, "post", f"{BASE}/invites/accept", {"key": key})

    assert refused.status_code == 404
    assert ClubInvite.objects.filter(pk=invite.pk).exists()
    assert not ClubRole.objects.filter(club=club, account=invitee).exists()

    _put_back(club)
    accepted = _send(invitee, "post", f"{BASE}/invites/accept", {"key": key})
    assert accepted.status_code == 200


def test_a_player_can_replace_or_clear_a_taken_down_home_club(club: Club) -> None:
    player = _home_player(club)
    _take_down(club)
    player.refresh_from_db()
    assert player.home_club_id == club.pk

    response = _send(
        player.account, "patch", "/api/v1/me/player", {"city": "Made-up City"}
    )
    assert response.status_code == 200
    player.refresh_from_db()
    assert player.home_club_id == club.pk

    response = _send(player.account, "patch", "/api/v1/me/player", {"home_club": None})
    assert response.status_code == 200
    player.refresh_from_db()
    assert player.home_club_id is None


def test_a_removed_club_keeps_its_place_on_an_updated_request(club: Club) -> None:
    """The form cannot list a taken-down Club, so an update keeps its
    stored code, as it does a deleted Club's (#470)."""
    other = ClubFactory.create()
    _take_down(club)

    kept = self_service._keep_removed_clubs(
        [club.public_code, other.public_code], [other.public_code]
    )

    assert kept == [club.public_code, other.public_code]


# What keeps naming it


def test_records_and_the_export_keep_naming_the_club(club: Club) -> None:
    event, organizer_account = _granted_event(club)
    player = _home_player(club)
    ClubRoleFactory.create(club=club, account=player.account)
    match = MatchFactory.create(club=club, event=event)
    reader = match.participants.earliest("pk").player.account
    path = f"/api/v1/matches/{match.public_code}"
    before = _send(reader, "get", path).json()
    row = Match.objects.filter(pk=match.pk).values().get()
    export = build_export(player.account).model_dump(mode="json")

    _take_down(club)

    after = _send(reader, "get", path).json()
    assert after["club"] == before["club"]
    assert after["club"]["name"] == club.name
    assert Match.objects.filter(pk=match.pk).values().get() == row
    listed = _send(organizer_account, "get", "/api/v1/organizer/events").json()
    assert [item["club"] for item in listed["items"]] == [club.public_code]
    exported = build_export(player.account).model_dump(mode="json")
    assert exported["profile"]["home_club"] == {
        "code": club.public_code,
        "name": club.name,
    }
    assert exported["profile"] == export["profile"]
    assert exported["club_roles"] == export["club_roles"] != []


# Every use of the tables outside the rule

_USE = re.compile(
    r"(Club|ClubOrganizerGrant|ClubApplicationGrant)"
    r"\.(objects|_base_manager|_default_manager|_meta\.db_table)\b"
)
# File to how many times it uses one of the three tables. A new use has to
# ask first whether a taken-down Club belongs in it: read Clubs through
# ``apps.clubs.visibility``, and a grant with ``shown_club_q("club__")``,
# unless it is for the Club's own admins, a stored record, or staff.
KNOWN_USES: dict[str, int] = {
    # An admin's own Clubs, and a lookup before an admin check.
    "apps/clubs/club_api.py": 3,
    "apps/partners/club_api.py": 1,
    # The lock a moderator's action, a report, and an admin's change take.
    "apps/clubs/club_moderation.py": 1,
    "apps/clubs/club_reports.py": 1,
    "apps/clubs/club_self_service.py": 5,
    # An upload's check before its lock, a moderator's removal, and a report,
    # which then asks ``clubs_readable_by``.
    "apps/clubs/club_pictures.py": 2,
    "apps/clubs/club_picture_reports.py": 1,
    # The sweep must keep a taken-down Club's picture.
    "apps/players/pictures.py": 1,
    # The player's own Clubs, with ``shown_club_q``, and the locks a Club's
    # delete and ``prepare_club_members`` take.
    "apps/players/memberships.py": 3,
    # The row a notice of a moved grant is about.
    "apps/clubs/models.py": 1,
    "apps/partners/models.py": 1,
    # With ``shown_club_q``, or its condition in SQL.
    "apps/clubs/self_service.py": 2,
    "apps/clubs/verification_requests.py": 1,
    "apps/events/models.py": 1,
    "apps/matches/permissions.py": 4,
    # One read for partners, with it; the rest are the Club's admins'.
    "apps/partners/club_grants.py": 4,
    # The Events of a Club the caller may read, by grant.
    "apps/events/club_api.py": 1,
    # The rule itself.
    "apps/clubs/visibility.py": 3,
    # The local partner sandbox's own data.
    "apps/sandbox/seed.py": 4,
}


def test_every_use_of_the_club_tables_is_known() -> None:
    found: dict[str, int] = {}
    for folder in ("apps", "config"):
        for path in sorted((REPO / folder).rglob("*.py")):
            if {"tests", "migrations"} & set(path.parts):
                continue
            uses = len(_USE.findall(path.read_text()))
            if uses:
                found[path.relative_to(REPO).as_posix()] = uses

    assert found == KNOWN_USES
