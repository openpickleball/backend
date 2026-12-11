"""``set_listing``: an admin's opt-in to the public listing (#539, ADR 0124).

Turning it on needs an admin member (MFA, no New Member Hold, active)
aged 18 or older, of a verified Organizer. Any admin member turns it off.
Each change records one ``organizer.change`` event. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import self_service
from apps.clubs.models import MemberRole, Organizer, OrganizerMember
from apps.clubs.self_service import (
    LISTING_AGE_MESSAGE,
    LISTING_UNVERIFIED_MESSAGE,
    Conflict,
    NotFound,
    set_listing,
)
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from config.conflicts import ConflictCode

pytestmark = pytest.mark.django_db


def _account(*, mfa: bool = True, player: bool = True, **player_fields: Any) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    if player:
        PlayerFactory.create(account=account, **player_fields)
    return account


def _member(
    organizer: Organizer,
    *,
    role: MemberRole = MemberRole.ADMIN,
    **account_fields: Any,
) -> User:
    account = _account(**account_fields)
    OrganizerMemberFactory.create(
        organizer=organizer,
        account=account,
        role=role,
        mfa=account_fields.get("mfa", True),
    )
    return account


def _listed(organizer: Organizer) -> bool:
    return Organizer.objects.get(pk=organizer.pk).listed


def _events(organizer: Organizer) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_CHANGE,
            target_content_type=ContentType.objects.get_for_model(Organizer),
            target_object_id=str(organizer.pk),
        )
    )


def test_an_adult_admin_lists_a_verified_organizer() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)

    assert set_listing(organizer.pk, actor=admin, listed=True) is True

    assert _listed(organizer)
    [event] = _events(organizer)
    assert event.actor_user_id == admin.pk
    assert (event.before, event.after) == ({"listed": False}, {"listed": True})


def test_an_unchanged_value_records_nothing() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)
    set_listing(organizer.pk, actor=admin, listed=True)

    assert set_listing(organizer.pk, actor=admin, listed=True) is False
    assert set_listing(organizer.pk, actor=admin, listed=False) is True
    assert set_listing(organizer.pk, actor=admin, listed=False) is False

    assert len(_events(organizer)) == 2


def test_an_unverified_organizer_cannot_be_listed() -> None:
    organizer: Organizer = OrganizerFactory.create()
    admin = _member(organizer)

    with pytest.raises(Conflict) as raised:
        set_listing(organizer.pk, actor=admin, listed=True)

    assert raised.value.code == ConflictCode.LISTING_UNVERIFIED
    assert str(raised.value) == LISTING_UNVERIFIED_MESSAGE
    assert not _listed(organizer)
    assert _events(organizer) == []


@pytest.mark.parametrize(
    ("today", "allowed"),
    [
        # Born April 2012: 17 years and 11 months, then 18 on 30 April.
        (date(2030, 4, 29), False),
        (date(2030, 4, 30), True),
    ],
)
def test_the_admin_must_be_18_on_the_age_limit_date(
    monkeypatch: pytest.MonkeyPatch, today: date, allowed: bool
) -> None:
    organizer = verified_organizer()
    admin = _member(organizer, birth_year=2012, birth_month=4)
    monkeypatch.setattr("apps.players.age.age_limit_date", lambda: today)

    if allowed:
        assert set_listing(organizer.pk, actor=admin, listed=True) is True
        return
    with pytest.raises(Conflict) as raised:
        set_listing(organizer.pk, actor=admin, listed=True)
    assert raised.value.code == ConflictCode.LISTING_AGE
    assert str(raised.value) == LISTING_AGE_MESSAGE
    assert not _listed(organizer)


def test_a_minor_admin_cannot_list() -> None:
    organizer = verified_organizer()
    account = _account(player=False)
    PlayerFactory.create(account=account, minor=True)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )

    with pytest.raises(Conflict) as raised:
        set_listing(organizer.pk, actor=account, listed=True)

    assert raised.value.code == ConflictCode.LISTING_AGE


def test_an_admin_with_no_player_cannot_list() -> None:
    organizer = verified_organizer()
    admin = _member(organizer, player=False)

    with pytest.raises(Conflict) as raised:
        set_listing(organizer.pk, actor=admin, listed=True)

    assert raised.value.code == ConflictCode.LISTING_AGE


def test_an_admin_whose_birth_was_removed_cannot_list() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)
    Player.objects.filter(account=admin).update(birth_year=None, birth_month=None)

    with pytest.raises(Conflict) as raised:
        set_listing(organizer.pk, actor=admin, listed=True)

    assert raised.value.code == ConflictCode.LISTING_AGE


def test_the_rules_are_checked_again_when_already_listed() -> None:
    organizer = verified_organizer()
    adult = _member(organizer)
    set_listing(organizer.pk, actor=adult, listed=True)
    account = _account(player=False)
    PlayerFactory.create(account=account, minor=True)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )

    with pytest.raises(Conflict):
        set_listing(organizer.pk, actor=account, listed=True)


def test_any_admin_turns_it_off_whatever_age_or_verification() -> None:
    organizer = verified_organizer()
    adult = _member(organizer)
    set_listing(organizer.pk, actor=adult, listed=True)
    minor = _account(player=False)
    PlayerFactory.create(account=minor, minor=True)
    OrganizerMemberFactory.create(
        organizer=organizer, account=minor, role=MemberRole.ADMIN
    )
    Organizer.objects.filter(pk=organizer.pk).update(verified_at=None, verified_by=None)

    assert set_listing(organizer.pk, actor=minor, listed=False) is True

    assert not _listed(organizer)


@pytest.mark.parametrize("listed", [True, False])
def test_a_match_manager_and_a_non_member_get_not_found(listed: bool) -> None:
    organizer = verified_organizer()
    Organizer.objects.filter(pk=organizer.pk).update(listed=not listed)
    manager = _member(organizer, role=MemberRole.MATCH_MANAGER)
    stranger = _account()

    for actor in (manager, stranger):
        with pytest.raises(NotFound):
            set_listing(organizer.pk, actor=actor, listed=listed)

    assert _listed(organizer) is (not listed)
    assert _events(organizer) == []


def test_an_admin_without_mfa_gets_not_found() -> None:
    organizer = verified_organizer()
    admin = _member(organizer, mfa=False)

    with pytest.raises(NotFound):
        set_listing(organizer.pk, actor=admin, listed=True)


def test_a_held_admin_gets_not_found() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)
    OrganizerMember.objects.filter(account=admin).update(
        hold_ends_at=timezone.now() + timedelta(hours=1)
    )

    with pytest.raises(NotFound):
        set_listing(organizer.pk, actor=admin, listed=True)


def test_an_unknown_organizer_gets_not_found() -> None:
    admin = _account()

    with pytest.raises(NotFound):
        self_service.set_listing(0, actor=admin, listed=True)
