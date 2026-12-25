"""The client secret rotation operations (#118).

``rotate_partner_client_secret`` and
``revoke_previous_partner_client_secret`` on
``/api/v1/me/partner-applications/{client_id}``: MFA, then a recent
two-factor step, both before any lookup, then the owner's application
only. The new secret is in the rotation's answer only, never in a read,
and never logged. Secrets are made up.
"""

import base64
import logging
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory, approve
from config.auth import STEP_UP_MESSAGE

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"
OLD = "made-up-old-client-secret-for-tests"
UNKNOWN = "made-up-unknown-client-id"


def _rotate_url(client_id: str) -> str:
    return f"{BASE}/{client_id}/client-secret"


def _revoke_url(client_id: str) -> str:
    return f"{BASE}/{client_id}/previous-client-secret"


def _owned(*, mfa: bool = True, approved: bool = True) -> PartnerApplication:
    application: PartnerApplication = PartnerApplicationFactory.create(
        user=UserFactory.create(mfa=mfa), client_secret=OLD
    )
    return approve(application) if approved else application


def _owner(application: PartnerApplication) -> User:
    owner = application.user
    assert isinstance(owner, User)
    return owner


def _client(account: User, *, aged: int = 0) -> Client:
    client = Client()
    client.force_login(account)
    if aged:
        session = client.session
        records = session.get(AUTHENTICATION_METHODS_SESSION_KEY, [])
        for record in records:
            record["at"] = record["at"] - aged
        session[AUTHENTICATION_METHODS_SESSION_KEY] = records
        session.save()
    return client


def _rotate(client: Client, client_id: str) -> "Response":
    return client.post(_rotate_url(client_id))


def _revoke(client: Client, client_id: str) -> "Response":
    return client.delete(_revoke_url(client_id))


def _token(application: PartnerApplication, secret: str) -> "Response":
    pair = base64.b64encode(f"{application.client_id}:{secret}".encode()).decode()
    return Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {pair}"},
    )


def _stored_hash(application: PartnerApplication) -> str:
    return PartnerApplication.objects.get(pk=application.pk).client_secret


# The rotation's answer.


def test_rotation_answers_the_new_secret_once_with_no_store() -> None:
    application = _owned()
    client = _client(_owner(application))

    response = _rotate(client, application.client_id)

    assert response.status_code == 200, response.content
    body = response.json()
    assert set(body) == {"client_id", "client_secret", "previous_secret_expires_at"}
    assert body["client_id"] == application.client_id
    assert body["client_secret"] not in {OLD, ""}
    assert body["previous_secret_expires_at"] is not None
    assert "no-store" in response.headers["Cache-Control"]


def test_reads_show_the_overlap_but_never_the_secret() -> None:
    application = _owned()
    client = _client(_owner(application))
    secret = _rotate(client, application.client_id).json()["client_secret"]
    stored = _stored_hash(application)

    one = client.get(f"{BASE}/{application.client_id}")
    listed = client.get(BASE)

    assert one.status_code == 200
    assert one.json()["previous_secret_expires_at"] is not None
    assert listed.status_code == 200
    for response in (one, listed):
        text = response.content.decode()
        for value in (secret, OLD, stored):
            assert value not in text


def test_a_new_application_shows_no_overlap() -> None:
    application = _owned()

    response = _client(_owner(application)).get(f"{BASE}/{application.client_id}")

    assert response.json()["previous_secret_expires_at"] is None


def test_rotate_use_both_revoke_then_only_the_new_secret_works() -> None:
    application = _owned()
    client = _client(_owner(application))
    new = _rotate(client, application.client_id).json()["client_secret"]

    assert _token(application, OLD).status_code == 200
    assert _token(application, new).status_code == 200

    response = _revoke(client, application.client_id)

    assert response.status_code == 200, response.content
    assert response.json()["client_id"] == application.client_id
    assert response.json()["previous_secret_expires_at"] is None
    assert "client_secret" not in response.json()
    old_answer = _token(application, OLD)
    assert old_answer.status_code == 401
    assert old_answer.json()["error"] == "invalid_client"
    assert _token(application, new).status_code == 200


def test_nothing_logs_the_secrets(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    application = _owned()
    client = _client(_owner(application))

    new = _rotate(client, application.client_id).json()["client_secret"]
    _token(application, OLD)
    _token(application, new)
    _revoke(client, application.client_id)
    _token(application, OLD)

    for value in (new, OLD):
        assert value not in caplog.text


# Refusals, in order.


@pytest.mark.parametrize("send", [_rotate, _revoke])
@pytest.mark.parametrize("known", [True, False])
def test_no_mfa_gets_mfa_required_before_any_lookup(send: Any, known: bool) -> None:
    application = _owned(mfa=False)
    stored = _stored_hash(application)

    response = send(
        _client(_owner(application)), application.client_id if known else UNKNOWN
    )

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"
    assert _stored_hash(application) == stored
    assert not AuditEvent.objects.exists()


@pytest.mark.parametrize("send", [_rotate, _revoke])
@pytest.mark.parametrize("known", [True, False])
def test_an_old_step_gets_reauthentication_required_before_any_lookup(
    send: Any, known: bool
) -> None:
    application = _owned()
    stored = _stored_hash(application)

    response = send(
        _client(_owner(application), aged=3600),
        application.client_id if known else UNKNOWN,
    )

    assert response.status_code == 403
    assert response.json() == {
        "code": "reauthentication_required",
        "message": STEP_UP_MESSAGE,
        "errors": [],
    }
    assert _stored_hash(application) == stored
    assert not AuditEvent.objects.exists()


@pytest.mark.parametrize("send", [_rotate, _revoke])
def test_another_accounts_application_is_a_404(send: Any) -> None:
    application = _owned()
    stored = _stored_hash(application)

    response = send(_client(UserFactory.create(mfa=True)), application.client_id)

    assert response.status_code == 404
    assert _stored_hash(application) == stored
    assert not AuditEvent.objects.exists()


@pytest.mark.parametrize("send", [_rotate, _revoke])
@pytest.mark.parametrize("client_id", [UNKNOWN, "x" * 256, "a%01b"])
def test_an_unknown_or_malformed_client_id_is_a_404(send: Any, client_id: str) -> None:
    response = send(_client(UserFactory.create(mfa=True)), client_id)

    assert response.status_code == 404


@pytest.mark.parametrize("send", [_rotate, _revoke])
def test_signed_out_is_refused(send: Any) -> None:
    application = _owned()

    response = send(Client(), application.client_id)

    assert response.status_code == 401


@pytest.mark.parametrize("send", [_rotate, _revoke])
def test_a_revoked_application_gets_409(send: Any) -> None:
    application = _owned(approved=False)
    application.revoked_at = timezone.now()
    application.save(update_fields=["revoked_at"])

    response = send(_client(_owner(application)), application.client_id)

    assert response.status_code == 409
    assert response.json()["code"] == "application_revoked"


def test_revoking_with_no_previous_secret_gets_409() -> None:
    application = _owned()

    response = _revoke(_client(_owner(application)), application.client_id)

    assert response.status_code == 409
    assert response.json()["code"] == "no_previous_secret"
    assert not AuditEvent.objects.exists()


def test_an_unapproved_application_may_rotate() -> None:
    application = _owned(approved=False)

    response = _rotate(_client(_owner(application)), application.client_id)

    assert response.status_code == 200
