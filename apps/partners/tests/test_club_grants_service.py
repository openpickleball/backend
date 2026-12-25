"""Club Application Grants through self-service (#556).

``apps.partners.club_grants``: a Club admin with MFA lists the
applications the Club grants, grants one that has direct authority by its
client_id, and removes a grant. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.core import mail
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club, ClubRole
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory
from apps.matches.permissions import has_direct_authority
from apps.matches.tests.factories import direct_application
from apps.partners import club_grants
from apps.partners.club_grants import ClubApplicationView
from apps.partners.grants import (
    UNKNOWN_APPLICATION_MESSAGE,
    ApplicationStatus,
    Conflict,
    NotFound,
    UnknownApplication,
)
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
)
from config.conflicts import ConflictCode

pytestmark = pytest.mark.django_db

GRANT_ACTIONS = [
    AuditAction.CLUB_APPLICATION_GRANT_ADD,
    AuditAction.CLUB_APPLICATION_GRANT_REMOVE,
]


def _admin(club: Club, *, mfa: bool = True) -> User:
    account: User = UserFactory.create(mfa=mfa)
    ClubRoleFactory.create(club=club, account=account)
    return account


def _write(application: PartnerApplication, **values: Any) -> PartnerApplication:
    for name, value in values.items():
        setattr(application, name, value)
    application.save(update_fields=list(values))
    return application


def _suspended() -> PartnerApplication:
    return _write(direct_application(), suspended_at=timezone.now())


def _revoked() -> PartnerApplication:
    return _write(
        direct_application(),
        revoked_at=timezone.now(),
        approved_at=None,
        approved_by=None,
        scope_set=ScopeSet.NONE,
    )


def _withdrawn() -> PartnerApplication:
    return _write(
        direct_application(), direct_approved_at=None, direct_approved_by=None
    )


def _inactive(account: User) -> User:
    account.is_active = False
    account.save(update_fields=["is_active"])
    return account


def _former(account: User) -> User:
    ClubRole.objects.filter(account=account).delete()
    return account


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create()
    return made


@pytest.fixture
def admin(club: Club) -> User:
    return _admin(club)


# Who may act: everyone else gets one answer.

OUTSIDERS: dict[str, Callable[[Club], User]] = {
    "non_admin": lambda club: UserFactory.create(mfa=True),
    "no_mfa": lambda club: _admin(club, mfa=False),
    "inactive": lambda club: _inactive(_admin(club)),
    "former_admin": lambda club: _former(_admin(club)),
    "another_clubs_admin": lambda club: _admin(ClubFactory.create()),
}


@pytest.mark.parametrize("build", OUTSIDERS.values(), ids=OUTSIDERS)
def test_only_a_current_admin_with_mfa_lists_grants_and_removes(
    club: Club, build: Callable[[Club], User]
) -> None:
    granted = ClubApplicationGrantFactory.create(
        club=club, application=direct_application()
    )
    application = direct_application()
    actor = build(club)

    with pytest.raises(NotFound):
        club_grants.list_club_applications(club.pk, actor=actor)
    with pytest.raises(NotFound):
        club_grants.grant_club_application(club.pk, application.client_id, actor=actor)
    with pytest.raises(NotFound):
        club_grants.remove_club_grant(
            club.pk, granted.application.client_id, actor=actor
        )

    assert list(ClubApplicationGrant.objects.all()) == [granted]
    assert not AuditEvent.objects.filter(action__in=GRANT_ACTIONS).exists()


def test_an_unknown_club_is_not_found(admin: User) -> None:
    with pytest.raises(NotFound):
        club_grants.list_club_applications(0, actor=admin)
    with pytest.raises(NotFound):
        club_grants.grant_club_application(
            0, direct_application().client_id, actor=admin
        )


# Granting.


def test_an_admin_grants_and_the_other_admins_hear_of_it(
    club: Club, admin: User, django_capture_on_commit_callbacks: Any
) -> None:
    other = _admin(club)
    application = direct_application()

    with django_capture_on_commit_callbacks(execute=True):
        view = club_grants.grant_club_application(
            club.pk, application.client_id, actor=admin
        )

    grant = ClubApplicationGrant.objects.get()
    assert (grant.club, grant.application) == (club, application)
    assert view == ClubApplicationView(
        application=application.client_id,
        name=application.name,
        status=ApplicationStatus.ACTIVE,
        granted_at=grant.created_at,
    )
    event = AuditEvent.objects.get(action=AuditAction.CLUB_APPLICATION_GRANT_ADD)
    assert event.actor_user == admin
    assert event.after == {
        "club": club.public_code,
        "application": application.client_id,
    }
    assert [message.to for message in mail.outbox] == [[other.email]]


REFUSED: dict[str, Callable[[], str]] = {
    "unknown": lambda: "unknown-client-id",
    "unapproved": lambda: PartnerApplicationFactory.create().client_id,
    "no_direct_approval": lambda: approved_application().client_id,
    "pending_first_direct": lambda: (
        _write(
            approved_application(),
            direct_first_approved_at=timezone.now(),
            direct_first_approved_by=UserFactory.create(),
        ).client_id
    ),
    "withdrawn": lambda: _withdrawn().client_id,
    "read_only": lambda: (
        _write(direct_application(), scope_set=ScopeSet.READ_ONLY).client_id
    ),
    "suspended": lambda: _suspended().client_id,
    "revoked": lambda: _revoked().client_id,
    "sandbox": lambda: _write(direct_application(), is_sandbox=True).client_id,
    "empty": lambda: "",
    "too_long": lambda: "x" * 256,
    "nul": lambda: "bad\x00id",
}


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("build", REFUSED.values(), ids=REFUSED)
def test_every_refused_application_gets_one_fixed_text(
    club: Club, admin: User, build: Callable[[], str], sandbox: bool, settings: Any
) -> None:
    client_id = build()
    settings.OPEN_SANDBOX = sandbox

    with pytest.raises(UnknownApplication) as error:
        club_grants.grant_club_application(club.pk, client_id, actor=admin)

    assert str(error.value) == UNKNOWN_APPLICATION_MESSAGE
    assert not ClubApplicationGrant.objects.exists()
    assert not AuditEvent.objects.filter(action__in=GRANT_ACTIONS).exists()


@pytest.mark.parametrize("suspended", [False, True])
def test_a_repeat_is_a_conflict_and_records_nothing(
    club: Club,
    admin: User,
    suspended: bool,
    django_capture_on_commit_callbacks: Any,
) -> None:
    _admin(club)
    application = _suspended() if suspended else direct_application()
    ClubApplicationGrantFactory.create(club=club, application=application)

    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(Conflict) as error,
    ):
        club_grants.grant_club_application(club.pk, application.client_id, actor=admin)

    assert error.value.code == ConflictCode.ALREADY_GRANTED
    assert str(error.value) == club_grants.ALREADY_GRANTED_MESSAGE
    assert ClubApplicationGrant.objects.count() == 1
    assert not AuditEvent.objects.filter(action__in=GRANT_ACTIONS).exists()
    assert mail.outbox == []


# The list.


def test_the_list_is_by_client_id_with_each_status(club: Club, admin: User) -> None:
    ClubApplicationGrantFactory.create()  # Another Club's.
    grants = {
        status: ClubApplicationGrantFactory.create(
            club=club, application=_write(build(), client_id=client_id)
        )
        for status, client_id, build in (
            (ApplicationStatus.REVOKED, "c-app", _revoked),
            (ApplicationStatus.ACTIVE, "a-app", direct_application),
            (ApplicationStatus.SUSPENDED, "b-app", _suspended),
            (ApplicationStatus.PENDING, "d-app", PartnerApplicationFactory.create),
        )
    }

    views = club_grants.list_club_applications(club.pk, actor=admin)

    assert [view.application for view in views] == ["a-app", "b-app", "c-app", "d-app"]
    for view in views:
        grant = grants[view.status]
        assert view == ClubApplicationView(
            application=grant.application.client_id,
            name=grant.application.name,
            status=view.status,
            granted_at=grant.created_at,
        )


def test_the_list_takes_one_query_for_any_number_of_grants(
    club: Club, admin: User, django_assert_num_queries: Any
) -> None:
    for _ in range(3):
        ClubApplicationGrantFactory.create(club=club)

    # Who is asking, then the grants.
    with django_assert_num_queries(2):
        assert len(club_grants.list_club_applications(club.pk, actor=admin)) == 3


# Removing.


@pytest.mark.parametrize("build", [direct_application, _suspended, _revoked])
def test_an_admin_removes_a_grant_whatever_the_application_may_do(
    club: Club,
    admin: User,
    build: Callable[[], PartnerApplication],
    django_capture_on_commit_callbacks: Any,
) -> None:
    other = _admin(club)
    grant = ClubApplicationGrantFactory.create(club=club, application=build())

    with django_capture_on_commit_callbacks(execute=True):
        club_grants.remove_club_grant(club.pk, grant.application.client_id, actor=admin)

    assert not ClubApplicationGrant.objects.exists()
    event = AuditEvent.objects.get(action=AuditAction.CLUB_APPLICATION_GRANT_REMOVE)
    assert event.actor_user == admin
    assert [message.to for message in mail.outbox] == [[other.email]]


@pytest.mark.parametrize("client_id", ["unknown", "", "x" * 256, "bad\x00id"])
def test_no_such_grant_is_not_found(club: Club, admin: User, client_id: str) -> None:
    with pytest.raises(NotFound):
        club_grants.remove_club_grant(club.pk, client_id, actor=admin)


def test_another_clubs_grant_is_not_found(club: Club, admin: User) -> None:
    grant = ClubApplicationGrantFactory.create()

    with pytest.raises(NotFound):
        club_grants.remove_club_grant(club.pk, grant.application.client_id, actor=admin)

    assert ClubApplicationGrant.objects.filter(pk=grant.pk).exists()


# The grant is the Club's.


def test_it_stays_when_the_admin_who_made_it_deletes_their_account(
    club: Club, admin: User
) -> None:
    application = direct_application()
    club_grants.grant_club_application(club.pk, application.client_id, actor=admin)

    delete_account(admin, actor=admin)

    assert ClubApplicationGrant.objects.filter(
        club=club, application=application
    ).exists()


def test_it_outlives_a_suspension(club: Club, admin: User) -> None:
    application = direct_application()
    club_grants.grant_club_application(club.pk, application.client_id, actor=admin)

    _write(application, suspended_at=timezone.now())

    assert not has_direct_authority(application)
    [view] = club_grants.list_club_applications(club.pk, actor=admin)
    assert view.status == ApplicationStatus.SUSPENDED
