"""The 409 codes of the Organizer and Club operations that no other API
test reaches (#470, ADR 0102). Each answer keeps its fixed message.
Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs import self_service, tasks
from apps.clubs.club_self_service import NAMED_RENAME_MESSAGE
from apps.clubs.models import Club, ClubRole, ClubRoleKind, MemberRole, Organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form_body,
    verification_request,
    verified_organizer,
)
from apps.clubs.verification_questions import ask_question
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import MatchFactory
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _account(*, verified: bool = True) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=verified, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _organizer_admin(organizer: Organizer) -> User:
    account = _account()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _club_admin(club: Club) -> User:
    account = _account()
    ClubRole.objects.create(club=club, account=account, role=ClubRoleKind.ADMIN)
    return account


def _send(account: User, method: str, path: str, body: object) -> Any:
    client = Client()
    client.force_login(account)
    return getattr(client, method)(
        path, data=json.dumps(body), content_type="application/json"
    )


def test_renaming_a_verified_organizer_is_name_locked() -> None:
    organizer = verified_organizer()
    admin = _organizer_admin(organizer)

    response = _send(
        admin,
        "patch",
        f"/api/v1/organizer/organizers/{organizer.public_code}",
        {"name": "Made-up Other Name"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "code": "name_locked",
        "message": self_service.VERIFIED_RENAME_MESSAGE,
        "errors": [],
    }


def test_renaming_a_named_club_is_name_locked() -> None:
    club = ClubFactory.create(name="Made-up Named Courts")
    MatchFactory.create(club=club)
    admin = _club_admin(club)

    response = _send(
        admin, "patch", f"/api/v1/clubs/{club.public_code}", {"name": "Made-up New"}
    )

    assert response.status_code == 409
    assert response.json() == {
        "code": "name_locked",
        "message": NAMED_RENAME_MESSAGE,
        "errors": [],
    }


def test_promoting_an_unverified_address_is_admin_account_refused() -> None:
    organizer = OrganizerFactory.create()
    admin = _organizer_admin(organizer)
    manager = _account(verified=False)
    OrganizerMemberFactory.create(organizer=organizer, account=manager)

    response = _send(
        admin,
        "patch",
        f"/api/v1/organizer/organizers/{organizer.public_code}"
        f"/members/{manager.player.public_code}",
        {"role": "admin"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "code": "admin_account_refused",
        "message": self_service.ADMIN_ACCOUNT_CONFLICT_MESSAGE,
        "errors": [],
    }


def test_updating_once_verified_is_already_verified() -> None:
    request = verification_request()
    organizer = request.organizer
    admin = _organizer_admin(organizer)
    moderator = _moderator()
    ask_question(request, actor=moderator, note="Made-up question.")
    # Verified while the request is still open: the race the service
    # refuses under its lock.
    Organizer.objects.filter(pk=organizer.pk).update(
        verified_at=timezone.now(), verified_by=moderator
    )

    with mock.patch.object(tasks.run_verification_checks, "delay"):
        response = _send(
            admin,
            "patch",
            f"/api/v1/organizer/organizers/{organizer.public_code}"
            "/verification-request",
            request_form_body(clubs=request.club_codes),
        )

    assert response.status_code == 409
    assert response.json() == {
        "code": "already_verified",
        "message": self_service.ALREADY_VERIFIED_MESSAGE,
        "errors": [],
    }


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account
