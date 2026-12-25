"""A reviewed application's requested Scope Set stays editable (issue #29).

An application approved before #28 has no requested and no granted Scope
Set. Staff fill the requested set in the admin, then a moderator fills
the granted one with set Scope Set (criterion 8). Approval and set Scope
Set check the requested set again under the row lock, so the edit grants
nothing by itself. Made-up data only.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import (
    approve_application,
    revoke_application,
    set_scope_set,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGE = "admin:partners_partnerapplication_change"
REASON = "Made-up review reason."


def _approved_before_scope_sets() -> PartnerApplication:
    """Approved, then left as a pre-#28 row: no requested or granted set."""
    application = reviewable_application(organizer=verified_organizer())
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    PartnerApplication.objects.filter(pk=application.pk).update(
        requested_scope_set=ScopeSet.NONE, scope_set=ScopeSet.NONE
    )
    return PartnerApplication.objects.get(pk=application.pk)


def _first_approved() -> PartnerApplication:
    application = reviewable_application()
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    return application


def _revoked() -> PartnerApplication:
    application = reviewable_application()
    revoke_application(application, actor=reviewer(), reason=REASON)
    return application


def _form_fields(application: PartnerApplication) -> set[str]:
    superuser: _User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(superuser)
    response = client.get(reverse(CHANGE, args=[application.pk]))
    assert response.status_code == 200
    return set(response.context["adminform"].form.fields)


@pytest.mark.parametrize(
    "build", [_approved_before_scope_sets, _first_approved, _revoked]
)
def test_the_requested_scope_set_is_editable_once_reviewed(
    build: Callable[[], PartnerApplication],
) -> None:
    assert "requested_scope_set" in _form_fields(build())


def test_staff_fill_the_request_then_set_scope_set_fills_the_set() -> None:
    application = _approved_before_scope_sets()
    assert "requested_scope_set" in _form_fields(application)
    # What saving the change form with a requested set writes.
    application.requested_scope_set = ScopeSet.READ_ONLY
    application.save()

    changed = set_scope_set(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    assert changed is True
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.requested_scope_set == ScopeSet.READ_ONLY
    assert stored.scope_set == ScopeSet.READ_ONLY
