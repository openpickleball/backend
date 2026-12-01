"""Empty registration data stays editable in the admin (#430).

An application made before self-serve registration may have no purpose
or security contact, and without them it can never meet the approval
rules. Staff may fill an empty one; once given, each is read-only.
Made-up data only.
"""

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

CHANGE = "admin:partners_partnerapplication_change"


def _form_fields(application: PartnerApplication) -> set[str]:
    superuser: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(superuser)
    response = client.get(reverse(CHANGE, args=[application.pk]))
    assert response.status_code == 200
    return set(response.context["adminform"].form.fields)


def test_empty_registration_data_is_editable() -> None:
    application = PartnerApplicationFactory.create()

    assert _form_fields(application) >= {"purpose", "security_contact_email"}


def test_given_registration_data_is_read_only() -> None:
    application = PartnerApplicationFactory.create(
        purpose="Made-up purpose.", security_contact_email="security@example.org"
    )

    assert not _form_fields(application) & {"purpose", "security_contact_email"}


def test_each_field_is_judged_on_its_own() -> None:
    application = PartnerApplicationFactory.create(purpose="Made-up purpose.")

    fields = _form_fields(application)

    assert "purpose" not in fields
    assert "security_contact_email" in fields
