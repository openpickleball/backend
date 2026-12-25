"""The client secret rotation service (#118).

The owner, with MFA, rotates its application's client secret: the new
secret is returned once and stored hashed, the old one's stored hash
works until the overlap ends, and existing tokens keep working. The
owner may revoke the previous secret early, which ends every token of
the application. Each records one Audit Event with no secret in it.
Secrets are made up.
"""

import secrets
from collections.abc import Callable
from datetime import datetime, timedelta

import pytest
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.contenttypes.models import ContentType
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_refresh_token_model

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.models import SECRET_ROTATION_FIELDS, PartnerApplication
from apps.partners.registration import Conflict, MFANeeded, NotFound
from apps.partners.secrets import (
    NO_PREVIOUS_SECRET_MESSAGE,
    revoke_previous_client_secret,
    rotate_client_secret,
)
from apps.partners.tests.factories import PartnerApplicationFactory, approve
from config.conflicts import ConflictCode

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()

OLD = "made-up-old-client-secret-for-tests"


def _owned(*, mfa: bool = True, **kwargs: object) -> PartnerApplication:
    owner = UserFactory.create(mfa=mfa)
    application: PartnerApplication = PartnerApplicationFactory.create(
        user=owner, client_secret=OLD, **kwargs
    )
    return application


def _owner(application: PartnerApplication) -> User:
    owner = application.user
    assert isinstance(owner, User)
    return owner


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _events(application: PartnerApplication) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
        )
    )


def _tokens(application: PartnerApplication) -> None:
    """One access token with a refresh token, as a partner would hold."""
    owner = _owner(application)
    access = AccessToken.objects.create(
        application=application,
        user=owner,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=timezone.now() + timedelta(hours=1),
        scope="ratings:read",
    )
    RefreshToken.objects.create(
        application=application,
        user=owner,
        token="",
        token_checksum=secrets.token_hex(32),
        access_token=access,
    )


def _iso(value: datetime) -> str:
    text: str = DjangoJSONEncoder().default(value)
    return text


# Rotation.


def test_rotation_returns_a_new_secret_stored_only_hashed() -> None:
    application = _owned()
    old_hash = _stored(application).client_secret

    rotated = rotate_client_secret(
        actor=_owner(application), client_id=application.client_id
    )

    stored = _stored(application)
    assert rotated.client_secret not in {OLD, ""}
    assert rotated.client_secret != stored.client_secret
    assert check_password(rotated.client_secret, stored.client_secret)
    assert stored.previous_client_secret == old_hash
    assert check_password(OLD, stored.previous_client_secret)
    assert rotated.application.pk == application.pk


def test_rotation_keeps_the_old_secret_for_the_overlap() -> None:
    application = _owned()
    before = timezone.now()

    rotated = rotate_client_secret(
        actor=_owner(application), client_id=application.client_id
    )

    stored = _stored(application)
    expires = stored.previous_client_secret_expires_at
    assert expires is not None
    assert (
        before + timedelta(hours=24) <= expires <= timezone.now() + timedelta(hours=24)
    )
    assert rotated.previous_secret_expires_at == expires
    assert stored.previous_secret_matches(OLD, now=timezone.now())
    assert not stored.previous_secret_matches(OLD, now=expires)


@override_settings(PARTNER_CLIENT_SECRET_OVERLAP_HOURS=0)
def test_an_overlap_of_zero_ends_the_old_secret_at_rotation() -> None:
    application = _owned()

    rotated = rotate_client_secret(
        actor=_owner(application), client_id=application.client_id
    )

    stored = _stored(application)
    assert rotated.previous_secret_expires_at is None
    assert stored.previous_client_secret == ""
    assert stored.previous_client_secret_expires_at is None


def test_a_second_rotation_keeps_only_the_latest_previous_secret() -> None:
    application = _owned()
    owner = _owner(application)
    first = rotate_client_secret(actor=owner, client_id=application.client_id)

    rotate_client_secret(actor=owner, client_id=application.client_id)

    stored = _stored(application)
    now = timezone.now()
    assert stored.previous_secret_matches(first.client_secret, now=now)
    assert not stored.previous_secret_matches(OLD, now=now)


def test_rotation_keeps_existing_tokens() -> None:
    application = approve(_owned())
    _tokens(application)

    rotate_client_secret(actor=_owner(application), client_id=application.client_id)

    assert AccessToken.objects.filter(application=application).count() == 1
    assert RefreshToken.objects.filter(
        application=application, revoked__isnull=True
    ).exists()


def test_rotation_records_one_event_with_no_secret() -> None:
    application = _owned()
    owner = _owner(application)

    rotated = rotate_client_secret(actor=owner, client_id=application.client_id)

    (event,) = _events(application)
    stored = _stored(application)
    assert stored.previous_client_secret_expires_at is not None
    assert event.action == AuditAction.OAUTH_APP_SECRET_ROTATE
    assert event.actor_user_id == owner.pk
    assert event.before == {"overlap_ends_at": None}
    assert event.after == {
        "overlap_ends_at": _iso(stored.previous_client_secret_expires_at)
    }
    text = f"{event.before}{event.after}{event.reason}"
    for value in (rotated.client_secret, OLD, stored.client_secret, application.name):
        assert value not in text


def test_a_second_rotation_records_the_earlier_overlap_before() -> None:
    application = _owned()
    owner = _owner(application)
    rotate_client_secret(actor=owner, client_id=application.client_id)
    first_end = _stored(application).previous_client_secret_expires_at
    assert first_end is not None

    rotate_client_secret(actor=owner, client_id=application.client_id)

    latest = max(_events(application), key=lambda event: event.pk)
    assert latest.before == {"overlap_ends_at": _iso(first_end)}


@pytest.mark.parametrize("state", ["unapproved", "suspended"])
def test_an_unapproved_or_suspended_application_may_rotate(state: str) -> None:
    application = _owned()
    if state == "suspended":
        approve(application)
        application.suspended_at = timezone.now()
        application.save(update_fields=["suspended_at"])

    rotated = rotate_client_secret(
        actor=_owner(application), client_id=application.client_id
    )

    assert check_password(rotated.client_secret, _stored(application).client_secret)


def test_a_revoked_application_cannot_rotate() -> None:
    application = _owned()
    application.revoked_at = timezone.now()
    application.save(update_fields=["revoked_at"])
    stored_before = _stored(application).client_secret

    with pytest.raises(Conflict) as raised:
        rotate_client_secret(actor=_owner(application), client_id=application.client_id)

    assert raised.value.code == ConflictCode.APPLICATION_REVOKED
    assert _stored(application).client_secret == stored_before
    assert not _events(application)


def test_an_owner_without_mfa_cannot_rotate() -> None:
    application = _owned(mfa=False)
    stored_before = _stored(application).client_secret

    with pytest.raises(MFANeeded):
        rotate_client_secret(actor=_owner(application), client_id=application.client_id)

    assert _stored(application).client_secret == stored_before
    assert not _events(application)


@pytest.mark.parametrize("client_id", ["unknown-made-up-id", "", "x" * 256, "a\x00b"])
def test_an_unknown_or_malformed_client_id_is_not_found(client_id: str) -> None:
    owner = UserFactory.create(mfa=True)

    with pytest.raises(NotFound):
        rotate_client_secret(actor=owner, client_id=client_id)


def test_another_accounts_application_is_not_found() -> None:
    application = _owned()
    stored_before = _stored(application).client_secret

    with pytest.raises(NotFound):
        rotate_client_secret(
            actor=UserFactory.create(mfa=True), client_id=application.client_id
        )

    assert _stored(application).client_secret == stored_before
    assert not _events(application)


def test_an_inactive_owner_is_not_found() -> None:
    application = _owned()
    owner = _owner(application)
    owner.is_active = False
    owner.save(update_fields=["is_active"])

    with pytest.raises(NotFound):
        rotate_client_secret(actor=owner, client_id=application.client_id)

    assert not _events(application)


# Revoking the previous secret.


def _rotated() -> tuple[PartnerApplication, str]:
    application = approve(_owned())
    rotated = rotate_client_secret(
        actor=_owner(application), client_id=application.client_id
    )
    return application, rotated.client_secret


def test_revoking_ends_the_previous_secret_at_once() -> None:
    application, new = _rotated()

    revoke_previous_client_secret(
        actor=_owner(application), client_id=application.client_id
    )

    stored = _stored(application)
    assert stored.previous_client_secret == ""
    assert stored.previous_client_secret_expires_at is None
    assert not stored.previous_secret_matches(OLD, now=timezone.now())
    assert check_password(new, stored.client_secret)


def test_revoking_ends_every_token_of_the_application() -> None:
    application, _ = _rotated()
    _tokens(application)

    ended = revoke_previous_client_secret(
        actor=_owner(application), client_id=application.client_id
    )

    assert ended == 2
    assert not AccessToken.objects.filter(application=application).exists()
    assert not RefreshToken.objects.filter(
        application=application, revoked__isnull=True
    ).exists()
    assert RefreshToken.objects.filter(application=application).count() == 1


def test_revoking_records_one_event_with_the_tokens_ended() -> None:
    application, new = _rotated()
    owner = _owner(application)
    expires = _stored(application).previous_client_secret_expires_at
    assert expires is not None
    _tokens(application)

    revoke_previous_client_secret(actor=owner, client_id=application.client_id)

    event = AuditEvent.objects.get(
        action=AuditAction.OAUTH_APP_SECRET_REVOKE,
        target_content_type=ContentType.objects.get_for_model(PartnerApplication),
        target_object_id=str(application.pk),
    )
    assert event.actor_user_id == owner.pk
    assert event.before == {"overlap_ends_at": _iso(expires)}
    assert event.after == {"overlap_ends_at": None, "credentials_ended": 2}
    text = f"{event.before}{event.after}{event.reason}"
    for value in (new, OLD, _stored(application).client_secret):
        assert value not in text


def test_revoking_with_no_previous_secret_conflicts() -> None:
    application = approve(_owned())
    _tokens(application)

    with pytest.raises(Conflict) as raised:
        revoke_previous_client_secret(
            actor=_owner(application), client_id=application.client_id
        )

    assert raised.value.code == ConflictCode.NO_PREVIOUS_SECRET
    assert str(raised.value) == NO_PREVIOUS_SECRET_MESSAGE
    assert AccessToken.objects.filter(application=application).count() == 1
    assert not _events(application)


def test_revoking_an_expired_previous_secret_conflicts() -> None:
    application = approve(_owned())
    application.previous_client_secret = make_password(OLD)
    application.previous_client_secret_expires_at = timezone.now() - timedelta(
        seconds=1
    )
    application.save(update_fields=list(SECRET_ROTATION_FIELDS))

    with pytest.raises(Conflict) as raised:
        revoke_previous_client_secret(
            actor=_owner(application), client_id=application.client_id
        )

    assert raised.value.code == ConflictCode.NO_PREVIOUS_SECRET
    assert not _events(application)


def test_revoking_on_a_revoked_application_conflicts() -> None:
    application = _owned()
    application.revoked_at = timezone.now()
    application.save(update_fields=["revoked_at"])

    with pytest.raises(Conflict) as raised:
        revoke_previous_client_secret(
            actor=_owner(application), client_id=application.client_id
        )

    assert raised.value.code == ConflictCode.APPLICATION_REVOKED


def test_revoking_needs_mfa() -> None:
    application = _owned(mfa=False)

    with pytest.raises(MFANeeded):
        revoke_previous_client_secret(
            actor=_owner(application), client_id=application.client_id
        )


def test_revoking_another_accounts_previous_secret_is_not_found() -> None:
    application, _ = _rotated()
    events_before = len(_events(application))

    with pytest.raises(NotFound):
        revoke_previous_client_secret(
            actor=UserFactory.create(mfa=True), client_id=application.client_id
        )

    assert _stored(application).previous_client_secret != ""
    assert len(_events(application)) == events_before


# Locks.


@pytest.mark.parametrize("call", [rotate_client_secret, revoke_previous_client_secret])
def test_the_account_is_held_before_the_application_is_locked(
    call: Callable[..., object],
) -> None:
    application, _ = _rotated()

    with CaptureQueriesContext(connection) as queries:
        call(actor=_owner(application), client_id=application.client_id)

    sql = [query["sql"] for query in queries.captured_queries]
    held = next(
        index for index, text in enumerate(sql) if text.endswith("FOR KEY SHARE")
    )
    locked = next(
        index
        for index, text in enumerate(sql)
        if "partners_partnerapplication" in text and text.endswith("FOR UPDATE")
    )
    assert held < locked
