"""A name with a character a moderator cannot see is never approved for
direct submission (#561, ADR 0128).

Every signed-in player who may read a direct match sees the app's name,
and two moderators judge it first. An invisible or text direction
character, or a line or paragraph separator, would let the name show
differently from what they read. The rule is an approval-time rule: it
never ends an approval in force, and registration does not have it.
Made-up data only.
"""

import pytest
from allauth.account.models import EmailAddress
from django.contrib.admin.sites import site
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.matches.permissions import has_direct_authority
from apps.matches.tests.factories import grant_direct_authority
from apps.partners.admin import PartnerApplicationAdmin
from apps.partners.approval import (
    DIRECT_NAME_CHARACTERS,
    ApprovalOutcome,
    ApprovalRefused,
    approve_direct,
    direct_problem,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application, reviewer

pytestmark = pytest.mark.django_db

REASON = "Made-up direct submission review reason."
# One made-up name per kind of refused character, by its code point.
REFUSED = {
    "right-to-left override": "Wexelby\u202e Ladder",
    "right-to-left mark": "Wexelby\u200f Ladder",
    "isolate": "Wexelby\u2066 Ladder",
    "zero width space": "Wexelby\u200b Ladder",
    "zero width joiner": "Wexelby\u200d Ladder",
    "soft hyphen": "Wexel\u00adby Ladder",
    "byte order mark": "\ufeffWexelby Ladder",
    "line separator": "Wexelby\u2028Ladder",
    "paragraph separator": "Wexelby\u2029Ladder",
    "line feed": "Wexelby\nLadder",
    "next line": "Wexelby\u0085Ladder",
}


def _named(name: str) -> PartnerApplication:
    application = reviewable_application()
    application.production_requested_at = None
    application.name = name
    application.save(update_fields=["production_requested_at", "name"])
    return approve(application, ScopeSet.SUBMITTER)


@pytest.mark.parametrize("name", REFUSED.values(), ids=REFUSED.keys())
def test_the_name_is_refused_and_nothing_is_written(name: str) -> None:
    application = _named(name)
    events = AuditEvent.objects.count()

    with pytest.raises(ApprovalRefused) as error:
        approve_direct(application, actor=reviewer(), reason=REASON)

    assert str(error.value) == DIRECT_NAME_CHARACTERS
    assert name not in str(error.value)
    assert "Wexel" not in str(error.value)
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.direct_first_approved_at is None
    assert stored.direct_approved_at is None
    assert AuditEvent.objects.count() == events


def test_a_second_approval_checks_the_name_again() -> None:
    application = _named("Wexelby Ladder")
    approve_direct(application, actor=reviewer(), reason=REASON)
    PartnerApplication.objects.filter(pk=application.pk).update(
        name=REFUSED["right-to-left override"]
    )

    with pytest.raises(ApprovalRefused, match="name"):
        approve_direct(application, actor=reviewer(), reason=REASON)

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.direct_approved_at is None


@pytest.mark.parametrize(
    "name",
    ["Wexelby Ladder", "Éire Pickle & Co. (2026)", "ピックルの梯子", "سلم التصنيف"],
)
def test_visible_names_in_any_script_are_approved(name: str) -> None:
    application = _named(name)

    first = approve_direct(application, actor=reviewer(), reason=REASON)
    second = approve_direct(application, actor=reviewer(), reason=REASON)

    assert (first, second) == (
        ApprovalOutcome.FIRST_RECORDED,
        ApprovalOutcome.APPROVED,
    )


def test_an_approval_in_force_stays_in_force() -> None:
    application = grant_direct_authority(_named(REFUSED["right-to-left override"]))

    assert direct_problem(application) == DIRECT_NAME_CHARACTERS
    assert has_direct_authority(application) is True
    model_admin = site.get_model_admin(PartnerApplication)
    assert isinstance(model_admin, PartnerApplicationAdmin)
    line = str(model_admin.direct_check(application))
    assert "Would not be approved today" in line
    assert DIRECT_NAME_CHARACTERS in line
    # The name is read-only until this complete approval is withdrawn too.
    assert "Withdraw any direct submission approval, pending or complete" in line


def test_registration_still_takes_such_a_name() -> None:
    """Some scripts and joined emoji use these characters, and most apps
    never submit directly."""
    client = Client()
    account = UserFactory.create(mfa=True)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    client.force_login(account)

    response = client.post(
        "/api/v1/me/partner-applications",
        {
            "name": REFUSED["zero width joiner"],
            "purpose": "Made-up purpose.",
            "requested_scope_set": "submitter",
            "security_contact_email": "security@example.com",
            "sharing_rules_accepted": True,
        },
        content_type="application/json",
    )

    assert response.status_code == 201, response.json()
