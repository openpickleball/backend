"""The direct approval fields on a Partner Application (issue #554).

An approved application with direct authority may record matches with no
Event (ADR 0128). Only ``apps.partners.approval`` writes the direct
fields, through ``update_fields``: a new application cannot start with
them, a full save never writes them, and check constraints keep each
pair together, the approval and a pending first one apart, and both on
an application with production approval or a revoked one. Made-up data
only.
"""

from typing import Any

import pytest
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from apps.accounts.deletion import delete_account, is_deleted_email
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import DIRECT_FIELDS, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
)

pytestmark = pytest.mark.django_db

FIELDS = {
    "direct_approved_at",
    "direct_approved_by",
    "direct_first_approved_at",
    "direct_first_approved_by",
    "direct_trial_ended_at",
}


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _write(application: PartnerApplication, **values: Any) -> None:
    for name, value in values.items():
        setattr(application, name, value)
    with transaction.atomic():
        application.save(update_fields=list(values))


def _approval() -> dict[str, Any]:
    return {
        "direct_approved_at": timezone.now(),
        "direct_approved_by": UserFactory.create(),
    }


def _first() -> dict[str, Any]:
    return {
        "direct_first_approved_at": timezone.now(),
        "direct_first_approved_by": UserFactory.create(),
    }


def test_the_direct_fields() -> None:
    assert set(DIRECT_FIELDS) == FIELDS
    for name in DIRECT_FIELDS:
        field = PartnerApplication._meta.get_field(name)
        assert not field.editable
        assert field.null


@pytest.mark.parametrize("name", ["direct_approved_by", "direct_first_approved_by"])
def test_the_approver_links_protect_with_a_fixed_message(name: str) -> None:
    field = PartnerApplication._meta.get_field(name)
    assert isinstance(field, models.ForeignKey)
    assert field.remote_field.on_delete is models.PROTECT
    assert field.error_messages["invalid"] == "Choose an existing account."


@pytest.mark.parametrize("name", ["direct_approved_at", "direct_first_approved_at"])
def test_a_new_application_cannot_start_with_a_direct_approval(name: str) -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplication.objects.create(
            name="Made-up App",
            client_secret="made-up-client-secret-for-tests-only",
            **{name: timezone.now()},
        )


@pytest.mark.parametrize("name", ["direct_approved_by", "direct_first_approved_by"])
def test_a_new_application_cannot_start_with_a_direct_approver(name: str) -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplication.objects.create(
            name="Made-up App",
            client_secret="made-up-client-secret-for-tests-only",
            **{name: UserFactory.create()},
        )


def test_a_full_save_never_writes_the_direct_fields() -> None:
    application = approved_application()
    stale = _stored(application)
    _write(application, **_approval())

    stale.name = "Made-up Renamed App"
    stale.save()

    stored = _stored(application)
    assert stored.direct_approved_at is not None
    assert stored.direct_approved_by_id is not None
    assert stored.name == "Made-up Renamed App"


def test_a_full_save_cannot_grant_direct_authority() -> None:
    application = approved_application()
    for name, value in {**_approval(), **_first()}.items():
        setattr(application, name, value)

    application.save()

    stored = _stored(application)
    assert stored.direct_approved_at is None
    assert stored.direct_first_approved_at is None


@pytest.mark.parametrize(
    "values",
    [
        {"direct_approved_at": "now"},
        {"direct_approved_by": "account"},
        {"direct_first_approved_at": "now"},
        {"direct_first_approved_by": "account"},
    ],
)
def test_a_half_direct_approval_is_refused(values: dict[str, str]) -> None:
    application = approved_application()
    written = {
        name: timezone.now() if kind == "now" else UserFactory.create()
        for name, kind in values.items()
    }

    with pytest.raises(IntegrityError):
        _write(application, **written)


def test_an_approval_and_a_pending_first_one_never_both_exist() -> None:
    application = approved_application()

    with pytest.raises(IntegrityError):
        _write(application, **_approval(), **_first())


@pytest.mark.parametrize("values", [_approval, _first])
def test_a_direct_approval_needs_production_approval(values: Any) -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError):
        _write(application, **values())


@pytest.mark.parametrize("values", [_approval, _first])
def test_a_revoked_application_keeps_its_direct_approval(values: Any) -> None:
    application = approved_application(ScopeSet.SUBMITTER)
    _write(application, **values())

    _write(
        application,
        revoked_at=timezone.now(),
        approved_at=None,
        approved_by=None,
        scope_set=ScopeSet.NONE,
    )

    stored = _stored(application)
    assert stored.revoked_at is not None
    assert (stored.direct_approved_at or stored.direct_first_approved_at) is not None


@pytest.mark.parametrize("values", [_approval, _first])
def test_account_deletion_keeps_a_direct_approver_as_a_cleared_row(
    values: Any,
) -> None:
    application = approved_application()
    written = values()
    _write(application, **written)
    (approver,) = [value for value in written.values() if hasattr(value, "pk")]

    deletion = delete_account(approver, actor=approver)

    assert deletion.account_kept is True
    kept = type(approver).objects.get(pk=approver.pk)
    assert not kept.is_active
    assert is_deleted_email(kept.email)
    stored = _stored(application)
    assert approver.pk in {
        stored.direct_approved_by_id,
        stored.direct_first_approved_by_id,
    }
