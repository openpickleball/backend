"""AI assistants in the Partner Application admin (issue #942, ADR 0159).

Two actions mark an application as an assistant and back, through the
approval service, with a typed reason. An assistant is approved with the
Scope Set left blank, its client type and requested Scope Set are
read-only, and a form from before the mark is refused. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners.admin import (
    BLANK_REVIEW_REASON,
    MEETS_LINKING_RULES,
    MEETS_RULES,
    SCOPE_SET_PROBLEM,
)
from apps.partners.approval import (
    ASSISTANT_NO_SCOPE_SET,
    ASSISTANT_SETTLED,
    CHANGED_SINCE_REVIEW,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.admin_overlap import (
    change_url,
    commit_before_save,
    form_data,
    staff_client,
    stored_row,
)
from apps.partners.tests.factories import (
    approved_application,
    assistant_application,
    mark_assistant,
    review_versions,
    reviewable_application,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:partners_partnerapplication_changelist"
REASON = "Made-up review reason."
MARK, UNMARK = "mark_assistant_selected", "unmark_assistant_selected"


def _moderator_client() -> Client:
    account: _User = UserFactory.create(is_staff=True, mfa=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client = Client()
    client.force_login(account)
    return client


def _owned(**kwargs: Any) -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer(), **kwargs)


def _assistant() -> PartnerApplication:
    return assistant_application(approved=False, organizer=verified_organizer())


def _run(
    action: str,
    *applications: PartnerApplication,
    client: Client | None = None,
    reason: str = REASON,
    scope_set: str = "",
    versions: dict[str, str] | None = None,
) -> list[str]:
    response = (client or _moderator_client()).post(
        reverse(CHANGELIST),
        {
            "action": action,
            "_selected_action": [str(app.pk) for app in applications],
            "reason": reason,
            "scope_set": scope_set,
            **(review_versions(list(applications)) if versions is None else versions),
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


# The mark.


def test_a_moderator_marks_and_unmarks() -> None:
    application = _owned()

    assert _run(MARK, application) == ["1 application(s) marked as an AI assistant."]
    assert _stored(application).is_assistant

    messages = _run(UNMARK, application)

    assert messages == ["1 application(s) marked as not an AI assistant."]
    assert not _stored(application).is_assistant
    # The service's events, and no second one from the admin.
    events = AuditEvent.objects.filter(
        target_content_type=ContentType.objects.get_for_model(PartnerApplication),
        target_object_id=str(application.pk),
    )
    assert [event.action for event in events] == [AuditAction.OAUTH_APP_ASSISTANT] * 2
    assert not AuditEvent.objects.filter(action=AuditAction.ADMIN_ACTION).exists()


@pytest.mark.parametrize("action", [MARK, UNMARK])
def test_the_mark_needs_a_reason(action: str) -> None:
    application = _owned() if action == MARK else _assistant()

    assert _run(action, application, reason=" ") == [BLANK_REVIEW_REASON]

    assert _stored(application).is_assistant is (action == UNMARK)


def test_a_refused_mark_warns_and_the_rest_go_through() -> None:
    approved, application = approved_application(), _owned()

    messages = _run(MARK, approved, application)

    assert f"{approved.client_id} was not changed: {ASSISTANT_SETTLED}" in messages
    assert not _stored(approved).is_assistant
    assert _stored(application).is_assistant


@pytest.mark.parametrize("action", [MARK, UNMARK])
def test_staff_who_cannot_review_cannot_mark(action: str) -> None:
    account = UserFactory.create(is_staff=True, mfa=True)
    account.user_permissions.set(
        Permission.objects.filter(
            content_type__app_label="partners",
            codename__in=["view_partnerapplication", "change_partnerapplication"],
        )
    )
    client = Client()
    client.force_login(account)
    application = _owned() if action == MARK else _assistant()

    _run(action, application, client=client)

    assert _stored(application).is_assistant is (action == UNMARK)


# Approval.


def test_an_assistant_is_approved_with_the_scope_set_left_blank() -> None:
    application = _assistant()

    assert _run("approve_selected", application) == ["1 application(s) approved."]

    assert _stored(application).is_approved


def test_a_mixed_selection_warns_only_for_the_rows_that_need_a_set() -> None:
    assistant, platform = _assistant(), _owned()

    messages = _run("approve_selected", assistant, platform)

    assert _stored(assistant).is_approved
    assert not _stored(platform).is_approved
    assert sorted(messages) == sorted(
        [
            f"{platform.client_id} was not changed: {SCOPE_SET_PROBLEM}",
            "1 application(s) approved.",
        ]
    )


def test_a_mixed_selection_with_a_set_warns_only_for_the_assistant() -> None:
    assistant, platform = _assistant(), _owned()

    messages = _run(
        "approve_selected", assistant, platform, scope_set=ScopeSet.READ_ONLY
    )

    assert not _stored(assistant).is_approved
    assert _stored(platform).scope_set == ScopeSet.READ_ONLY
    assert (
        f"{assistant.client_id} was not changed: {ASSISTANT_NO_SCOPE_SET}" in messages
    )


def test_without_an_assistant_a_blank_set_gets_one_warning() -> None:
    applications = [_owned(), _owned()]

    assert _run("approve_selected", *applications) == [SCOPE_SET_PROBLEM]


def test_an_unknown_set_is_never_read_as_blank() -> None:
    application = _assistant()

    messages = _run("approve_selected", application, scope_set="players:read")

    assert messages == [SCOPE_SET_PROBLEM]
    assert not _stored(application).is_approved


def test_a_list_that_showed_the_other_kind_cannot_approve() -> None:
    application = _owned()
    versions = review_versions([application])
    mark_assistant(application)

    messages = _run("approve_selected", application, versions=versions)

    assert messages == [
        f"{application.client_id} was not changed: {CHANGED_SINCE_REVIEW}"
    ]
    assert not _stored(application).is_approved


# The pages.


def test_the_list_shows_and_filters_assistants() -> None:
    assistant, platform = _assistant(), _owned()
    client = _moderator_client()

    page = client.get(reverse(CHANGELIST), {"is_assistant__exact": "1"})

    assert page.status_code == 200
    assert list(page.context["cl"].queryset) == [assistant]
    assert platform.client_id not in page.content.decode()
    assert "column-is_assistant" in page.content.decode()


def test_an_assistants_client_type_and_requested_set_are_read_only() -> None:
    client = staff_client()

    assistant = client.get(change_url(_assistant())).context["adminform"].form
    platform = client.get(change_url(_owned())).context["adminform"].form

    assert not {"is_assistant", "client_type", "requested_scope_set"} & set(
        assistant.fields
    )
    assert {"client_type", "requested_scope_set"} <= set(platform.fields)
    assert "is_assistant" not in platform.fields


def test_the_checks_read_an_assistants_rules() -> None:
    client = staff_client()

    page = client.get(change_url(_assistant())).content.decode()
    approved = client.get(change_url(assistant_application(linking=False)))

    assert MEETS_RULES in page
    assert MEETS_LINKING_RULES in approved.content.decode()


def test_an_edit_of_an_assistant_keeps_what_it_is() -> None:
    application = _assistant()
    client = staff_client()

    response = client.post(
        change_url(application),
        {
            **form_data(client, application),
            "name": "Made-up Renamed Assistant",
            "client_type": "confidential",
            "requested_scope_set": ScopeSet.SUBMITTER,
        },
    )

    assert response.status_code == 302
    row = stored_row(application)
    assert row["name"] == "Made-up Renamed Assistant"
    assert (row["is_assistant"], row["client_type"]) == (True, "public")
    assert row["requested_scope_set"] == ""


def test_a_form_from_before_the_mark_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """403, writing nothing, not a constraint error."""
    application = _owned()
    client = staff_client()
    data = form_data(client, application)
    commit_before_save(monkeypatch, application, lambda: mark_assistant(application))
    before = stored_row(application)

    response = client.post(change_url(application), {**data, "name": "Made-up Other"})

    assert response.status_code == 403
    assert stored_row(application) == before
