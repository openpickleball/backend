"""The Organizer listing operations (#539, ADR 0124).

``set_organizer_listing`` (``PUT /api/v1/organizer/organizers/{code}/listing``)
for an admin member, and the public ``list_listed_organizers``
(``GET /api/v1/organizers/listing``). Made-up data only.
"""

import json
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.self_service import LISTING_AGE_MESSAGE, LISTING_UNVERIFIED_MESSAGE
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.auth import MFA_REQUIRED_MESSAGE

pytestmark = pytest.mark.django_db

LISTING = "/api/v1/organizers/listing"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


def _account(*, mfa: bool = True, minor: bool = False) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account, minor=minor)
    return account


def _member(
    organizer: Organizer,
    *,
    role: MemberRole = MemberRole.ADMIN,
    mfa: bool = True,
    minor: bool = False,
) -> User:
    account = _account(mfa=mfa, minor=minor)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=role, mfa=mfa
    )
    return account


def _put(account: User | None, code: str, body: object) -> Any:
    client = Client()
    if account is not None:
        client.force_login(account)
    return client.put(
        f"/api/v1/organizer/organizers/{code}/listing",
        data=json.dumps(body),
        content_type="application/json",
    )


def _listing(**headers: str) -> Any:
    return Client().get(LISTING, headers=headers)


def _listed(organizer: Organizer) -> bool:
    return Organizer.objects.get(pk=organizer.pk).listed


def test_the_listing_path_is_pinned() -> None:
    assert reverse("api-v1:list_listed_organizers") == LISTING


def test_a_new_organizer_is_not_listed_or_shown() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)

    body = Client()
    body.force_login(admin)
    [membership] = body.get("/api/v1/organizer/organizers").json()

    assert membership["listed"] is False
    assert _listing().json() == []


def test_an_adult_admin_lists_a_verified_organizer() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)

    response = _put(admin, organizer.public_code, {"listed": True})

    assert response.status_code == 200
    assert response.json()["listed"] is True
    assert response.json()["organizer"] == organizer.public_code
    assert _listing().json() == [
        {"organizer": organizer.public_code, "name": organizer.name}
    ]
    [event] = AuditEvent.objects.filter(action=AuditAction.ORGANIZER_CHANGE)
    assert (event.before, event.after) == ({"listed": False}, {"listed": True})


def test_turning_it_off_leaves_the_listing() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)
    _put(admin, organizer.public_code, {"listed": True})

    response = _put(admin, organizer.public_code, {"listed": False})

    assert response.status_code == 200
    assert response.json()["listed"] is False
    assert _listing().json() == []


def test_a_minor_admin_gets_listing_age() -> None:
    organizer = verified_organizer()
    admin = _member(organizer, minor=True)

    response = _put(admin, organizer.public_code, {"listed": True})

    assert response.status_code == 409
    assert response.json() == {
        "code": "listing_age",
        "message": LISTING_AGE_MESSAGE,
        "errors": [],
    }
    assert not _listed(organizer)


def test_an_unverified_organizer_gets_listing_unverified() -> None:
    organizer: Organizer = OrganizerFactory.create()
    admin = _member(organizer)

    response = _put(admin, organizer.public_code, {"listed": True})

    assert response.status_code == 409
    assert response.json() == {
        "code": "listing_unverified",
        "message": LISTING_UNVERIFIED_MESSAGE,
        "errors": [],
    }
    assert not _listed(organizer)


def test_a_minor_admin_turns_it_off() -> None:
    organizer = verified_organizer()
    adult = _member(organizer)
    minor = _member(organizer, minor=True)
    _put(adult, organizer.public_code, {"listed": True})

    response = _put(minor, organizer.public_code, {"listed": False})

    assert response.status_code == 200
    assert not _listed(organizer)


def test_refused_actors_and_unknown_codes_get_one_404() -> None:
    organizer = verified_organizer()
    manager = _member(organizer, role=MemberRole.MATCH_MANAGER)
    stranger = _account()
    unknown = PublicCodePath(CodeType.ORGANIZER).example
    assert not Organizer.objects.filter(public_code=unknown).exists()

    answers = [
        _put(manager, organizer.public_code, {"listed": True}),
        _put(stranger, organizer.public_code, {"listed": True}),
        _put(stranger, unknown, {"listed": True}),
        _put(stranger, "not-a-code", {"listed": True}),
    ]

    assert [answer.status_code for answer in answers] == [404] * 4
    assert all(answer.json() == NOT_FOUND for answer in answers)
    assert not _listed(organizer)


def test_an_account_without_mfa_gets_403_before_any_lookup() -> None:
    organizer = verified_organizer()
    admin = _member(organizer, mfa=False)
    unknown = PublicCodePath(CodeType.ORGANIZER).example

    for code in (organizer.public_code, unknown):
        response = _put(admin, code, {"listed": True})
        assert response.status_code == 403
        assert response.json()["code"] == "mfa_required"
        assert response.json()["message"] == MFA_REQUIRED_MESSAGE
    assert not _listed(organizer)


def test_an_anonymous_caller_gets_401() -> None:
    organizer = verified_organizer()

    response = _put(None, organizer.public_code, {"listed": True})

    assert response.status_code == 401
    assert not _listed(organizer)


@pytest.mark.parametrize("body", [{"listed": "true"}, {"listed": 1}, {}, []])
def test_a_body_that_is_not_a_strict_boolean_is_422(body: object) -> None:
    organizer = verified_organizer()
    admin = _member(organizer)

    response = _put(admin, organizer.public_code, body)

    assert response.status_code == 422
    assert not _listed(organizer)


def test_an_unknown_field_is_422() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)

    response = _put(admin, organizer.public_code, {"listed": True, "name": "x"})

    assert response.status_code == 422
    assert not _listed(organizer)


# The public read


def test_the_read_is_public_and_cached_for_five_minutes() -> None:
    response = _listing()

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=300"


def test_the_read_orders_by_lower_cased_name_then_code() -> None:
    organizers = [
        verified_organizer(name=name)
        for name in (
            "beta Made-up Events",
            "Alpha Made-up Events",
            "alpha Made-up Events",
        )
    ]
    Organizer.objects.filter(pk__in=[o.pk for o in organizers]).update(listed=True)
    alphas = sorted(organizers[1:], key=lambda o: o.public_code)

    body = _listing().json()

    assert [item["organizer"] for item in body] == [
        *(o.public_code for o in alphas),
        organizers[0].public_code,
    ]
    assert all(set(item) == {"organizer", "name"} for item in body)


def test_an_unverified_organizer_leaves_the_read_and_is_unlisted() -> None:
    organizer = verified_organizer()
    admin = _member(organizer)
    _put(admin, organizer.public_code, {"listed": True})
    moderator = UserFactory.create(is_staff=True, is_superuser=True)

    unverify_organizer(organizer, actor=moderator)

    assert _listing().json() == []
    assert not _listed(organizer)


def test_a_deleted_organizer_is_not_in_the_read() -> None:
    kept = verified_organizer(name="Made-up Kept Events")
    gone: Organizer = OrganizerFactory.create(name="Made-up Gone Events")
    Organizer.objects.filter(pk__in=[kept.pk, gone.pk]).update(listed=True)

    Organizer.objects.get(pk=gone.pk).delete()

    assert _listing().json() == [
        {"organizer": kept.public_code, "name": "Made-up Kept Events"}
    ]
