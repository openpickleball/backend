"""The Partner Application admin's review actions (issue #29).

Six actions run the approval service: approve (with a Scope Set),
reject, suspend, unsuspend, revoke, and set Scope Set. Each needs a typed
reason and ``partners.review_partnerapplication``, which the Moderator
group holds. A refused application gets a warning by its client id with
fixed text, while the rest of the selection goes through. Made-up data
only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners.admin import (
    BLANK_REVIEW_REASON,
    SCOPE_SET_PROBLEM,
    PartnerApplicationAdmin,
)
from apps.partners.approval import CONFLICT, SAME_MODERATOR, approve_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    review_versions,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:partners_partnerapplication_changelist"
CHANGE = "admin:partners_partnerapplication_change"
REASON = "Made-up review reason."
NAME = "Made-up Zqxj Review App"
ACTIONS = {
    "approve_selected",
    "reject_selected",
    "suspend_selected",
    "unsuspend_selected",
    "revoke_selected",
    "set_scope_set_selected",
}


def _moderator() -> "_User":
    account: _User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: "_User") -> Client:
    client = Client()
    client.force_login(account)
    return client


def _run(
    client: Client,
    action: str,
    applications: list[PartnerApplication],
    *,
    reason: str | None = REASON,
    scope_set: str | None = ScopeSet.SUBMITTER,
) -> list[str]:
    data: dict[str, Any] = {
        "action": action,
        "_selected_action": [str(app.pk) for app in applications],
        **review_versions(applications),
    }
    if reason is not None:
        data["reason"] = reason
    if scope_set is not None:
        data["scope_set"] = scope_set
    response = client.post(reverse(CHANGELIST), data, follow=True)
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _owned(**kwargs: Any) -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer(), name=NAME, **kwargs)


def _approved(scope_set: ScopeSet = ScopeSet.SUBMITTER) -> PartnerApplication:
    application = _owned()
    approve_application(
        application, actor=reviewer(), scope_set=scope_set, reason=REASON
    )
    return application


def _actions(client: Client) -> set[str]:
    response = client.get(reverse(CHANGELIST))
    assert response.status_code == 200
    form = response.context["action_form"]
    if form is None:
        return set()
    choices = form.fields["action"].choices
    return {name for name, _label in choices}


def test_a_moderator_sees_the_review_actions() -> None:
    assert _actions(_client(_moderator())) >= ACTIONS


def _viewer() -> "_User":
    """Staff who may view applications, and nothing more."""
    account: _User = UserFactory.create(is_staff=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="partners", codename="view_partnerapplication"
        )
    )
    return account


def test_staff_without_the_permission_see_none() -> None:
    assert not ACTIONS & _actions(_client(_viewer()))


def test_the_changelist_has_a_reason_box_and_a_scope_set_select() -> None:
    _owned()

    page = _client(_moderator()).get(reverse(CHANGELIST)).content.decode()

    assert 'name="reason"' in page
    assert 'name="scope_set"' in page


def test_approve_with_a_reason_and_a_scope_set() -> None:
    application = _owned()

    messages = _run(_client(_moderator()), "approve_selected", [application])

    assert messages == ["1 application(s) approved."]
    stored = _stored(application)
    assert stored.is_approved
    assert stored.scope_set == ScopeSet.SUBMITTER
    event = AuditEvent.objects.get(action=AuditAction.OAUTH_APP_APPROVE)
    assert event.reason == REASON


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_a_blank_reason_changes_nothing(reason: str | None) -> None:
    application = _owned()

    messages = _run(
        _client(_moderator()), "approve_selected", [application], reason=reason
    )

    assert messages == [BLANK_REVIEW_REASON]
    assert _stored(application).approved_at is None


@pytest.mark.parametrize("scope_set", [None, "", "everything"])
def test_approve_needs_a_scope_set(scope_set: str | None) -> None:
    application = _owned()

    messages = _run(
        _client(_moderator()), "approve_selected", [application], scope_set=scope_set
    )

    assert messages == [SCOPE_SET_PROBLEM]
    assert _stored(application).approved_at is None


def test_a_platform_takes_two_moderators() -> None:
    application = reviewable_application(name=NAME)
    first = _moderator()

    assert _run(_client(first), "approve_selected", [application]) == [
        "1 first approval(s) recorded. A second moderator must approve."
    ]
    again = _run(_client(first), "approve_selected", [application])
    assert again == [f"{application.client_id} was not changed: {SAME_MODERATOR}"]
    assert _stored(application).approved_at is None

    assert _run(_client(_moderator()), "approve_selected", [application]) == [
        "1 application(s) approved."
    ]
    assert _stored(application).is_approved


def test_a_refusal_warns_by_client_id_and_the_rest_go_through() -> None:
    good = _owned()
    unverified = reviewable_application(organizer=OrganizerFactory.create(), name=NAME)

    messages = _run(_client(_moderator()), "approve_selected", [good, unverified])

    assert messages == [
        f"{unverified.client_id} was not changed: The owning organizer is not verified.",
        "1 application(s) approved.",
    ]
    assert all(NAME not in message for message in messages)
    assert _stored(good).is_approved
    assert _stored(unverified).approved_at is None


def test_a_member_of_the_owning_organizer_is_refused() -> None:
    application = _owned()
    moderator = _moderator()
    OrganizerMemberFactory.create(organizer=application.organizer, account=moderator)

    messages = _run(_client(moderator), "approve_selected", [application])

    assert messages == [f"{application.client_id} was not changed: {CONFLICT}"]


def test_reject() -> None:
    application = _owned()

    messages = _run(_client(_moderator()), "reject_selected", [application])

    assert messages == ["1 application(s) rejected."]
    assert AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_REJECT).exists()


def test_suspend_unsuspend_and_revoke() -> None:
    application = _approved()
    client = _client(_moderator())

    assert _run(client, "suspend_selected", [application]) == [
        "1 application(s) suspended."
    ]
    assert _stored(application).suspended_at is not None
    assert _run(client, "suspend_selected", [application]) == []

    assert _run(client, "unsuspend_selected", [application]) == [
        "1 application(s) unsuspended."
    ]
    assert _stored(application).is_approved

    assert _run(client, "revoke_selected", [application]) == [
        "1 application(s) revoked."
    ]
    stored = _stored(application)
    assert stored.revoked_at is not None
    assert not stored.is_approved


def test_approving_a_revoked_application_warns() -> None:
    application = _approved()
    client = _client(_moderator())
    _run(client, "revoke_selected", [application])

    messages = _run(client, "approve_selected", [application])

    assert messages == [
        f"{application.client_id} was not changed: "
        "This application is revoked. Revocation is permanent."
    ]


def test_set_scope_set_narrows() -> None:
    application = _approved()

    messages = _run(
        _client(_moderator()),
        "set_scope_set_selected",
        [application],
        scope_set=ScopeSet.READ_ONLY,
    )

    assert messages == ["Scope Set changed on 1 application(s)."]
    assert _stored(application).scope_set == ScopeSet.READ_ONLY


def test_the_scope_set_select_offers_results_only() -> None:
    _owned()

    page = _client(_moderator()).get(reverse(CHANGELIST)).content.decode()

    assert '<option value="results_only">Results only</option>' in page


def test_approve_with_results_only() -> None:
    application = _owned(requested_scope_set=ScopeSet.RESULTS_ONLY)

    messages = _run(
        _client(_moderator()),
        "approve_selected",
        [application],
        scope_set=ScopeSet.RESULTS_ONLY,
    )

    assert messages == ["1 application(s) approved."]
    assert _stored(application).scope_set == ScopeSet.RESULTS_ONLY


def test_set_scope_set_narrows_submitter_to_results_only() -> None:
    application = _approved()

    messages = _run(
        _client(_moderator()),
        "set_scope_set_selected",
        [application],
        scope_set=ScopeSet.RESULTS_ONLY,
    )

    assert messages == ["Scope Set changed on 1 application(s)."]
    assert _stored(application).scope_set == ScopeSet.RESULTS_ONLY


def test_set_scope_set_needs_a_scope_set() -> None:
    application = _approved()

    messages = _run(
        _client(_moderator()), "set_scope_set_selected", [application], scope_set=""
    )

    assert messages == [SCOPE_SET_PROBLEM]


def test_a_forged_action_by_a_viewer_changes_nothing() -> None:
    application = _owned()

    _run(_client(_viewer()), "approve_selected", [application])

    assert _stored(application).approved_at is None
    assert not AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_APPROVE).exists()


def test_the_change_page_shows_the_approval_check() -> None:
    application = reviewable_application(
        organizer=verified_organizer(), security_contact_email=""
    )
    superuser = UserFactory.create(is_staff=True, is_superuser=True)

    page = _client(superuser).get(reverse(CHANGE, args=[application.pk]))

    assert page.status_code == 200
    text = page.content.decode()
    assert "The application has no security contact address." in text


def test_the_approval_check_of_a_reviewable_application() -> None:
    model_admin = admin.site._registry[PartnerApplication]
    assert isinstance(model_admin, PartnerApplicationAdmin)

    assert model_admin.approval_check(_owned()) == (
        "Meets the approval rules (the sandbox check is deferred, ADR 0114)."
    )


def test_review_state_is_read_only() -> None:
    readonly = set(PartnerApplicationAdmin.readonly_fields)

    assert {
        "is_sandbox",
        "sharing_rules_accepted_at",
        "first_approved_at",
        "first_approved_by",
        "first_approved_scope_set",
        "suspended_at",
        "revoked_at",
        "approval_check",
    } <= readonly
