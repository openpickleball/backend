"""Once reviewed, an application's owner, Organizer, and requested Scope
Set are read-only in the admin (issue #29).

Otherwise staff could, for example, give a platform an Organizer, approve
it alone, then clear the Organizer. Read-only once it is approved, has a
pending first approval, or is revoked. Made-up data only.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import approve_application, revoke_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGE = "admin:partners_partnerapplication_change"
REASON = "Made-up review reason."
LOCKED = {"user", "organizer", "requested_scope_set"}


def _approved() -> PartnerApplication:
    application = reviewable_application(organizer=verified_organizer())
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    return application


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


@pytest.mark.parametrize("build", [_approved, _first_approved, _revoked])
def test_reviewed_links_are_read_only(
    build: Callable[[], PartnerApplication],
) -> None:
    assert not LOCKED & _form_fields(build())


def test_an_unreviewed_application_keeps_them_editable() -> None:
    assert _form_fields(reviewable_application()) >= LOCKED
