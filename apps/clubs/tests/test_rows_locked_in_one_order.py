"""Changes that lock several Organizers, Club Roles, or invites take them in
id order, so two of them never stop each other (ADR 0186).

Real transactions on two connections: the second change starts once the
first has made a part of its changes, and Postgres reports that it waits.
Made-up data only.
"""

import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.admin.sites import site
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_access
from apps.audit.admin_access import AccessAuditAdminMixin
from apps.audit.models import AuditEvent
from apps.clubs import club_self_service, self_service
from apps.clubs.invites import sweep_expired
from apps.clubs.models import (
    Club,
    ClubInvite,
    ClubRole,
    MemberRole,
    Organizer,
    OrganizerInvite,
    OrganizerMember,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerInviteFactory,
    OrganizerMemberFactory,
    verify_login_address,
)
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.partners.models import OrganizerApplicationGrant
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


class _Second:
    """A change on another connection, and what it raised."""

    def __init__(self, change: Callable[[], object]) -> None:
        self._change = change
        self._raised: list[Exception] = []
        self._thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        try:
            self._change()
        except Exception as error:
            self._raised.append(error)
        finally:
            connection.close()

    def start_and_wait_until_it_waits(self) -> None:
        self._thread.start()
        wait_until_blocked_by_this_connection()

    def finish(self) -> list[Exception]:
        if self._thread.ident is not None:
            self._thread.join(WAIT_SECONDS)
        return self._raised


def _start_around(
    monkeypatch: pytest.MonkeyPatch, module: Any, second: _Second, *, after: bool
) -> None:
    """Start ``second`` just before or after ``module``'s first
    ``delete_access_row``."""
    real = module.delete_access_row
    calls: list[object] = []

    def delete(row: Any, **kwargs: Any) -> None:
        calls.append(row)
        if len(calls) == 1 and not after:
            second.start_and_wait_until_it_waits()
        real(row, **kwargs)
        if len(calls) == 1 and after:
            second.start_and_wait_until_it_waits()

    monkeypatch.setattr(module, "delete_access_row", delete)


def _admin_of(model: type[Any]) -> Any:
    return AccessAuditAdminMixin(model, site)


def _request(account: User) -> Any:
    return SimpleNamespace(user=account)


def _player(**kwargs: Any) -> User:
    account: User = verify_login_address(UserFactory.create(**kwargs))
    PlayerFactory.create(account=account)
    return account


def _member(organizer: Organizer, account: User) -> OrganizerMember:
    member: OrganizerMember = OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=False
    )
    return member


@pytest.mark.parametrize("model", [OrganizerMember, OrganizerApplicationGrant])
def test_a_bulk_delete_and_an_account_deletion_take_turns(
    model: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    lower, higher = OrganizerFactory.create(), OrganizerFactory.create()
    leaving = _player()
    for organizer in (lower, higher):
        _member(organizer, leaving)
    # The rows' order is the reverse of their Organizers'.
    rows = [
        _member(organizer, _player())
        if model is OrganizerMember
        else OrganizerApplicationGrantFactory.create(organizer=organizer)
        for organizer in (higher, lower)
    ]
    chosen = model.objects.filter(pk__in=[row.pk for row in rows])
    staff = UserFactory.create(is_staff=True, is_superuser=True)
    second = _Second(lambda: delete_account(leaving, actor=leaving))
    _start_around(monkeypatch, admin_access, second, after=True)

    try:
        _admin_of(model).delete_queryset(_request(staff), chosen)
    finally:
        raised = second.finish()

    assert raised == []
    assert not chosen.exists()
    assert not OrganizerMember.objects.filter(account=leaving).exists()


def test_roles_deleted_on_a_club_page_and_an_account_deletion_take_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    club = ClubFactory.create()
    kept, leaving = _player(), _player()
    roles = [ClubRoleFactory.create(club=club, account=a) for a in (kept, leaving)]
    ClubInviteFactory.create(club=club, invited_by=UserFactory.create())
    staff = UserFactory.create(is_staff=True, is_superuser=True)
    formset: Any = SimpleNamespace(
        model=ClubRole,
        deleted_objects=roles,
        save=lambda commit: [],
        save_m2m=lambda: None,
    )
    second = _Second(lambda: delete_account(leaving, actor=leaving))
    _start_around(monkeypatch, admin_access, second, after=True)

    try:
        _admin_of(Club).save_formset(_request(staff), SimpleNamespace(), formset, True)
    finally:
        raised = second.finish()

    assert raised == []
    assert not ClubRole.objects.exists()


def test_a_removed_club_admin_and_an_account_deletion_take_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    club = ClubFactory.create()
    stays, removed, leaving = (_player(mfa=True) for _ in range(3))
    for account in (stays, removed, leaving):
        ClubRoleFactory.create(club=club, account=account)
    for sender in (stays, removed):
        ClubInviteFactory.create(club=club, invited_by=sender)
    second = _Second(lambda: delete_account(leaving, actor=leaving))
    _start_around(monkeypatch, club_self_service, second, after=False)

    try:
        club_self_service.remove_admin(club.pk, removed.player.public_code, actor=stays)
    finally:
        raised = second.finish()

    assert raised == []
    [kept] = ClubInvite.objects.all()
    assert kept.invited_by == stays
    assert set(kept.refused_account_ids) == {removed.pk, leaving.pk}


def test_a_removed_member_and_an_invited_accounts_deletion_take_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organizer = OrganizerFactory.create()
    stays, removed = _player(mfa=True), _player(mfa=True)
    for account in (stays, removed):
        _member(organizer, account)
    invited = _player()
    second_address = "another.address@example.org"
    EmailAddress.objects.create(user=invited, email=second_address)
    for sender, email in ((stays, invited.email), (removed, second_address)):
        OrganizerInviteFactory.create(
            organizer=organizer, invited_by=sender, email=email
        )
    second = _Second(lambda: delete_account(invited, actor=invited))
    _start_around(monkeypatch, self_service, second, after=False)

    try:
        self_service.remove_member(
            organizer.pk, removed.player.public_code, actor=stays
        )
    finally:
        raised = second.finish()

    assert raised == []
    assert not OrganizerInvite.objects.exists()


def test_the_daily_sweep_leaves_an_invite_another_change_holds() -> None:
    past = timezone.now()
    sender = UserFactory.create()
    held, _ = (
        ClubInviteFactory.create(
            club=ClubFactory.create(), invited_by=sender, expires_at=past
        )
        for _ in range(2)
    )

    def sweep() -> None:
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '2s'")
        assert sweep_expired(ClubInvite) == 1

    second = _Second(sweep)
    with transaction.atomic():
        ClubInvite.objects.select_for_update().get(pk=held.pk)
        second._thread.start()
        raised = second.finish()

    assert raised == []
    assert list(ClubInvite.objects.all()) == [held]
