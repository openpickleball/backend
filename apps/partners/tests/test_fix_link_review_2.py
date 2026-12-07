"""Review round 2 on Log in with OPEN (issue #75).

- A code exchange locks parents first: the code's Account and its
  application ``FOR KEY SHARE`` before the grant row ``FOR UPDATE``, the
  order a withdrawal, suspension, revocation, and Account deletion take
  (Account, then application, then its grants), so none deadlocks with it.
- At ``/oauth/authorize/`` a ``grant_type`` parameter is refused
  (``invalid_request``) and never picks the scope rules.
- The consent handle never reaches a Sentry log or an event's message.
- At the token endpoint the redirect URI must equal the code's stored one
  as the exact string.

Made-up data only.
"""

import base64
import hashlib
import json
import secrets
from datetime import timedelta
from typing import Any, cast

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_grant_model
from sentry_sdk.types import Event, Log

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    linking_application,
)
from apps.partners.tests.linking_flow import authorize_url, query, signed_in
from config import sentry as open_sentry

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
Grant = get_grant_model()
HANDLE = "Zq3xW9vB2nL5kR8tY1uP4sD7fG0hJ6mC-_aE2iO5oUx"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


def _basic(application: PartnerApplication) -> str:
    pair = f"{application.client_id}:{LINKING_SECRET}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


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


def _exchange(
    application: PartnerApplication,
    code: str,
    verifier: str,
    redirect_uri: str = LINKING_REDIRECT_URI,
) -> Any:
    return Client().post(
        "/oauth/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        headers={"Authorization": _basic(application)},
    )


# Finding 1: parents before the grant row


def _first(sqls: list[str], *parts: str) -> int:
    for index, sql in enumerate(sqls):
        if all(part in sql for part in parts):
            return index
    raise AssertionError(f"no query with {parts}")


def test_a_code_exchange_locks_the_account_and_application_before_the_grant() -> None:
    application = linking_application()
    code, verifier = _grant(application)
    users = connection.ops.quote_name(get_user_model()._meta.db_table)
    applications = connection.ops.quote_name(PartnerApplication._meta.db_table)
    grants = Grant._meta.db_table

    with CaptureQueriesContext(connection) as captured:
        response = _exchange(application, code, verifier)

    assert response.status_code == 200, response.content
    sqls = [q["sql"] for q in captured.captured_queries]
    grant_lock = _first(sqls, grants, "FOR UPDATE")
    assert _first(sqls, users, "FOR KEY SHARE") < grant_lock
    assert _first(sqls, applications, "FOR KEY SHARE") < grant_lock
    assert _first(sqls, users, "FOR KEY SHARE") < _first(
        sqls, applications, "FOR KEY SHARE"
    )


def test_a_code_of_an_account_deleted_meanwhile_is_refused() -> None:
    application = linking_application()
    code, verifier = _grant(application)
    get_user_model().objects.filter(pk=Grant.objects.get().user_id).update(
        is_active=False
    )

    response = _exchange(application, code, verifier)

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


# Finding 2: grant_type at authorize


@pytest.mark.parametrize(
    ("grant_type", "scope"),
    [
        ("client_credentials", "matches:write"),
        ("client_credentials", "profile:read"),
        ("authorization_code", "profile:read"),
    ],
)
def test_authorize_refuses_a_grant_type_parameter(grant_type: str, scope: str) -> None:
    application = linking_application()
    client = signed_in(UserFactory.create())

    response = client.get(
        authorize_url(application, grant_type=grant_type, scope=scope)
    )

    assert response.status_code == 302
    assert response["Location"].startswith(LINKING_REDIRECT_URI)
    assert query(response["Location"])["error"] == ["invalid_request"]
    assert not LinkRequest.objects.exists()


# Finding 3: the handle in Sentry logs and event messages

PATH = f"/api/v1/me/link-requests/{HANDLE}/approve"


def test_a_sentry_log_body_has_no_handle() -> None:
    log: dict[str, Any] = {
        "severity_text": "error",
        "body": f"Internal Server Error: {PATH}",
        "attributes": {"logger.name": "django.request"},
    }

    scrubbed = open_sentry.before_send_log(cast(Log, log), {})

    assert HANDLE not in json.dumps(scrubbed)
    assert "/api/v1/me/link-requests/" in json.dumps(scrubbed)


def test_a_sentry_event_message_has_no_handle() -> None:
    event: dict[str, Any] = {
        "logentry": {
            "message": f"Internal Server Error: {PATH}",
            "formatted": f"Internal Server Error: {PATH}",
            "params": [PATH],
        },
        "message": f"Internal Server Error: {PATH}",
    }

    scrubbed = open_sentry.scrub_event(cast(Event, event))

    assert HANDLE not in json.dumps(scrubbed)


# Finding 4: the exact redirect URI at the token endpoint


@pytest.mark.parametrize(
    "redirect_uri",
    [
        LINKING_REDIRECT_URI.replace("partner.example.com", "PARTNER.example.com"),
        LINKING_REDIRECT_URI.replace("https://", "HTTPS://"),
    ],
)
def test_a_case_variant_redirect_uri_at_the_token_endpoint_is_refused(
    redirect_uri: str,
) -> None:
    application = linking_application()
    code, verifier = _grant(application)

    response = _exchange(application, code, verifier, redirect_uri=redirect_uri)

    assert response.status_code in {400, 401}, response.content
    assert response.json()["error"] in {"invalid_request", "invalid_grant"}
    assert not AccessToken.objects.exists()
