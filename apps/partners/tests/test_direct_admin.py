"""The admin's direct submission actions and check line (issue #554).

Two actions run ``approve_direct`` and ``withdraw_direct`` with a typed
reason, shown only with the review permission; each refusal warns by
``client_id`` with fixed text. The change page shows the direct fields
read-only and a "Direct submission check" line, and the name is
read-only once a direct approval or a pending first one exists. Made-up
data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.contrib.messages import get_messages
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners.admin import (
    DIRECT_APPROVED,
    DIRECT_FIRST_RECORDED,
    DIRECT_NAME_REMINDER,
    DIRECT_READY,
    PartnerApplicationAdmin,
)
from apps.partners.approval import (
    DIRECT_NEEDS_APPROVAL,
    DIRECT_NEEDS_MATCHES_WRITE,
    DIRECT_SAME_MODERATOR,
    approve_direct,
)
from apps.partners.models import DIRECT_FIELDS, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    approve,
    review_versions,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up direct submission review reason."
CHANGELIST = "admin:partners_partnerapplication_changelist"
CHANGE = "admin:partners_partnerapplication_change"
ACTIONS = {"approve_direct_selected", "withdraw_direct_selected"}


def _approved(
    scope_set: ScopeSet = ScopeSet.SUBMITTER, **kwargs: Any
) -> PartnerApplication:
    application = reviewable_application(scope_set, **kwargs)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application, scope_set)


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _moderator() -> "_User":
    account: _User = UserFactory.create(is_staff=True, mfa=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: "_User") -> Client:
    client = Client()
    client.force_login(account)
    return client


def _run(
    client: Client, action: str, applications: list[PartnerApplication]
) -> list[str]:
    response = client.post(
        reverse(CHANGELIST),
        {
            "action": action,
            "_selected_action": [str(app.pk) for app in applications],
            "reason": REASON,
            **review_versions(applications),
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _model_admin() -> PartnerApplicationAdmin:
    model_admin = admin.site._registry[PartnerApplication]
    assert isinstance(model_admin, PartnerApplicationAdmin)
    return model_admin


@pytest.mark.parametrize("owned", [False, True])
def test_two_moderators_approve_and_one_withdraws(owned: bool) -> None:
    application = _approved(organizer=verified_organizer()) if owned else _approved()
    first = _client(_moderator())

    messages = _run(first, "approve_direct_selected", [application])

    assert _stored(application).direct_first_approved_at is not None
    assert any("second moderator" in message for message in messages)

    messages = _run(first, "approve_direct_selected", [application])

    assert (
        f"{application.client_id} was not changed: {DIRECT_SAME_MODERATOR}" in messages
    )
    assert _stored(application).direct_approved_at is None

    messages = _run(_client(_moderator()), "approve_direct_selected", [application])

    assert _stored(application).direct_approved_at is not None
    assert any("approved for direct submission" in message for message in messages)

    messages = _run(_client(_moderator()), "withdraw_direct_selected", [application])

    stored = _stored(application)
    assert stored.direct_approved_at is None
    assert stored.direct_first_approved_at is None
    assert any("withdrawn from direct submission" in m for m in messages)


def test_the_admin_warns_by_client_id_and_continues() -> None:
    read_only = _approved(ScopeSet.READ_ONLY)
    unapproved = reviewable_application()
    submitter = _approved()

    messages = _run(
        _client(_moderator()),
        "approve_direct_selected",
        [read_only, unapproved, submitter],
    )

    assert (
        f"{read_only.client_id} was not changed: {DIRECT_NEEDS_MATCHES_WRITE}"
        in messages
    )
    assert f"{unapproved.client_id} was not changed: {DIRECT_NEEDS_APPROVAL}" in (
        messages
    )
    text = " ".join(messages)
    assert read_only.name not in text
    assert unapproved.name not in text
    assert _stored(submitter).direct_first_approved_at is not None
    assert _stored(read_only).direct_first_approved_at is None


def test_a_blank_reason_changes_nothing() -> None:
    application = _approved()

    response = _client(_moderator()).post(
        reverse(CHANGELIST),
        {
            "action": "approve_direct_selected",
            "_selected_action": [str(application.pk)],
            "reason": "   ",
            **review_versions([application]),
        },
        follow=True,
    )

    assert response.status_code == 200
    assert _stored(application).direct_first_approved_at is None


def test_staff_without_the_permission_see_no_direct_action() -> None:
    account: _User = UserFactory.create(is_staff=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="partners", codename="view_partnerapplication"
        )
    )

    response = _client(account).get(reverse(CHANGELIST))

    assert response.status_code == 200
    form = response.context["action_form"]
    names = (
        set() if form is None else {name for name, _ in form.fields["action"].choices}
    )
    assert not ACTIONS & names


def test_a_moderator_sees_the_direct_actions() -> None:
    response = _client(_moderator()).get(reverse(CHANGELIST))

    names = {
        name for name, _ in response.context["action_form"].fields["action"].choices
    }
    assert names >= ACTIONS


def test_the_direct_fields_are_read_only() -> None:
    readonly = set(PartnerApplicationAdmin.readonly_fields)

    assert {*DIRECT_FIELDS, "direct_check"} <= readonly


def test_the_check_line_in_each_state() -> None:
    model_admin = _model_admin()
    application = _approved()

    assert model_admin.direct_check(application) == (
        f"{DIRECT_READY} {DIRECT_NAME_REMINDER}"
    )

    approve_direct(application, actor=reviewer(), reason=REASON)
    assert model_admin.direct_check(_stored(application)) == (
        f"{DIRECT_FIRST_RECORDED} {DIRECT_NAME_REMINDER}"
    )

    approve_direct(application, actor=reviewer(), reason=REASON)
    assert model_admin.direct_check(_stored(application)) == (
        f"{DIRECT_APPROVED} {DIRECT_NAME_REMINDER}"
    )

    read_only = _approved(ScopeSet.READ_ONLY)
    assert model_admin.direct_check(read_only) == (
        f"{DIRECT_NEEDS_MATCHES_WRITE} {DIRECT_NAME_REMINDER}"
    )


def test_the_change_page_shows_the_check_line() -> None:
    application = _approved()
    superuser = UserFactory.create(is_staff=True, is_superuser=True)

    page = _client(superuser).get(reverse(CHANGE, args=[application.pk]))

    assert page.status_code == 200
    content = page.content.decode()
    assert "Direct submission check" in content
    assert DIRECT_READY in content


def _readonly(application: PartnerApplication) -> set[str]:
    request = RequestFactory().get("/")
    request.user = UserFactory.create(is_staff=True, is_superuser=True)
    return set(_model_admin().get_readonly_fields(request, _stored(application)))


def test_the_name_is_editable_before_a_direct_approval() -> None:
    assert "name" not in _readonly(_approved())


def test_the_name_is_read_only_after_a_first_approval() -> None:
    application = _approved()
    approve_direct(application, actor=reviewer(), reason=REASON)

    assert "name" in _readonly(application)


def test_the_name_is_read_only_after_an_approval() -> None:
    application = _approved()
    approve_direct(application, actor=reviewer(), reason=REASON)
    approve_direct(application, actor=reviewer(), reason=REASON)

    assert "name" in _readonly(application)


def test_a_posted_name_is_not_saved_after_a_first_approval() -> None:
    application = _approved()
    approve_direct(application, actor=reviewer(), reason=REASON)
    superuser = UserFactory.create(is_staff=True, is_superuser=True)
    client = _client(superuser)
    page = client.get(reverse(CHANGE, args=[application.pk]))
    form = page.context["adminform"].form
    data = {
        name: value
        for name, value in form.initial.items()
        if name in form.fields and value is not None
    }
    data["name"] = "Made-up Renamed App"

    response = client.post(reverse(CHANGE, args=[application.pk]), data)

    assert response.status_code == 302
    assert _stored(application).name == application.name
