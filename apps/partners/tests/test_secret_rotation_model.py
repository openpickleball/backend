"""The previous client secret on a Partner Application (#118).

A rotation keeps the old secret's stored hash for an overlap. Only the
rotation service writes it, through ``update_fields``: a full save of an
existing application never writes it, a new application cannot start
with it, and the database keeps the hash and its expiry together. The
previous secret matches only as a hash, and only before its expiry.
Secrets are made up.
"""

from datetime import timedelta

import pytest
from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.partners.models import SECRET_ROTATION_FIELDS, PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

OLD = "made-up-old-client-secret-for-tests"


def _with_previous(
    application: PartnerApplication, *, raw: str = OLD, hours: int = 1
) -> PartnerApplication:
    application.previous_client_secret = make_password(raw)
    application.previous_client_secret_expires_at = timezone.now() + timedelta(
        hours=hours
    )
    application.save(update_fields=list(SECRET_ROTATION_FIELDS))
    return application


def test_the_rotation_fields_are_named() -> None:
    assert SECRET_ROTATION_FIELDS == (
        "previous_client_secret",
        "previous_client_secret_expires_at",
    )


def test_a_new_application_has_no_previous_secret() -> None:
    application = PartnerApplicationFactory.create()

    application.refresh_from_db()
    assert application.previous_client_secret == ""
    assert application.previous_client_secret_expires_at is None
    assert application.previous_secret_expires_at is None


@pytest.mark.parametrize(
    "values",
    [
        {"previous_client_secret": make_password(OLD)},
        {"previous_client_secret_expires_at": timezone.now()},
    ],
)
def test_a_new_application_cannot_start_with_a_previous_secret(
    values: dict[str, object],
) -> None:
    application = PartnerApplicationFactory.build(**values)

    with pytest.raises(ValueError, match="previous client secret"):
        application.save()
    assert not PartnerApplication.objects.exists()


def test_a_stale_full_save_never_writes_the_previous_secret() -> None:
    application = _with_previous(PartnerApplicationFactory.create())
    stale = PartnerApplication.objects.get(pk=application.pk)
    application.previous_client_secret = ""
    application.previous_client_secret_expires_at = None
    application.save(update_fields=list(SECRET_ROTATION_FIELDS))

    stale.name = "Made-up Renamed App"
    stale.save()

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.name == "Made-up Renamed App"
    assert stored.previous_client_secret == ""
    assert stored.previous_client_secret_expires_at is None


def test_the_database_keeps_the_hash_and_its_expiry_together() -> None:
    application = PartnerApplicationFactory.create()
    rows = PartnerApplication.objects.filter(pk=application.pk)

    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(previous_client_secret=make_password(OLD))
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(previous_client_secret_expires_at=timezone.now())


def test_the_previous_secret_matches_before_its_expiry() -> None:
    application = _with_previous(PartnerApplicationFactory.create())

    assert application.previous_secret_matches(OLD, now=timezone.now())
    assert not application.previous_secret_matches("wrong", now=timezone.now())


def test_the_previous_secret_never_matches_at_or_after_its_expiry() -> None:
    application = _with_previous(PartnerApplicationFactory.create())
    expires = application.previous_client_secret_expires_at
    assert expires is not None

    assert not application.previous_secret_matches(OLD, now=expires)
    assert not application.previous_secret_matches(
        OLD, now=expires + timedelta(seconds=1)
    )


def test_an_expired_previous_secret_shows_no_expiry() -> None:
    application = _with_previous(PartnerApplicationFactory.create(), hours=-1)

    assert application.previous_secret_expires_at is None


def test_a_live_previous_secret_shows_its_expiry() -> None:
    application = _with_previous(PartnerApplicationFactory.create())

    assert (
        application.previous_secret_expires_at
        == application.previous_client_secret_expires_at
    )


@pytest.mark.parametrize("provided", ["", None, 123])
def test_a_blank_or_non_text_secret_never_matches(provided: object) -> None:
    application = _with_previous(PartnerApplicationFactory.create(), raw="")

    assert not application.previous_secret_matches(
        provided,  # type: ignore[arg-type]
        now=timezone.now(),
    )


def test_a_plain_text_previous_value_never_matches() -> None:
    application = PartnerApplicationFactory.create()
    PartnerApplication.objects.filter(pk=application.pk).update(
        previous_client_secret=OLD,
        previous_client_secret_expires_at=timezone.now() + timedelta(hours=1),
    )
    application.refresh_from_db()

    assert not application.previous_secret_matches(OLD, now=timezone.now())
