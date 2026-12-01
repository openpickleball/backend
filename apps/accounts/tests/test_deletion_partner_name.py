"""Account deletion clears a never-approved application's name (#430, the
owner's decision of 2026-12-01 on PR #448).

An application that was never approved keeps no name of its owner's
choosing after deletion. One a moderator approved keeps its name, even
after a revocation (which clears ``approved_at``): approval set
``is_sandbox`` to False, and nothing sets it back. Made-up data only.
"""

import pytest

from apps.accounts.deletion import delete_account
from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import approve_application, revoke_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = pytest.mark.django_db

NAME = "Made-up League Sync"
REASON = "Made-up review reason."


def _owned() -> PartnerApplication:
    return reviewable_application(
        ScopeSet.READ_ONLY, organizer=verified_organizer(), name=NAME
    )


def _delete_owner(application: PartnerApplication) -> PartnerApplication:
    owner = application.user
    assert owner is not None
    delete_account(owner, actor=owner)
    return PartnerApplication.objects.get(pk=application.pk)


def test_a_never_approved_application_loses_its_name() -> None:
    assert _delete_owner(_owned()).name == ""


def test_an_approved_application_keeps_its_name() -> None:
    application = _owned()
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    assert _delete_owner(application).name == NAME


def test_an_approved_then_revoked_application_keeps_its_name() -> None:
    application = _owned()
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )
    revoke_application(application, actor=reviewer(), reason=REASON)
    assert PartnerApplication.objects.get(pk=application.pk).approved_at is None

    assert _delete_owner(application).name == NAME
