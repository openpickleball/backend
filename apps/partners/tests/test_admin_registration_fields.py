"""Registration data in the Partner Application admin (#430).

The owner's decision 3: registration data cannot be edited after
registration, so on an existing application the purpose and the security
contact are read-only. The requested Scope Set stays editable for staff
(#29: to fill it on an application approved before Scope Sets).
``production_requested_at`` is shown read-only, listed, and filtered.
Made-up data only.
"""

from typing import TYPE_CHECKING

import pytest
from django.contrib import admin
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import reviewable_application

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGE = "admin:partners_partnerapplication_change"
ADD = "admin:partners_partnerapplication_add"
CHANGELIST = "admin:partners_partnerapplication_changelist"
LOCKED = {"purpose", "security_contact_email"}


def _client() -> Client:
    superuser: _User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(superuser)
    return client


def test_registration_data_is_read_only_once_given() -> None:
    application = reviewable_application(purpose="Made-up purpose.")

    response = _client().get(reverse(CHANGE, args=[application.pk]))

    assert response.status_code == 200
    fields = set(response.context["adminform"].form.fields)
    assert not fields & LOCKED
    assert "requested_scope_set" in fields
    assert "production_requested_at" not in fields
    content = response.content.decode()
    assert "Production requested at" in content


def test_registration_data_is_editable_on_the_add_form() -> None:
    response = _client().get(reverse(ADD))

    assert response.status_code == 200
    assert set(response.context["adminform"].form.fields) >= LOCKED


def test_the_request_is_listed_and_filtered() -> None:
    model_admin = admin.site._registry[PartnerApplication]
    reviewable_application()

    assert "production_requested_at" in model_admin.list_display
    assert "production_requested_at" in model_admin.list_filter
    response = _client().get(
        reverse(CHANGELIST), {"production_requested_at__isnull": "False"}
    )
    assert response.status_code == 200
