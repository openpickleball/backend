"""The previous client secret at the token endpoint (#118).

During an overlap both the current and the previous secret get a token,
by HTTP Basic auth or in the body. The previous secret stops at its
expiry, matches only as a hash (never a plain-text value written raw),
never matches a blank secret, and never lets in another application.
Secrets are made up.
"""

import base64
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.hashers import make_password
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.partners.models import SECRET_ROTATION_FIELDS, PartnerApplication
from apps.partners.oauth import PartnerOAuth2Validator
from apps.partners.tests.factories import approved_application

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

TOKEN_URL = "/oauth/token/"
NEW = "made-up-new-client-secret-for-tests"
OLD = "made-up-old-client-secret-for-tests"

Sender = Callable[[PartnerApplication, str], "Response"]


def _basic(application: PartnerApplication, secret: str) -> "Response":
    pair = base64.b64encode(f"{application.client_id}:{secret}".encode()).decode()
    return Client().post(
        TOKEN_URL,
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {pair}"},
    )


def _body(application: PartnerApplication, secret: str) -> "Response":
    return Client().post(
        TOKEN_URL,
        {
            "grant_type": "client_credentials",
            "scope": "ratings:read",
            "client_id": application.client_id,
            "client_secret": secret,
        },
    )


def _rotated(*, old: str = OLD, hours: int = 1) -> PartnerApplication:
    application = approved_application(client_secret=NEW)
    application.previous_client_secret = make_password(old)
    application.previous_client_secret_expires_at = timezone.now() + timedelta(
        hours=hours
    )
    application.save(update_fields=list(SECRET_ROTATION_FIELDS))
    return application


def _assert_invalid_client(response: "Response") -> None:
    assert response.status_code == 401, response.content
    assert response.json()["error"] == "invalid_client"
    assert "access_token" not in response.json()


@pytest.mark.parametrize("send", [_basic, _body])
def test_both_secrets_get_a_token_during_the_overlap(send: Sender) -> None:
    application = _rotated()

    for secret in (NEW, OLD):
        response = send(application, secret)
        assert response.status_code == 200, response.content
        assert response.json()["access_token"]


@pytest.mark.parametrize("send", [_basic, _body])
def test_the_previous_secret_fails_after_its_expiry(send: Sender) -> None:
    application = _rotated(hours=-1)

    _assert_invalid_client(send(application, OLD))
    assert send(application, NEW).status_code == 200


@pytest.mark.parametrize("send", [_basic, _body])
def test_a_plain_text_previous_value_never_matches(send: Sender) -> None:
    application = approved_application(client_secret=NEW)
    PartnerApplication.objects.filter(pk=application.pk).update(
        previous_client_secret=OLD,
        previous_client_secret_expires_at=timezone.now() + timedelta(hours=1),
    )

    _assert_invalid_client(send(application, OLD))


@pytest.mark.parametrize("send", [_basic, _body])
def test_a_blank_secret_never_matches_a_blank_previous_hash(send: Sender) -> None:
    application = _rotated(old="")

    _assert_invalid_client(send(application, ""))


def test_another_applications_previous_secret_does_not_let_this_one_in() -> None:
    _rotated()
    other = approved_application(client_secret="made-up-other-client-secret")

    _assert_invalid_client(_basic(other, OLD))


def test_a_wrong_secret_fails_during_the_overlap() -> None:
    application = _rotated()

    _assert_invalid_client(_basic(application, "made-up-wrong-secret"))


def _application_locks(queries: CaptureQueriesContext) -> list[str]:
    """The row lock each query on the application table takes."""
    modes = ("FOR KEY SHARE", "FOR NO KEY UPDATE", "FOR UPDATE", "FOR SHARE")
    return [
        mode
        for query in queries.captured_queries
        if "partners_partnerapplication" in query["sql"]
        for mode in modes
        if query["sql"].endswith(mode)
    ]


@pytest.mark.parametrize("secret", [NEW, OLD])
def test_each_secret_is_checked_again_with_a_lock_saves_share(secret: str) -> None:
    """The save reads the row FOR KEY SHARE, which waits for a rotation
    or revocation (FOR UPDATE) but never for another token save."""
    application = _rotated()

    with CaptureQueriesContext(connection) as queries:
        assert _basic(application, secret).status_code == 200

    assert _application_locks(queries) == ["FOR KEY SHARE"]


def test_a_rotation_between_authentication_and_save_gets_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = _rotated()
    authenticate = PartnerOAuth2Validator.authenticate_client

    def racing(self: PartnerOAuth2Validator, request: Any, *a: Any, **k: Any) -> bool:
        passed = authenticate(self, request, *a, **k)
        stored = PartnerApplication.objects.get(pk=application.pk)
        stored.previous_client_secret = make_password("made-up-newer-secret")
        stored.save(update_fields=list(SECRET_ROTATION_FIELDS))
        return passed

    monkeypatch.setattr(PartnerOAuth2Validator, "authenticate_client", racing)

    response = _basic(application, OLD)

    _assert_invalid_client(response)
    assert response.headers["Content-Type"] == "application/json"
    assert "no-store" in response.headers["Cache-Control"]
    assert not AccessToken.objects.filter(application=application).exists()


def test_a_current_secret_rotated_mid_request_still_gets_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rotated, not revoked: the checked secret is now the live previous
    one, which still works."""
    application = _rotated()
    authenticate = PartnerOAuth2Validator.authenticate_client

    def racing(self: PartnerOAuth2Validator, request: Any, *a: Any, **k: Any) -> bool:
        passed = authenticate(self, request, *a, **k)
        stored = PartnerApplication.objects.get(pk=application.pk)
        stored.previous_client_secret = stored.client_secret
        stored.client_secret = "made-up-newest-client-secret"
        stored.save(update_fields=["client_secret", *SECRET_ROTATION_FIELDS])
        return passed

    monkeypatch.setattr(PartnerOAuth2Validator, "authenticate_client", racing)

    response = _basic(application, NEW)

    assert response.status_code == 200, response.content
    assert AccessToken.objects.filter(application=application).count() == 1
