"""An admin member closes an Organizer that is not in use (#889, ADR 0054
as amended).

``close_organizer`` marks the row closed and keeps it. In the same
transaction it erases the name and the free text of past verification
requests, and deletes every membership, invite, and grant. An Organizer
that is verified, has an open request or an Event, or owns a Partner
Application is refused with its own 409 code, and nothing is written.

``close_organizer`` (``POST .../{code}/close``) needs MFA, then a recent
two-factor step, before any lookup, and answers 204, 409, or one 404.
Races are in ``test_close_organizer_races.py``. Made-up data only.
"""

import json
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.test import Client, override_settings
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.emails import SECURITY_NOTICE
from apps.clubs.models import (
    REMOVED_ORGANIZER_NAME,
    ClubOrganizerGrant,
    MemberRole,
    Organizer,
    OrganizerInvite,
    OrganizerMember,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.self_service import (
    Conflict,
    NotFound,
    close_organizer,
    create_organizer,
    withdraw_verification_request,
)
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerInviteFactory,
    OrganizerMemberFactory,
    verification_request,
    verify,
)
from apps.emails.models import QueuedEmail
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchStatus
from apps.matches.tests.factories import MatchFactory, void_for_test
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.auth import MFA_REQUIRED_MESSAGE, STEP_UP_MESSAGE

pytestmark = pytest.mark.django_db

NAME = "Made-up Riverside Ladder"
NOTE = "Made-up note about the weekly ladder."
PLATFORM = "Made-up Bracket App"
WEBSITE = "https://example.com/made-up-ladder"
QUESTION = "Made-up question: please add the made-up ladder's listing."
BASE = "/api/v1/organizer/organizers"
UNKNOWN = PublicCodePath(CodeType.ORGANIZER).example
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
NO_MFA = {"code": "mfa_required", "message": MFA_REQUIRED_MESSAGE, "errors": []}
STEP_UP = {
    "code": "reauthentication_required",
    "message": STEP_UP_MESSAGE,
    "errors": [],
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _account(*, mfa: bool = True) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _admin_of(organizer: Organizer, *, mfa: bool = True, **fields: Any) -> User:
    account = _account(mfa=mfa)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=mfa, **fields
    )
    return account


def _organizer() -> Organizer:
    organizer: Organizer = OrganizerFactory.create(name=NAME)
    return organizer


def _client(account: User, *, old_step: bool = False) -> Client:
    client = Client()
    client.force_login(account)
    if old_step:
        session = client.session
        records = session[AUTHENTICATION_METHODS_SESSION_KEY]
        for record in records:
            record["at"] = record["at"] - 3600
        session[AUTHENTICATION_METHODS_SESSION_KEY] = records
        session.save()
    return client


def _post(client: Client, code: str) -> Any:
    return client.post(f"{BASE}/{code}/close")


def _state(organizer: Organizer) -> dict[str, Any]:
    """Every row a close writes or deletes, and the count of events."""
    return {
        "organizer": Organizer.objects.values().get(pk=organizer.pk),
        "requests": list(organizer.verification_requests.order_by("pk").values()),
        "members": list(organizer.members.order_by("pk").values()),
        "invites": list(organizer.invites.order_by("pk").values()),
        "club_grants": list(organizer.club_grants.order_by("pk").values()),
        "application_grants": list(
            organizer.application_grants.order_by("pk").values()
        ),
        "events": AuditEvent.objects.count(),
        "emails": QueuedEmail.objects.count(),
    }


# What a close does


def test_the_only_admin_closes_an_organizer_that_never_asked() -> None:
    organizer = _organizer()
    admin = _admin_of(organizer)

    close_organizer(organizer.pk, actor=admin)

    organizer.refresh_from_db()
    assert organizer.closed_at is not None
    assert organizer.name == REMOVED_ORGANIZER_NAME
    assert not OrganizerMember.objects.filter(organizer=organizer).exists()


def test_a_close_erases_the_free_text_of_past_requests() -> None:
    request = verification_request(
        _organizer(), website=WEBSITE, note=NOTE, platform_name=PLATFORM, grant=False
    )
    OrganizerVerificationQuestion.objects.create(request=request, note=QUESTION)
    organizer = request.organizer
    admin = _admin_of(organizer)
    withdraw_verification_request(organizer.pk, actor=admin)

    close_organizer(organizer.pk, actor=admin)

    organizer.refresh_from_db()
    assert organizer.is_closed
    [stored] = OrganizerVerificationRequest.objects.filter(organizer=organizer)
    assert (stored.website, stored.note, stored.platform_name) == ("", "", "")
    assert stored.event_links == []
    assert stored.questions.get().note == ""


def test_an_organizer_unverified_again_can_be_closed() -> None:
    organizer = _organizer()
    verify(organizer)
    unverify_organizer(
        organizer, actor=UserFactory.create(is_staff=True, is_superuser=True)
    )

    close_organizer(organizer.pk, actor=_admin_of(organizer))

    organizer.refresh_from_db()
    assert organizer.is_closed


def test_a_close_leaves_no_member_invite_or_grant_and_touches_no_other() -> None:
    organizer = _organizer()
    admin, other_admin = _admin_of(organizer), _admin_of(organizer)
    OrganizerMemberFactory.create(organizer=organizer)
    OrganizerInviteFactory.create(organizer=organizer, invited_by=admin)
    OrganizerInviteFactory.create(
        organizer=organizer,
        invited_by=admin,
        expires_at=timezone.now() - timedelta(days=1),
    )
    grant = OrganizerApplicationGrantFactory.create(organizer=organizer)
    club_grant = ClubOrganizerGrantFactory.create(organizer=organizer)
    kept = _organizer()
    OrganizerMemberFactory.create(organizer=kept, account=other_admin)
    OrganizerInviteFactory.create(organizer=kept, invited_by=admin)
    OrganizerApplicationGrantFactory.create(
        organizer=kept, application=grant.application
    )
    ClubOrganizerGrantFactory.create(organizer=kept, club=club_grant.club)

    close_organizer(organizer.pk, actor=admin)

    for model in (
        OrganizerMember,
        OrganizerInvite,
        OrganizerApplicationGrant,
        ClubOrganizerGrant,
    ):
        assert [row.organizer_id for row in model._default_manager.all()] == [kept.pk]
    kept.refresh_from_db()
    assert (kept.name, kept.closed_at) == (NAME, None)
    assert PartnerApplication.objects.filter(pk=grant.application_id).exists()


def test_a_close_records_one_close_and_one_removal_for_each_row() -> None:
    organizer = _organizer()
    admin = _admin_of(organizer)
    members = [
        organizer.members.get(),
        OrganizerMemberFactory.create(organizer=organizer),
    ]
    grant = OrganizerApplicationGrantFactory.create(organizer=organizer)
    club_grant = ClubOrganizerGrantFactory.create(organizer=organizer)

    close_organizer(organizer.pk, actor=admin)

    organizer.refresh_from_db()
    assert organizer.closed_at is not None
    events = list(AuditEvent.objects.order_by("pk"))
    assert sorted((event.action, event.target_object_id) for event in events) == sorted(
        [
            (AuditAction.ORGANIZER_CLOSE, str(organizer.pk)),
            (AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE, str(grant.pk)),
            (AuditAction.CLUB_ORGANIZER_GRANT_REMOVE, str(club_grant.pk)),
            *((AuditAction.ORGANIZER_MEMBER_REMOVE, str(m.pk)) for m in members),
        ]
    )
    assert {event.actor_user_id for event in events} == {admin.pk}
    [close] = [e for e in events if e.action == AuditAction.ORGANIZER_CLOSE]
    assert close.before == {"closed_at": None}
    assert close.after is not None
    assert set(close.after) == {"closed_at", "fields"}
    assert close.after["closed_at"] is not None
    assert close.after["fields"] == ["name"]
    text = json.dumps([[e.before, e.after, e.reason] for e in events])
    assert NAME not in text


# Who is told


def _committed_close(capture: Any, organizer: Organizer, actor: User) -> None:
    """Close, then run the commit's callbacks, so each email stays queued
    (one queued in a captured callback would be sent and deleted)."""
    with capture(execute=False) as callbacks:
        close_organizer(organizer.pk, actor=actor)
    assert not QueuedEmail.objects.exists()
    for callback in callbacks:
        callback()


def test_each_other_active_admin_gets_one_email_about_the_close(
    django_capture_on_commit_callbacks: Any,
) -> None:
    organizer = _organizer()
    admin, other, held = (
        _admin_of(organizer),
        _admin_of(organizer),
        _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=1)),
    )
    inactive = _admin_of(organizer)
    User.objects.filter(pk=inactive.pk).update(is_active=False)
    OrganizerMemberFactory.create(organizer=organizer)
    OrganizerApplicationGrantFactory.create(organizer=organizer)

    _committed_close(django_capture_on_commit_callbacks, organizer, admin)

    emails = list(QueuedEmail.objects.all())
    assert sorted(email.to for email in emails) == sorted([other.email, held.email])
    for email in emails:
        assert email.template == SECURITY_NOTICE
        assert f"Organizer {organizer.public_code} was closed" in email.body
        assert NAME not in email.subject + email.body + email.html


def test_the_admins_of_a_club_whose_grant_went_are_told(
    django_capture_on_commit_callbacks: Any,
) -> None:
    organizer = _organizer()
    admin = _admin_of(organizer)
    grant = ClubOrganizerGrantFactory.create(organizer=organizer)
    club_admin = _account()
    ClubRoleFactory.create(club=grant.club, account=club_admin)

    _committed_close(django_capture_on_commit_callbacks, organizer, admin)

    [email] = QueuedEmail.objects.all()
    assert email.to == club_admin.email
    assert f"Club {grant.club.public_code} no longer allows" in email.body


# What refuses a close


def _verified(organizer: Organizer) -> None:
    verify(organizer)


def _open_request(organizer: Organizer) -> None:
    verification_request(organizer)


def _event(organizer: Organizer) -> None:
    EventFactory.create(organizer=organizer)


def _voided_match(organizer: Organizer) -> None:
    match: Match = MatchFactory.create(event=EventFactory.create(organizer=organizer))
    void_for_test(match)
    match.refresh_from_db()
    assert match.status == MatchStatus.VOIDED


def _application(organizer: Organizer) -> None:
    PartnerApplicationFactory.create(organizer=organizer)


def _revoked_application(organizer: Organizer) -> None:
    application = PartnerApplicationFactory.create(organizer=organizer)
    PartnerApplication.objects.filter(pk=application.pk).update(
        revoked_at=timezone.now()
    )


REFUSALS = [
    (_verified, "already_verified"),
    (_open_request, "request_open"),
    (_event, "organizer_has_events"),
    (_voided_match, "organizer_has_events"),
    (_application, "organizer_owns_application"),
    (_revoked_application, "organizer_owns_application"),
]


@pytest.mark.parametrize(("in_use", "code"), REFUSALS)
def test_an_organizer_in_use_is_refused_and_nothing_is_written(
    in_use: Callable[[Organizer], None],
    code: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    organizer = _organizer()
    admin, _other = _admin_of(organizer), _admin_of(organizer)
    OrganizerInviteFactory.create(organizer=organizer, invited_by=admin)
    OrganizerApplicationGrantFactory.create(organizer=organizer)
    ClubOrganizerGrantFactory.create(organizer=organizer)
    in_use(organizer)
    before = _state(organizer)

    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(Conflict) as caught,
    ):
        close_organizer(organizer.pk, actor=admin)

    assert caught.value.code == code
    assert _state(organizer) == before


def test_the_refusals_are_checked_in_order() -> None:
    organizer = _organizer()
    admin = _admin_of(organizer)
    _application(organizer)
    codes = []
    for in_use in (None, _event, _open_request, _verified):
        if in_use is not None:
            in_use(organizer)
        with pytest.raises(Conflict) as caught:
            close_organizer(organizer.pk, actor=admin)
        codes.append(str(caught.value.code))

    assert codes == [
        "organizer_owns_application",
        "organizer_has_events",
        "request_open",
        "already_verified",
    ]


def test_the_service_refuses_everyone_but_an_admin_in_force() -> None:
    organizer = _organizer()
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    held = _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=1))
    no_mfa = _admin_of(organizer, mfa=False)
    inactive = _admin_of(organizer)
    User.objects.filter(pk=inactive.pk).update(is_active=False)
    elsewhere = _admin_of(_organizer())
    before = _state(organizer)

    for actor in (_account(), manager, held, no_mfa, inactive, elsewhere, User()):
        with pytest.raises(NotFound):
            close_organizer(organizer.pk, actor=actor)

    assert _state(organizer) == before


# Afterwards


@override_settings(ORGANIZER_CREATE_LIMIT_PER_ACCOUNT=1)
def test_a_close_frees_a_place_under_the_create_limit() -> None:
    admin = _account()
    organizer = create_organizer(actor=admin, name=NAME)
    with pytest.raises(Conflict):
        create_organizer(actor=admin, name=NAME)

    close_organizer(organizer.pk, actor=admin)

    assert create_organizer(actor=admin, name=NAME).pk != organizer.pk


def test_the_account_that_closed_an_organizer_can_be_deleted() -> None:
    organizer = _organizer()
    admin = _admin_of(organizer)
    close_organizer(organizer.pk, actor=admin)

    delete_account(admin, actor=admin)

    admin.refresh_from_db()
    assert not admin.is_active
    organizer.refresh_from_db()
    assert organizer.is_closed
    assert organizer.name == REMOVED_ORGANIZER_NAME


# The operation


def test_an_admin_closes_and_every_member_operation_is_then_404() -> None:
    organizer = _organizer()
    admin, manager = _admin_of(organizer), _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    code = organizer.public_code
    client, manager_client = _client(admin), _client(manager)

    response = _post(client, code)

    assert response.status_code == 204
    assert response.content == b""
    for signed_in in (client, manager_client):
        assert signed_in.get(BASE).json() == []
    path = f"{BASE}/{code}"
    member = f"{path}/members/{manager.player.public_code}"
    invite = {"email": "made.up@example.com", "role": "admin"}
    for method, target, body in (
        ("post", f"{path}/close", None),
        ("patch", path, {"name": NAME}),
        ("put", f"{path}/listing", {"listed": False}),
        ("post", f"{path}/invites", invite),
        ("get", f"{path}/members", None),
        ("patch", member, {"role": "admin"}),
        ("delete", member, None),
        ("get", f"{path}/verification-request", None),
        ("delete", f"{path}/verification-request", None),
        ("get", f"{path}/club-grants", None),
    ):
        kwargs: dict[str, Any] = {}
        if body is not None:
            kwargs = {"data": json.dumps(body), "content_type": "application/json"}
        again = getattr(client, method)(target, **kwargs)
        assert (again.status_code, again.json()) == (404, NOT_FOUND), (method, target)


@pytest.mark.parametrize(("in_use", "code"), REFUSALS)
def test_an_organizer_in_use_is_a_409_with_its_own_code(
    in_use: Callable[[Organizer], None], code: str
) -> None:
    organizer = _organizer()
    admin = _admin_of(organizer)
    in_use(organizer)

    response = _post(_client(admin), organizer.public_code)

    assert response.status_code == 409
    assert response.json()["code"] == code
    assert NAME not in response.content.decode()
    organizer.refresh_from_db()
    assert not organizer.is_closed


def test_every_refused_actor_gets_one_404() -> None:
    organizer = _organizer()
    code = organizer.public_code
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)
    held = _admin_of(organizer, hold_ends_at=timezone.now() + timedelta(hours=1))
    elsewhere = _admin_of(_organizer())

    for actor, target in (
        (_account(), code),
        (manager, code),
        (held, code),
        (elsewhere, code),
        (elsewhere, UNKNOWN),
    ):
        response = _post(_client(actor), target)
        assert (response.status_code, response.json()) == (404, NOT_FOUND)

    organizer.refresh_from_db()
    assert not organizer.is_closed


def test_no_mfa_then_an_old_step_are_refused_before_any_lookup() -> None:
    organizer = _organizer()
    no_mfa = _admin_of(organizer, mfa=False)
    admin = _admin_of(organizer)

    for code in (organizer.public_code, UNKNOWN):
        without = _post(_client(no_mfa), code)
        assert (without.status_code, without.json()) == (403, NO_MFA)
        old = _post(_client(admin, old_step=True), code)
        assert (old.status_code, old.json()) == (403, STEP_UP)

    organizer.refresh_from_db()
    assert not organizer.is_closed


def test_the_operation_is_documented_with_its_codes() -> None:
    from config.api import api

    path = api.get_openapi_schema()["paths"][f"{BASE}/{{code}}/close"]

    assert path["post"]["operationId"] == "close_organizer"
    responses = {int(status): r for status, r in path["post"]["responses"].items()}
    assert set(responses) >= {204, 401, 403, 404, 409, 429}
    assert responses[409]["x-error-codes"] == [
        "already_verified",
        "request_open",
        "organizer_has_events",
        "organizer_owns_application",
    ]
