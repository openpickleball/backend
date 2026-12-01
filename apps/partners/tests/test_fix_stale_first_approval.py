"""A platform's first approval counts only while its moderator still may
review (issue #29).

The second moderator completes a platform's approval. If the first
moderator has since lost the permission, MFA, or their active Account,
or is now the application's owner, the first approval no longer counts:
the second call is refused and writes nothing. Made-up data only.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from allauth.mfa.models import Authenticator
from django.contrib.auth import get_user_model

from apps.audit.models import AuditAction, AuditEvent
from apps.partners.approval import ApprovalRefused, approve_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."
# The owner approved changing this pinned text on #430 (2026-12-01):
# rejecting now closes the production access request.
STALE = (
    "The first approval no longer counts. Reject it: that closes the "
    "request, and the owner asks for production access again."
)


def _deactivate(account: "_User", application: PartnerApplication) -> None:
    get_user_model().objects.filter(pk=account.pk).update(is_active=False)


def _drop_permission(account: "_User", application: PartnerApplication) -> None:
    account.user_permissions.clear()


def _drop_mfa(account: "_User", application: PartnerApplication) -> None:
    Authenticator.objects.filter(user_id=account.pk).delete()


def _make_owner(account: "_User", application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(user_id=account.pk)


@pytest.mark.parametrize(
    "change", [_deactivate, _drop_permission, _drop_mfa, _make_owner]
)
def test_a_stale_first_approval_does_not_count(
    change: Callable[["_User", PartnerApplication], None],
) -> None:
    application = reviewable_application()
    first = reviewer()
    approve_application(
        application, actor=first, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    change(first, application)

    with pytest.raises(ApprovalRefused) as refused:
        approve_application(
            application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert str(refused.value) == STALE
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.approved_at is None
    assert stored.first_approved_by_id == first.pk
    assert AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_APPROVE).count() == 1


def test_a_first_approval_that_still_counts_completes() -> None:
    application = reviewable_application()
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert PartnerApplication.objects.get(pk=application.pk).is_approved
