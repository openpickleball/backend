"""A deleted owner's application keeps its cleared contact (#430).

Account deletion clears an owned application's purpose and security
contact. Staff may fill an empty one only while the owner is active and
has no deletion placeholder address, so no new address is written onto a
deleted owner's application. (An application with no owner Account at
all stays editable: deletion never leaves one, and a round 1 frozen test
pins it.) Made-up
data only.
"""

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.deletion import delete_account, deleted_email
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

CHANGE = "admin:partners_partnerapplication_change"
FIELDS = {"purpose", "security_contact_email"}


def _form_fields(application: PartnerApplication) -> set[str]:
    superuser: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(superuser)
    response = client.get(reverse(CHANGE, args=[application.pk]))
    assert response.status_code == 200
    return set(response.context["adminform"].form.fields)


def test_a_deleted_owners_cleared_fields_stay_read_only() -> None:
    owner: User = UserFactory.create()
    application = PartnerApplicationFactory.create(
        user=owner,
        purpose="Made-up purpose.",
        security_contact_email="security@example.org",
    )
    delete_account(owner, actor=owner)

    assert not _form_fields(application) & FIELDS


def test_an_inactive_owner_keeps_them_read_only() -> None:
    owner: User = UserFactory.create()
    User.objects.filter(pk=owner.pk).update(is_active=False)
    application = PartnerApplicationFactory.create(user=owner)

    assert not _form_fields(application) & FIELDS


def test_a_placeholder_address_keeps_them_read_only() -> None:
    owner: User = UserFactory.create()
    User.objects.filter(pk=owner.pk).update(email=deleted_email())
    application = PartnerApplicationFactory.create(user=owner)

    assert not _form_fields(application) & FIELDS


def test_an_active_owner_leaves_empty_ones_editable() -> None:
    application = PartnerApplicationFactory.create(user=UserFactory.create())

    assert _form_fields(application) >= FIELDS
