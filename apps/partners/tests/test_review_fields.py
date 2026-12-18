"""The review fields of a Partner Application (issue #29).

The first approval, suspension, and revocation are written only through
``update_fields`` by ``apps.partners.approval``: a full save never writes
them, a new application cannot start with them, and check constraints
keep the states consistent. ``is_approved`` means "may act now". Made-up
data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Permission
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import REVIEW_FIELDS, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

SECRET = "made-up-client-secret-for-tests-only"


@pytest.fixture
def reviewer() -> "_User":
    account: _User = UserFactory.create(is_staff=True)
    return account


def _write(application: PartnerApplication, **values: Any) -> None:
    for name, value in values.items():
        setattr(application, name, value)
    with transaction.atomic():
        application.save(update_fields=list(values))


def test_review_fields_cover_the_approval_and_state_fields() -> None:
    assert set(REVIEW_FIELDS) == {
        "approved_at",
        "approved_by",
        "scope_set",
        "first_approved_at",
        "first_approved_by",
        "first_approved_scope_set",
        "suspended_at",
        "revoked_at",
    }


def test_review_fields_are_not_editable() -> None:
    for name in REVIEW_FIELDS:
        assert not PartnerApplication._meta.get_field(name).editable


def test_sharing_rules_acceptance_is_not_editable() -> None:
    field = PartnerApplication._meta.get_field("sharing_rules_accepted_at")
    assert not field.editable


def test_registration_fields_start_empty() -> None:
    application = PartnerApplicationFactory.create()

    assert application.purpose == ""
    assert application.security_contact_email == ""
    assert application.sharing_rules_accepted_at is None
    assert application.requested_scope_set == ScopeSet.NONE


@pytest.mark.parametrize(
    "values",
    [
        {"suspended_at": timezone.now()},
        {"revoked_at": timezone.now()},
        {"first_approved_at": timezone.now()},
        {"first_approved_scope_set": ScopeSet.READ_ONLY},
    ],
)
def test_a_new_application_cannot_start_with_a_review_field(
    values: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplication.objects.create(
            name="Made-up App", client_secret=SECRET, **values
        )

    assert not PartnerApplication.objects.exists()


def test_a_new_application_cannot_start_with_a_first_approver(
    reviewer: "_User",
) -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplication.objects.create(
            name="Made-up App", client_secret=SECRET, first_approved_by=reviewer
        )


def test_a_full_save_does_not_unsuspend() -> None:
    application = approved_application()
    stale = PartnerApplication.objects.get(pk=application.pk)
    _write(application, suspended_at=timezone.now())

    stale.name = "Made-up Renamed App"
    stale.save()

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.suspended_at is not None
    assert stored.name == "Made-up Renamed App"


def test_a_full_save_does_not_write_a_first_approval(reviewer: "_User") -> None:
    application = PartnerApplicationFactory.create()
    application.first_approved_at = timezone.now()
    application.first_approved_by = reviewer
    application.first_approved_scope_set = ScopeSet.READ_ONLY
    application.revoked_at = timezone.now()

    application.save()

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.first_approved_at is None
    assert stored.first_approved_by is None
    assert stored.first_approved_scope_set == ScopeSet.NONE
    assert stored.revoked_at is None


def test_is_approved_is_false_while_suspended() -> None:
    application = approved_application()
    _write(application, suspended_at=timezone.now())

    assert not application.is_approved


def test_is_approved_is_false_once_revoked() -> None:
    application = PartnerApplicationFactory.create()
    _write(application, revoked_at=timezone.now())

    assert not application.is_approved


def test_is_approved_while_approved_and_not_suspended() -> None:
    assert approved_application().is_approved


def test_a_half_first_approval_is_refused(reviewer: "_User") -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError):
        _write(application, first_approved_at=timezone.now())


def test_a_first_approval_needs_its_scope_set(reviewer: "_User") -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError):
        _write(
            application,
            first_approved_at=timezone.now(),
            first_approved_by=reviewer,
        )


def test_a_first_approval_scope_set_needs_a_first_approval() -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError):
        _write(application, first_approved_scope_set=ScopeSet.READ_ONLY)


def test_a_whole_first_approval_is_accepted(reviewer: "_User") -> None:
    application = PartnerApplicationFactory.create()

    _write(
        application,
        first_approved_at=timezone.now(),
        first_approved_by=reviewer,
        first_approved_scope_set=ScopeSet.SUBMITTER,
    )

    assert application.first_approved_scope_set == ScopeSet.SUBMITTER


@pytest.mark.parametrize("field", ["first_approved_scope_set", "requested_scope_set"])
def test_an_unknown_scope_set_is_refused(field: str) -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        PartnerApplication.objects.filter(pk=application.pk).update(
            **{field: "everything"}
        )


def test_an_unknown_held_scope_set_is_refused() -> None:
    application = approved_application()

    with pytest.raises(IntegrityError), transaction.atomic():
        PartnerApplication.objects.filter(pk=application.pk).update(
            scope_set="everything"
        )


def test_suspension_needs_approval() -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError):
        _write(application, suspended_at=timezone.now())


def test_a_revoked_application_cannot_stay_approved() -> None:
    application = approved_application()

    with pytest.raises(IntegrityError):
        _write(application, revoked_at=timezone.now())


def test_a_revoked_application_cannot_keep_a_first_approval(
    reviewer: "_User",
) -> None:
    application = PartnerApplicationFactory.create()
    _write(
        application,
        first_approved_at=timezone.now(),
        first_approved_by=reviewer,
        first_approved_scope_set=ScopeSet.READ_ONLY,
    )

    with pytest.raises(IntegrityError):
        _write(application, revoked_at=timezone.now())


def test_the_review_permission_exists() -> None:
    assert Permission.objects.filter(
        content_type__app_label="partners", codename="review_partnerapplication"
    ).exists()
