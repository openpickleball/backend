"""The production request's empty-form handling never breaks a request
(#430).

It runs before auth, so it must not parse a form: a malformed multipart
body, or a urlencoded one with too many fields, got Django's HTML 400
before the 401, and a JSON body sent with a bare multipart header no
longer parsed. Only an empty multipart form counts as no body. Made-up
data only.
"""

import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"
PATH = f"{BASE}/made-up-client-id/production-request"
UNAUTHORIZED = {
    "code": "unauthorized",
    "message": "Authentication required.",
    "errors": [],
}


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("multipart/form-data", b"not a multipart body"),
        ("multipart/form-data; boundary=x", b"--x\r\nbroken"),
        (
            "application/x-www-form-urlencoded",
            "&".join(
                f"f{n}=1" for n in range(settings.DATA_UPLOAD_MAX_NUMBER_FIELDS + 5)
            ).encode(),
        ),
    ],
)
def test_an_anonymous_odd_body_gets_the_401(content_type: str, body: bytes) -> None:
    response = Client().generic("POST", PATH, data=body, content_type=content_type)

    assert response.status_code == 401
    assert response.json() == UNAUTHORIZED


def test_json_with_a_bare_multipart_header_still_parses() -> None:
    owner: User = UserFactory.create(mfa=True)
    EmailAddress.objects.create(user=owner, email=owner.email, verified=True)
    application = PartnerApplicationFactory.create(
        user=owner, requested_scope_set="read_only"
    )
    client = Client()
    client.force_login(owner)

    response = client.generic(
        "POST",
        f"{BASE}/{application.client_id}/production-request",
        data=b'{"requested_scope_set": "submitter"}',
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.requested_scope_set == "submitter"
