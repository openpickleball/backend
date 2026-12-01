"""A client_id staff set in the admin is reachable (#430).

The client_id column takes up to 255 characters, and staff may set any
value in the admin, such as one with hyphens or 120 characters. Such an
application must answer its GET and production request like any other.
Only a value with a NUL or another control or non-printable character
is refused, with the unknown-id 404 before any query. Made-up data only.
"""

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.registration import is_client_id
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"
ADMIN_SET = ["made-up-client-id", "x" * 120]


def _owner_client() -> tuple[User, Client]:
    owner: User = UserFactory.create(mfa=True)
    EmailAddress.objects.create(user=owner, email=owner.email, verified=True)
    client = Client()
    client.force_login(owner)
    return owner, client


@pytest.mark.parametrize("client_id", ADMIN_SET)
def test_an_admin_set_client_id_is_read_and_requested(client_id: str) -> None:
    owner, client = _owner_client()
    application = PartnerApplicationFactory.create(
        user=owner, client_id=client_id, requested_scope_set="read_only"
    )

    got = client.get(f"{BASE}/{client_id}")
    requested = client.post(
        f"{BASE}/{client_id}/production-request",
        data="{}",
        content_type="application/json",
    )

    assert got.status_code == 200
    assert got.json()["client_id"] == client_id
    assert requested.status_code == 200
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.production_requested_at is not None


def test_a_nul_is_still_404() -> None:
    _, client = _owner_client()

    assert client.get(f"{BASE}/a%00b").status_code == 404


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ("made-up-client-id", True),
        ("x" * 255, True),
        ("x" * 256, False),
        ("", False),
        ("a\x00b", False),
        ("a\x07b", False),
        ("a​b", False),
    ],
)
def test_is_client_id_follows_the_column(value: str, accepted: bool) -> None:
    assert is_client_id(value) is accepted
