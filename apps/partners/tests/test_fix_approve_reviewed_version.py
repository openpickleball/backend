"""A moderator approves the application they reviewed, not one changed
since their page loaded (issue #631).

The changelist shows each application's review version, a keyed digest of
the fields a full save writes, and posts it with the action. The four
approving actions (approve, unsuspend, approve Log in with OPEN, approve
for direct submission) pass it to the approval service, which compares it
under the application's row lock and refuses a mismatch with fixed text,
writing nothing. A row posted without one is refused by ``client_id``.
Made-up data only.
"""

from collections.abc import Callable
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners import approval
from apps.partners.models import NOT_IN_FULL_SAVE, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application, reviewer

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:partners_partnerapplication_changelist"
CHANGE = "admin:partners_partnerapplication_change"
REASON = "Made-up review reason."
NAME = "Made-up Zqxj Reviewed App"
RENAMED = "Made-up Zqxj Renamed App"
OTHER_URI = "https://other.example.com/callback"
CHANGED_SINCE_REVIEW = (
    "The application changed after your page loaded. Reload the page and "
    "review it again."
)
NO_REVIEW_VERSION = (
    "Its review version was not posted. Run the action from the list, "
    "where the review version is shown."
)


# Helpers.


def _moderator() -> "_User":
    account: _User = UserFactory.create(is_staff=True, mfa=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: "_User | None" = None) -> Client:
    client = Client()
    client.force_login(account or _moderator())
    return client


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _state(application: PartnerApplication) -> dict[str, Any]:
    """The stored review, request, linking, and direct fields."""
    stored = _stored(application)
    return {name: getattr(stored, name) for name in NOT_IN_FULL_SAVE}


def _rename(application: PartnerApplication, **values: Any) -> None:
    """A full save of the stored row, as staff saving the change page."""
    stored = _stored(application)
    for name, value in values.items():
        setattr(stored, name, value)
    stored.save()


class _ChangelistInputs(HTMLParser):
    """The hidden inputs inside ``<form id="changelist-form">``."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.inside: dict[str, str] = {}
        self.outside: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "form":
            if self.depth or values.get("id") == "changelist-form":
                self.depth += 1
            return
        if tag == "input" and values.get("type") == "hidden":
            target = self.inside if self.depth else self.outside
            target[values.get("name", "")] = values.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self.depth:
            self.depth -= 1


def _page_inputs(client: Client) -> _ChangelistInputs:
    response = client.get(reverse(CHANGELIST))
    assert response.status_code == 200
    parser = _ChangelistInputs()
    parser.feed(response.content.decode())
    return parser


def _page_versions(
    client: Client, applications: list[PartnerApplication]
) -> dict[str, str]:
    """Each application's review version, read from the changelist form."""
    inside = _page_inputs(client).inside
    names = [f"review_version_{app.pk}" for app in applications]
    assert all(name in inside for name in names)
    return {name: inside[name] for name in names}


def _post(
    client: Client,
    action: str,
    applications: list[PartnerApplication],
    versions: dict[str, str],
    **extra: str,
) -> list[str]:
    data: dict[str, Any] = {
        "action": action,
        "_selected_action": [str(app.pk) for app in applications],
        "reason": REASON,
        **versions,
        **extra,
    }
    response = client.post(reverse(CHANGELIST), data, follow=True)
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def _owned() -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer(), name=NAME)


def _approved() -> PartnerApplication:
    """Approved through the test shortcut, with no request open."""
    application = _owned()
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application, ScopeSet.SUBMITTER)


def _suspended() -> PartnerApplication:
    application = _owned()
    approval.approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    approval.suspend_application(application, actor=reviewer(), reason=REASON)
    return application


# review_version.


def test_the_version_is_stable_across_loads() -> None:
    application = _owned()

    assert approval.review_version(_stored(application)) == approval.review_version(
        _stored(application)
    )
    assert len(approval.review_version(application)) >= 32


@pytest.mark.parametrize(
    "change",
    [
        {"name": RENAMED},
        {"redirect_uris": OTHER_URI},
        {"client_type": PartnerApplication.CLIENT_PUBLIC},
        {"purpose": "Made-up other purpose."},
        {"security_contact_email": "other@example.com"},
        {"requested_scope_set": ScopeSet.READ_ONLY},
    ],
)
def test_the_version_changes_with_a_reviewed_field(change: dict[str, Any]) -> None:
    application = _owned()
    before = approval.review_version(_stored(application))

    _rename(application, **change)

    assert approval.review_version(_stored(application)) != before


def test_the_version_changes_with_the_owner_organizer_and_rules_date() -> None:
    application = _owned()
    before = approval.review_version(_stored(application))
    stored = _stored(application)

    stored.user = UserFactory.create(mfa=True)
    assert approval.review_version(stored) != before
    stored = _stored(application)
    stored.organizer = verified_organizer()
    assert approval.review_version(stored) != before
    stored = _stored(application)
    stored.sharing_rules_accepted_at = timezone.now()
    assert approval.review_version(stored) != before


def test_the_version_ignores_a_secret_rotation_and_a_save_with_no_change() -> None:
    application = _owned()
    before = approval.review_version(_stored(application))

    stored = _stored(application)
    stored.client_secret = "made-up-new-raw-secret-for-tests-only"
    stored.save(update_fields=["client_secret"])
    _rename(application)

    assert approval.review_version(_stored(application)) == before


def test_the_version_ignores_the_review_state() -> None:
    application = _owned()
    before = approval.review_version(_stored(application))

    approval.approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert approval.review_version(_stored(application)) == before


# The service.


def _approve(application: PartnerApplication, reviewed: str) -> Any:
    return approval.approve_application(
        application,
        actor=reviewer(),
        scope_set=ScopeSet.SUBMITTER,
        reason=REASON,
        reviewed=reviewed,
    )


def _unsuspend(application: PartnerApplication, reviewed: str) -> Any:
    return approval.unsuspend_application(
        application, actor=reviewer(), reason=REASON, reviewed=reviewed
    )


def _linking(application: PartnerApplication, reviewed: str) -> Any:
    return approval.approve_linking(
        application, actor=reviewer(), reason=REASON, reviewed=reviewed
    )


def _direct(application: PartnerApplication, reviewed: str) -> Any:
    return approval.approve_direct(
        application, actor=reviewer(), reason=REASON, reviewed=reviewed
    )


SERVICE_CASES = [
    pytest.param(_owned, _approve, AuditAction.OAUTH_APP_APPROVE, id="approve"),
    pytest.param(
        _suspended, _unsuspend, AuditAction.OAUTH_APP_UNSUSPEND, id="unsuspend"
    ),
    pytest.param(
        _approved, _linking, AuditAction.OAUTH_APP_LINKING_APPROVE, id="linking"
    ),
    pytest.param(_approved, _direct, AuditAction.OAUTH_APP_DIRECT_APPROVE, id="direct"),
]


@pytest.mark.parametrize(("build", "call", "action"), SERVICE_CASES)
def test_the_service_refuses_a_version_changed_since_review(
    build: Callable[[], PartnerApplication],
    call: Callable[[PartnerApplication, str], Any],
    action: AuditAction,
) -> None:
    application = build()
    seen = approval.review_version(_stored(application))
    _rename(application, redirect_uris=OTHER_URI)
    state = _state(application)

    with pytest.raises(approval.ApprovalRefused) as refused:
        call(application, seen)

    assert str(refused.value) == CHANGED_SINCE_REVIEW
    assert _state(application) == state
    assert not AuditEvent.objects.filter(action=action).exists()


@pytest.mark.parametrize(("build", "call", "action"), SERVICE_CASES)
def test_the_service_accepts_the_current_version(
    build: Callable[[], PartnerApplication],
    call: Callable[[PartnerApplication, str], Any],
    action: AuditAction,
) -> None:
    application = build()

    call(application, approval.review_version(_stored(application)))

    assert AuditEvent.objects.filter(action=action).exists()


def test_the_service_refuses_a_value_that_is_not_a_version() -> None:
    application = _owned()

    with pytest.raises(approval.ApprovalRefused) as refused:
        _approve(application, "not a version é")

    assert str(refused.value) == CHANGED_SINCE_REVIEW
    assert _stored(application).first_approved_at is None


# The admin.


def test_the_changelist_form_holds_each_version() -> None:
    application = _owned()
    client = _client()

    inputs = _page_inputs(client)

    name = f"review_version_{application.pk}"
    version = approval.review_version(_stored(application))
    assert inputs.inside[name] == version
    assert name not in inputs.outside
    page = client.get(reverse(CHANGELIST)).content.decode()
    assert "Review version" in page
    assert version[:8] in page


def test_the_change_page_shows_the_short_version() -> None:
    application = _owned()
    superuser = UserFactory.create(is_staff=True, is_superuser=True)

    page = _client(superuser).get(reverse(CHANGE, args=[application.pk]))

    assert page.status_code == 200
    content = page.content.decode()
    assert "Review version" in content
    assert approval.review_version(_stored(application))[:8] in content


def test_direct_approval_with_the_page_version_is_recorded() -> None:
    application = _approved()
    client = _client()
    versions = _page_versions(client, [application])

    messages = _post(client, "approve_direct_selected", [application], versions)

    assert _stored(application).direct_first_approved_at is not None
    assert any("second moderator" in message for message in messages)


ADMIN_CASES = [
    pytest.param(
        _owned,
        "approve_selected",
        {"redirect_uris": OTHER_URI},
        AuditAction.OAUTH_APP_APPROVE,
        id="approve",
    ),
    pytest.param(
        _suspended,
        "unsuspend_selected",
        {"name": RENAMED},
        AuditAction.OAUTH_APP_UNSUSPEND,
        id="unsuspend",
    ),
    pytest.param(
        _approved,
        "approve_linking_selected",
        {"redirect_uris": OTHER_URI},
        AuditAction.OAUTH_APP_LINKING_APPROVE,
        id="linking",
    ),
    pytest.param(
        _approved,
        "approve_direct_selected",
        {"name": RENAMED},
        AuditAction.OAUTH_APP_DIRECT_APPROVE,
        id="direct",
    ),
]


@pytest.mark.parametrize(("build", "action", "change", "audit"), ADMIN_CASES)
def test_a_change_after_the_page_loaded_is_refused(
    build: Callable[[], PartnerApplication],
    action: str,
    change: dict[str, Any],
    audit: AuditAction,
) -> None:
    application = build()
    client = _client()
    versions = _page_versions(client, [application])
    _rename(application, **change)
    state = _state(application)

    messages = _post(
        client, action, [application], versions, scope_set=ScopeSet.SUBMITTER
    )

    assert messages == [
        f"{application.client_id} was not changed: {CHANGED_SINCE_REVIEW}"
    ]
    assert all(NAME not in m and RENAMED not in m for m in messages)
    assert _state(application) == state
    assert not AuditEvent.objects.filter(action=audit).exists()


@pytest.mark.parametrize(("build", "action", "change", "audit"), ADMIN_CASES)
def test_a_row_without_a_version_is_refused(
    build: Callable[[], PartnerApplication],
    action: str,
    change: dict[str, Any],
    audit: AuditAction,
) -> None:
    application = build()
    state = _state(application)

    messages = _post(_client(), action, [application], {}, scope_set=ScopeSet.SUBMITTER)

    assert messages == [f"{application.client_id} was not changed: {NO_REVIEW_VERSION}"]
    assert _state(application) == state
    assert not AuditEvent.objects.filter(action=audit).exists()


def test_the_rest_of_the_selection_goes_through() -> None:
    posted = _approved()
    missing = _approved()
    client = _client()
    versions = _page_versions(client, [posted])

    messages = _post(client, "approve_direct_selected", [posted, missing], versions)

    assert f"{missing.client_id} was not changed: {NO_REVIEW_VERSION}" in messages
    assert _stored(posted).direct_first_approved_at is not None
    assert _stored(missing).direct_first_approved_at is None


def test_other_actions_need_no_version() -> None:
    application = _approved()

    messages = _post(_client(), "suspend_selected", [application], {})

    assert messages == ["1 application(s) suspended."]


def test_a_rename_between_the_two_direct_approvals_is_refused() -> None:
    """The second moderator approves the name the first saw: a change page
    loaded before the first approval cannot rename it after."""
    application = _approved()
    superuser = UserFactory.create(is_staff=True, is_superuser=True)
    staff = _client(superuser)
    page = staff.get(reverse(CHANGE, args=[application.pk]))
    form = page.context["adminform"].form
    data = {
        name: value
        for name, value in form.initial.items()
        if name in form.fields and value is not None
    }
    data["name"] = RENAMED
    approval.approve_direct(application, actor=reviewer(), reason=REASON)

    response = staff.post(reverse(CHANGE, args=[application.pk]), data)

    # The view reads the read-only fields from the row as it is at the
    # post, so the stale name is never written (``_refuse_stale_save``
    # answers 403 when the approval lands between that read and the save).
    assert response.status_code == 302
    assert _stored(application).name == NAME
