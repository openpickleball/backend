"""A production access request needs no body (#430).

The request's only field is optional, so an empty POST asks for the Scope
Set already requested. Made-up data only.
"""

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"


def test_an_empty_post_opens_the_request() -> None:
    owner: User = UserFactory.create(mfa=True)
    EmailAddress.objects.create(user=owner, email=owner.email, verified=True)
    application = PartnerApplicationFactory.create(
        user=owner, requested_scope_set="read_only"
    )
    client = Client()
    client.force_login(owner)

    response = client.post(f"{BASE}/{application.client_id}/production-request")

    assert response.status_code == 200
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.production_requested_at is not None
