"""The production access request field of a Partner Application (#430).

``production_requested_at`` is written only through ``update_fields``,
by the request service and the approval service: a new application
cannot start with it, a full save never writes it, and a revoked
application holds none. Made-up data only.
"""

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.partners.models import REQUEST_FIELDS, PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def test_the_request_field_is_not_editable() -> None:
    assert REQUEST_FIELDS == ("production_requested_at",)
    field = PartnerApplication._meta.get_field("production_requested_at")
    assert not field.editable


def test_a_new_application_has_no_request_open() -> None:
    assert PartnerApplicationFactory.create().production_requested_at is None


def test_a_new_application_cannot_start_with_a_request() -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplicationFactory.create(production_requested_at=timezone.now())

    assert not PartnerApplication.objects.exists()


def test_a_full_save_does_not_write_the_request() -> None:
    application = PartnerApplicationFactory.create()
    stale = PartnerApplication.objects.get(pk=application.pk)
    application.production_requested_at = timezone.now()
    application.save(update_fields=["production_requested_at"])

    stale.save()

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.production_requested_at is not None


def test_a_full_save_does_not_open_a_request() -> None:
    application = PartnerApplicationFactory.create()
    application.production_requested_at = timezone.now()

    application.save()

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.production_requested_at is None


def test_a_revoked_application_cannot_keep_a_request() -> None:
    application = PartnerApplicationFactory.create()
    application.revoked_at = timezone.now()
    application.production_requested_at = timezone.now()

    with pytest.raises(IntegrityError), transaction.atomic():
        application.save(update_fields=["revoked_at", "production_requested_at"])
