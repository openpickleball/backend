"""Review findings on the review version (issue #631), round 1.

- A moderator who opened an application's change page is held to the
  version that page showed, not only the list's (the list does not show
  the redirect URIs, owner, purpose, contact, or requested Scope Set).
- A platform's pending first production approval freezes its name,
  redirect URIs, and client type, so the second moderator approves what
  the first saw.
- The version check runs under the application's row lock.
- The change page shows the stored row's version after a failed post.
- A version that is not ASCII is refused with the fixed text.

Made-up data only.
"""

import threading
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.db import transaction
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners import approval
from apps.partners.admin import PartnerApplicationAdmin
from apps.partners.models import NOT_IN_FULL_SAVE, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock
from apps.partners.tests.factories import approve, reviewable_application, reviewer

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:partners_partnerapplication_changelist"
CHANGE = "admin:partners_partnerapplication_change"
REASON = "Made-up review reason."
NAME = "Made-up Zqxj Second Round App"
RENAMED = "Made-up Zqxj Second Round Renamed"
OTHER_URI = "https://other.example.com/callback"
CHANGED_SINCE_REVIEW = (
    "The application changed after your page loaded. Reload the page and "
    "review it again."
)
FROZEN_BY_FIRST = {"name", "redirect_uris", "client_type"}


# Helpers.


def _moderator() -> "_User":
    account: _User = UserFactory.create(is_staff=True, mfa=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: "_User | None" = None) -> Client:
    client = Client()
    client.force_login(account or _moderator())
    return client


def _superuser_client() -> Client:
    return _client(UserFactory.create(is_staff=True, is_superuser=True, mfa=True))


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _state(application: PartnerApplication) -> dict[str, Any]:
    stored = _stored(application)
    return {name: getattr(stored, name) for name in NOT_IN_FULL_SAVE}


def _full_save(application: PartnerApplication, **values: Any) -> None:
    stored = _stored(application)
    for name, value in values.items():
        setattr(stored, name, value)
    stored.save()


class _FormInputs(HTMLParser):
    """The hidden inputs inside ``<form id="changelist-form">``."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.inside: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "form":
            if self.depth or values.get("id") == "changelist-form":
                self.depth += 1
            return
        if tag == "input" and values.get("type") == "hidden" and self.depth:
            self.inside[values.get("name", "")] = values.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self.depth:
            self.depth -= 1


def _list_version(client: Client, application: PartnerApplication) -> dict[str, str]:
    response = client.get(reverse(CHANGELIST))
    assert response.status_code == 200
    parser = _FormInputs()
    parser.feed(response.content.decode())
    name = f"review_version_{application.pk}"
    return {name: parser.inside[name]}


def _open_change_page(client: Client, application: PartnerApplication) -> None:
    response = client.get(reverse(CHANGE, args=[application.pk]))
    assert response.status_code == 200


def _post(
    client: Client,
    action: str,
    application: PartnerApplication,
    versions: dict[str, str],
) -> list[str]:
    response = client.post(
        reverse(CHANGELIST),
        {
            "action": action,
            "_selected_action": [str(application.pk)],
            "reason": REASON,
            **versions,
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _approved() -> PartnerApplication:
    """Organizer-owned, approved through the test shortcut, no request."""
    application = reviewable_application(organizer=verified_organizer(), name=NAME)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application, ScopeSet.SUBMITTER)


def _model_admin() -> PartnerApplicationAdmin:
    model_admin = admin.site._registry[PartnerApplication]
    assert isinstance(model_admin, PartnerApplicationAdmin)
    return model_admin


def _readonly(application: PartnerApplication) -> set[str]:
    request = RequestFactory().get("/")
    request.user = UserFactory.create(is_staff=True, is_superuser=True)
    return set(_model_admin().get_readonly_fields(request, _stored(application)))


# C1: the change page's version binds the moderator who opened it.

ACTIONS = [
    pytest.param(
        "approve_linking_selected", AuditAction.OAUTH_APP_LINKING_APPROVE, id="linking"
    ),
    pytest.param(
        "approve_direct_selected", AuditAction.OAUTH_APP_DIRECT_APPROVE, id="direct"
    ),
]


@pytest.mark.parametrize(("action", "audit"), ACTIONS)
def test_a_change_after_the_change_page_loaded_is_refused(
    action: str, audit: AuditAction
) -> None:
    application = _approved()
    client = _client()
    _open_change_page(client, application)
    _full_save(application, redirect_uris=OTHER_URI)
    versions = _list_version(client, application)
    state = _state(application)

    messages = _post(client, action, application, versions)

    assert messages == [
        f"{application.client_id} was not changed: {CHANGED_SINCE_REVIEW}"
    ]
    assert _state(application) == state
    assert not AuditEvent.objects.filter(action=audit).exists()


@pytest.mark.parametrize(("action", "audit"), ACTIONS)
def test_the_change_page_then_the_list_with_no_change_is_accepted(
    action: str, audit: AuditAction
) -> None:
    application = _approved()
    client = _client()
    _open_change_page(client, application)
    versions = _list_version(client, application)

    _post(client, action, application, versions)

    assert AuditEvent.objects.filter(action=audit).exists()


@pytest.mark.parametrize(("action", "audit"), ACTIONS)
def test_reopening_the_change_page_after_the_change_is_accepted(
    action: str, audit: AuditAction
) -> None:
    application = _approved()
    client = _client()
    _open_change_page(client, application)
    _full_save(application, redirect_uris=OTHER_URI)
    _open_change_page(client, application)
    versions = _list_version(client, application)

    _post(client, action, application, versions)

    assert AuditEvent.objects.filter(action=audit).exists()


# C2: a platform's pending first approval freezes what it approved.


def _first_approved_platform() -> PartnerApplication:
    application = reviewable_application(name=NAME)
    approval.approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    assert _stored(application).first_approved_at is not None
    return application


def test_a_pending_first_approval_makes_the_reviewed_fields_read_only() -> None:
    application = _first_approved_platform()

    assert _readonly(application) >= FROZEN_BY_FIRST


def test_an_unreviewed_platform_keeps_them_editable() -> None:
    assert not FROZEN_BY_FIRST & _readonly(reviewable_application(name=NAME))


def test_a_stale_form_cannot_change_them_after_a_first_approval() -> None:
    application = reviewable_application(name=NAME)
    client = _superuser_client()
    page = client.get(reverse(CHANGE, args=[application.pk]))
    form = page.context["adminform"].form
    data = {
        name: value
        for name, value in form.initial.items()
        if name in form.fields and value is not None
    }
    data["name"] = RENAMED
    data["redirect_uris"] = OTHER_URI
    before = _stored(application)
    approval.approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    response = client.post(reverse(CHANGE, args=[application.pk]), data)

    assert response.status_code in (302, 403)
    stored = _stored(application)
    assert stored.name == NAME
    assert stored.redirect_uris == before.redirect_uris
    assert stored.client_type == before.client_type


def test_a_rejection_makes_them_editable_again() -> None:
    application = _first_approved_platform()

    approval.reject_application(application, actor=reviewer(), reason=REASON)

    assert not FROZEN_BY_FIRST & _readonly(application)


# C3: the version is compared under the row lock.


@pytest.mark.django_db(transaction=True)
def test_a_rename_that_holds_the_row_is_seen_by_the_approval() -> None:
    """A rename that holds the row when the approval starts commits first,
    and the approval, waiting on the row lock, then compares the renamed
    row and refuses. Were the comparison made before ``_lock``, it would
    read the row as committed before the rename (the uncommitted rename is
    invisible to it), match, then wait for the lock and approve the
    renamed application."""
    # A platform: verifying an Organizer records an Audit Event, which a
    # transactional test cannot flush.
    application = approve(reviewable_application(name=NAME))
    actor = reviewer()
    seen = approval.review_version(_stored(application))
    state = _state(application)
    outcome: list[object] = []
    held = threading.Event()
    release = threading.Event()

    def rename_holding_the_row() -> None:
        with transaction.atomic():
            row = PartnerApplication.objects.select_for_update().get(pk=application.pk)
            row.name = RENAMED
            row.save()
            held.set()
            assert release.wait(timeout=20)

    renaming = in_thread(rename_holding_the_row, [])
    assert held.wait(timeout=20)
    approving = in_thread(
        lambda: approval.approve_direct(
            application, actor=actor, reason=REASON, reviewed=seen
        ),
        outcome,
    )
    # Read outside a transaction: pg_stat_activity is a snapshot per
    # transaction.
    waited = waits_on_a_lock()
    release.set()
    renaming.join(timeout=30)
    approving.join(timeout=30)

    assert waited, outcome
    assert len(outcome) == 1
    refused = outcome[0]
    assert isinstance(refused, approval.ApprovalRefused)
    assert str(refused) == CHANGED_SINCE_REVIEW
    assert _state(application) == state
    assert _stored(application).name == RENAMED


# C5: the change page shows the stored version after a failed post.


def test_a_failed_post_shows_the_stored_version() -> None:
    application = reviewable_application(name=NAME)
    client = _superuser_client()
    page = client.get(reverse(CHANGE, args=[application.pk]))
    form = page.context["adminform"].form
    data = {
        name: value
        for name, value in form.initial.items()
        if name in form.fields and value is not None
    }
    data["redirect_uris"] = "http://insecure.example.com/callback"
    unsaved = _stored(application)
    unsaved.redirect_uris = data["redirect_uris"]
    stored_code = approval.review_version(_stored(application))[:8]
    unsaved_code = approval.review_version(unsaved)[:8]
    assert stored_code != unsaved_code

    response = client.post(reverse(CHANGE, args=[application.pk]), data)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors
    content = response.content.decode()
    assert stored_code in content
    assert unsaved_code not in content


# C6: a value that is not ASCII is refused with the fixed text.


@pytest.mark.parametrize("reviewed", ["\ud800", "é" * 64, "short"])
def test_a_value_that_is_not_a_version_is_refused(reviewed: str) -> None:
    application = _approved()

    with pytest.raises(approval.ApprovalRefused) as refused:
        approval.approve_direct(
            application, actor=reviewer(), reason=REASON, reviewed=reviewed
        )

    assert str(refused.value) == CHANGED_SINCE_REVIEW
    assert _stored(application).direct_first_approved_at is None
