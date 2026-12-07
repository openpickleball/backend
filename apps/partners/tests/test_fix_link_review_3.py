"""Review round 3 on Log in with OPEN (issue #75).

- A refresh locks parents first: the token's Account ``FOR KEY SHARE``,
  then its application ``FOR KEY SHARE``, then the refresh token row
  ``FOR UPDATE``. Account deletion locks the Account ``FOR UPDATE`` first
  and then deletes its tokens, so the reverse order could deadlock.
- A code exchange without ``redirect_uri`` is refused with
  ``invalid_request`` (RFC 6749, section 4.1.3: authorize always had
  one), even when the application registered only one.

Made-up data only.
"""

import base64
import hashlib
import secrets
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    linking_application,
)

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()


def _post(application: PartnerApplication, **data: str) -> Any:
    pair = f"{application.client_id}:{LINKING_SECRET}".encode()
    return Client().post(
        "/oauth/token/",
        data,
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )


def _grant(application: PartnerApplication) -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    code = secrets.token_urlsafe(32)
    Grant.objects.create(
        application=application,
        user=UserFactory.create(),
        code=code,
        expires=timezone.now() + timedelta(seconds=60),
        redirect_uri=LINKING_REDIRECT_URI,
        scope="profile:read ratings:read",
        code_challenge=challenge,
        code_challenge_method="S256",
    )
    return code, verifier


def _first(sqls: list[str], *parts: str) -> int:
    for index, sql in enumerate(sqls):
        if all(part in sql for part in parts):
            return index
    raise AssertionError(f"no query with {parts}")


# Finding 1: parents before the refresh token row


def test_a_refresh_locks_the_account_and_application_before_the_token() -> None:
    application = linking_application()
    code, verifier = _grant(application)
    pair = _post(
        application,
        grant_type="authorization_code",
        code=code,
        redirect_uri=LINKING_REDIRECT_URI,
        code_verifier=verifier,
    ).json()
    users = connection.ops.quote_name(get_user_model()._meta.db_table)
    applications = connection.ops.quote_name(PartnerApplication._meta.db_table)
    refresh_tokens = RefreshToken._meta.db_table

    with CaptureQueriesContext(connection) as captured:
        response = _post(
            application, grant_type="refresh_token", refresh_token=pair["refresh_token"]
        )

    assert response.status_code == 200, response.content
    sqls = [q["sql"] for q in captured.captured_queries]
    token_lock = _first(sqls, refresh_tokens, "FOR UPDATE")
    account_lock = _first(sqls, users, "FOR KEY SHARE")
    application_lock = _first(sqls, applications, "FOR KEY SHARE")
    assert account_lock < application_lock < token_lock


# Finding 2: redirect_uri is required at the token step


def test_a_code_exchange_without_redirect_uri_is_refused() -> None:
    application = linking_application()
    code, verifier = _grant(application)

    response = _post(
        application,
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
    )

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_request"
    assert not AccessToken.objects.exists()
    assert Grant.objects.exists()
