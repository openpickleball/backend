"""Marking and approving an AI assistant (issue #942, ADR 0159).

Only ``apps.partners.approval.set_assistant`` says that an application is
an assistant, before any approval, with one Audit Event. An assistant is
then approved like any application, but with no Scope Set and no client
secret: production first, then Log in with OPEN, by the same moderators
the same application would need. Nothing else is approved without a Scope
Set. Made-up data only.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_save

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message
from apps.partners.approval import (
    ASSISTANT_NO_SCOPE_SET,
    ASSISTANT_PENDING,
    ASSISTANT_SETTLED,
    CHANGED_SINCE_REVIEW,
    DIRECT_NEEDS_MATCHES_WRITE,
    NO_REQUEST,
    NO_SECURITY_CONTACT,
    NO_SHARING_RULES,
    NOT_REQUESTED,
    ORGANIZER_NOT_VERIFIED,
    OWNER_PROBLEM,
    REDIRECT_NOT_HTTPS,
    REVOKED,
    SAME_MODERATOR,
    SCOPE_SET_MESSAGE,
    ApprovalOutcome,
    ApprovalRefused,
    NotAllowedToReview,
    approval_problem,
    approve_application,
    approve_direct,
    approve_linking,
    linking_problem,
    reject_application,
    review_version,
    revoke_application,
    set_assistant,
    set_scope_set,
    suspend_application,
    unsuspend_application,
)
from apps.partners.emails import render_approval_email
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    ASSISTANT_ALREADY_APPROVED,
    ASSISTANT_NAMES_NO_SCOPE_SET,
    NO_SCOPE_SET,
    Conflict,
    InvalidScopeSet,
    request_production_access,
)
from apps.partners.scopes import (
    ASSISTANT_SCOPES,
    GRANTED_SCOPE_SETS,
    ScopeSet,
    linking_scopes_for,
    scopes_for,
)
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approve,
    approved_application,
    assistant_application,
    mark_assistant,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."
PUBLIC = PartnerApplication.CLIENT_PUBLIC
CONFIDENTIAL = PartnerApplication.CLIENT_CONFIDENTIAL
Capture = Callable[..., Any]


@pytest.fixture
def moderator() -> "_User":
    return reviewer()


def _owned(**kwargs: Any) -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer(), **kwargs)


def _assistant(**kwargs: Any) -> PartnerApplication:
    """An unapproved assistant of an Organizer, its request open."""
    return assistant_application(
        approved=False, organizer=verified_organizer(), **kwargs
    )


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _kind(application: PartnerApplication) -> tuple[bool, str, str]:
    stored = _stored(application)
    return stored.is_assistant, stored.client_type, stored.requested_scope_set


def _events(application: PartnerApplication, action: str) -> list[Any]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
            action=action,
        ).order_by("pk")
    )


def _mark(
    application: PartnerApplication, actor: "_User", assistant: bool = True
) -> bool:
    return set_assistant(application, actor=actor, assistant=assistant, reason=REASON)


def _approve(application: PartnerApplication, scope_set: str = "") -> ApprovalOutcome:
    return approve_application(
        application, actor=reviewer(), scope_set=scope_set, reason=REASON
    )


# The mark.


def test_marking_makes_a_public_client_with_no_scope_set(moderator: "_User") -> None:
    application = _owned()

    assert _mark(application, moderator) is True

    assert _kind(application) == (True, PUBLIC, "")
    # The caller's instance too.
    assert application.is_assistant
    assert application.client_type == PUBLIC
    assert application.requested_scope_set == ""
    # The request stays open.
    assert _stored(application).production_requested_at is not None


def test_marking_records_one_event(moderator: "_User") -> None:
    application = _owned(name="Made-up Zqxj Assistant")

    _mark(application, moderator)

    (event,) = _events(application, AuditAction.OAUTH_APP_ASSISTANT)
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert event.before == {
        "is_assistant": False,
        "client_type": "confidential",
        "requested_scope_set": "submitter",
    }
    assert event.after == {
        "is_assistant": True,
        "client_type": "public",
        "requested_scope_set": "",
    }


def test_unmarking_makes_it_confidential_with_nothing_requested(
    moderator: "_User",
) -> None:
    application = _assistant()

    assert _mark(application, moderator, assistant=False) is True

    assert _kind(application) == (False, CONFIDENTIAL, "")
    (event,) = _events(application, AuditAction.OAUTH_APP_ASSISTANT)
    assert event.after["is_assistant"] is False
    # Not approvable until its owner asks for a Scope Set again.
    assert approval_problem(_stored(application), ScopeSet.READ_ONLY) == NOT_REQUESTED


@pytest.mark.parametrize("assistant", [True, False])
def test_the_same_kind_changes_and_records_nothing(
    moderator: "_User", assistant: bool
) -> None:
    application = _assistant() if assistant else _owned()
    before = _kind(application)

    assert _mark(application, moderator, assistant=assistant) is False

    assert _kind(application) == before
    assert _events(application, AuditAction.OAUTH_APP_ASSISTANT) == []


@pytest.mark.parametrize("to_assistant", [True, False])
@pytest.mark.parametrize("state", ["approved", "suspended", "pending", "revoked"])
def test_the_kind_never_changes_after_a_review_relied_on_it(
    moderator: "_User", state: str, to_assistant: bool
) -> None:
    """The review vetted one kind, and a token may already exist."""
    # A platform (no Organizer), so a first approval can be pending.
    application = (
        reviewable_application()
        if to_assistant
        else assistant_application(approved=False)
    )
    scope_set = ScopeSet.SUBMITTER if to_assistant else ScopeSet.NONE
    _approve(application, scope_set)
    if state != "pending":
        _approve(application, scope_set)
    if state == "suspended":
        suspend_application(application, actor=moderator, reason=REASON)
    if state == "revoked":
        revoke_application(application, actor=moderator, reason=REASON)
    before = _kind(application)
    expected = {"revoked": REVOKED, "pending": ASSISTANT_PENDING}.get(
        state, ASSISTANT_SETTLED
    )

    with pytest.raises(ApprovalRefused) as refused:
        _mark(application, moderator, assistant=to_assistant)

    assert str(refused.value) == expected
    assert _kind(application) == before
    assert _events(application, AuditAction.OAUTH_APP_ASSISTANT) == []


def test_it_can_change_after_a_rejection(moderator: "_User") -> None:
    application = reviewable_application()
    _approve(application, ScopeSet.SUBMITTER)
    reject_application(application, actor=moderator, reason=REASON)

    assert _mark(application, moderator) is True


@pytest.mark.parametrize("reason", ["", "   ", "x" * 1001])
def test_marking_needs_a_reason(moderator: "_User", reason: str) -> None:
    application = _owned()

    with pytest.raises(ValueError, match="Give a reason"):
        set_assistant(application, actor=moderator, assistant=True, reason=reason)

    assert not _stored(application).is_assistant


def _no_permission(_: PartnerApplication) -> "_User":
    account: _User = UserFactory.create(mfa=True, is_staff=True)
    return account


def _no_mfa(_: PartnerApplication) -> "_User":
    account = reviewer()
    account.authenticator_set.all().delete()  # type: ignore[attr-defined]
    return account


def _owner(application: PartnerApplication) -> "_User":
    account = reviewer()
    PartnerApplication.objects.filter(pk=application.pk).update(user=account)
    return account


def _member(application: PartnerApplication) -> "_User":
    account = reviewer()
    OrganizerMemberFactory.create(
        organizer_id=application.organizer_id, account=account
    )
    return account


@pytest.mark.parametrize("actor", [_no_permission, _no_mfa, _owner, _member])
def test_only_a_moderator_with_no_tie_to_it_marks_one(
    actor: Callable[[PartnerApplication], "_User"],
) -> None:
    application = _owned()

    with pytest.raises(NotAllowedToReview):
        _mark(application, actor(application))

    assert not _stored(application).is_assistant


def test_the_review_version_changes_with_the_kind() -> None:
    """Even when nothing else about it does: a page that showed a public
    client with no Scope Set cannot approve the assistant it became."""
    application = PartnerApplicationFactory.create(client_type=PUBLIC)
    before = review_version(_stored(application))

    mark_assistant(application)

    assert review_version(_stored(application)) != before


def test_a_page_that_showed_the_other_kind_cannot_approve(moderator: "_User") -> None:
    application = _owned()
    reviewed = review_version(_stored(application))
    _mark(application, moderator)

    with pytest.raises(ApprovalRefused, match="changed after your page loaded"):
        approve_application(
            application,
            actor=moderator,
            scope_set="",
            reason=REASON,
            reviewed=reviewed,
        )

    assert _stored(application).approved_at is None
    assert CHANGED_SINCE_REVIEW


# Production approval.


def test_an_organizers_assistant_is_approved_by_one_moderator(
    moderator: "_User",
) -> None:
    application = _assistant()

    outcome = approve_application(
        application, actor=moderator, scope_set="", reason=REASON
    )

    assert outcome == ApprovalOutcome.APPROVED
    stored = _stored(application)
    assert stored.is_approved
    assert stored.scope_set == ""
    assert stored.production_requested_at is None
    (event,) = _events(application, AuditAction.OAUTH_APP_APPROVE)
    assert event.after["stage"] == "single"
    assert "is_assistant" not in event.after
    # Production approval alone gives it nothing.
    assert scopes_for(stored) == frozenset()
    assert linking_scopes_for(stored) == frozenset()


def test_an_assistant_with_no_organizer_needs_two_moderators(
    moderator: "_User",
) -> None:
    application = assistant_application(approved=False)

    def by(actor: "_User") -> ApprovalOutcome:
        return approve_application(
            application, actor=actor, scope_set="", reason=REASON
        )

    assert by(moderator) == ApprovalOutcome.FIRST_RECORDED
    assert not _stored(application).is_approved
    with pytest.raises(NotAllowedToReview, match=SAME_MODERATOR):
        by(moderator)
    assert by(reviewer()) == ApprovalOutcome.APPROVED
    assert _stored(application).is_approved


def test_approving_an_approved_assistant_again_changes_nothing() -> None:
    application = assistant_application()

    assert _approve(application) == ApprovalOutcome.UNCHANGED
    assert _events(application, AuditAction.OAUTH_APP_APPROVE) == []


@pytest.mark.parametrize("scope_set", GRANTED_SCOPE_SETS)
@pytest.mark.parametrize("approved", [True, False])
def test_an_assistant_is_never_given_a_scope_set(
    scope_set: ScopeSet, approved: bool, moderator: "_User"
) -> None:
    application = assistant_application(approved=approved)

    with pytest.raises(ApprovalRefused, match=ASSISTANT_NO_SCOPE_SET):
        _approve(application, scope_set)
    with pytest.raises(ApprovalRefused, match=ASSISTANT_NO_SCOPE_SET):
        set_scope_set(application, actor=moderator, scope_set=scope_set, reason=REASON)

    assert _stored(application).scope_set == ""


@pytest.mark.parametrize("client_type", [PUBLIC, CONFIDENTIAL])
def test_nothing_else_is_approved_without_a_scope_set(client_type: str) -> None:
    application = _owned(client_type=client_type)

    with pytest.raises(ApprovalRefused, match=SCOPE_SET_MESSAGE):
        _approve(application)

    assert _stored(application).approved_at is None


def test_an_approved_application_with_an_empty_set_is_not_unchanged() -> None:
    """One approved before #28 holds none: naming none is still refused."""
    application = approved_application(ScopeSet.NONE)

    with pytest.raises(ApprovalRefused, match=SCOPE_SET_MESSAGE):
        _approve(application)


@pytest.mark.parametrize("scope_set", ["everything", None, "players:read"])
def test_an_unknown_scope_set_is_still_refused(scope_set: Any) -> None:
    with pytest.raises(ValueError, match=SCOPE_SET_MESSAGE):
        _approve(_assistant(), scope_set)


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"production_requested_at": None}, NO_REQUEST),
        ({"redirect_uris": "http://assistant.example.com/cb"}, REDIRECT_NOT_HTTPS),
        ({"security_contact_email": ""}, NO_SECURITY_CONTACT),
        ({"sharing_rules_accepted_at": None}, NO_SHARING_RULES),
        ({"user": None}, OWNER_PROBLEM),
    ],
)
def test_every_other_approval_rule_stays(values: dict[str, Any], problem: str) -> None:
    application = _assistant()
    PartnerApplication.objects.filter(pk=application.pk).update(**values)

    with pytest.raises(ApprovalRefused, match=problem):
        _approve(application)


def test_the_organizer_must_be_verified() -> None:
    application = _assistant()
    organizer = application.organizer
    assert organizer is not None
    type(organizer).objects.filter(pk=organizer.pk).update(
        verified_at=None, verified_by=None
    )

    with pytest.raises(ApprovalRefused, match=ORGANIZER_NOT_VERIFIED):
        _approve(application)


def test_a_suspended_assistant_can_come_back(moderator: "_User") -> None:
    application = assistant_application()
    suspend_application(application, actor=moderator, reason=REASON)
    assert linking_scopes_for(_stored(application)) == frozenset()

    assert unsuspend_application(application, actor=moderator, reason=REASON)

    assert linking_scopes_for(_stored(application)) == ASSISTANT_SCOPES


# Log in with OPEN.


def test_log_in_with_open_is_a_second_approval(moderator: "_User") -> None:
    application = assistant_application(linking=False)

    first = approve_linking(application, actor=moderator, reason=REASON)
    assert first == ApprovalOutcome.FIRST_RECORDED
    with pytest.raises(NotAllowedToReview, match=SAME_MODERATOR):
        approve_linking(application, actor=moderator, reason=REASON)
    assert linking_scopes_for(_stored(application)) == frozenset()
    final = approve_linking(application, actor=reviewer(), reason=REASON)

    assert final == ApprovalOutcome.APPROVED
    assert linking_scopes_for(_stored(application)) == ASSISTANT_SCOPES


def test_an_organizers_assistant_needs_one_moderator_for_it(
    moderator: "_User",
) -> None:
    application = approve(_assistant(), ScopeSet.NONE)

    outcome = approve_linking(application, actor=moderator, reason=REASON)

    assert outcome == ApprovalOutcome.APPROVED


def test_an_unapproved_assistant_gets_no_linking_approval(moderator: "_User") -> None:
    with pytest.raises(ApprovalRefused, match="production approval first"):
        approve_linking(_assistant(), actor=moderator, reason=REASON)


def test_another_public_client_gets_no_linking_approval() -> None:
    application = approved_application(
        client_type=PUBLIC, redirect_uris="https://partner.example.com/cb"
    )

    assert linking_problem(application) == (
        "Log in with OPEN needs a confidential client."
    )


@pytest.mark.parametrize("problem", [approval_problem, linking_problem])
def test_an_assistant_must_be_a_public_client(problem: Callable[..., Any]) -> None:
    """The database refuses the row; the rules do not rest on it."""
    application = assistant_application(linking=False)
    application.client_type = CONFIDENTIAL
    if problem is approval_problem:
        found = approval_problem(application, "")
    else:
        found = linking_problem(application)

    assert found == "An AI assistant must be a public client."


def test_an_assistant_never_submits_matches(moderator: "_User") -> None:
    with pytest.raises(ApprovalRefused, match=DIRECT_NEEDS_MATCHES_WRITE):
        approve_direct(assistant_application(), actor=moderator, reason=REASON)


# The owner's request.


def _without_request(application: PartnerApplication) -> PartnerApplication:
    PartnerApplication.objects.filter(pk=application.pk).update(
        production_requested_at=None
    )
    return _stored(application)


def _ask(application: PartnerApplication, scope_set: ScopeSet | None = None) -> bool:
    owner = application.user
    assert owner is not None
    return request_production_access(
        actor=owner, client_id=application.client_id, requested_scope_set=scope_set
    )


def test_the_owner_of_an_assistant_asks_with_no_scope_set() -> None:
    application = _without_request(_assistant())

    assert _ask(application) is True
    assert _ask(application) is False

    stored = _stored(application)
    assert stored.production_requested_at is not None
    assert stored.requested_scope_set == ""


@pytest.mark.parametrize("scope_set", GRANTED_SCOPE_SETS)
def test_the_owner_of_an_assistant_cannot_ask_for_a_scope_set(
    scope_set: ScopeSet,
) -> None:
    application = _without_request(_assistant())

    with pytest.raises(InvalidScopeSet, match=ASSISTANT_NAMES_NO_SCOPE_SET):
        _ask(application, scope_set)

    assert _stored(application).production_requested_at is None
    assert _stored(application).requested_scope_set == ""


def test_the_owner_of_an_approved_assistant_has_nothing_to_ask_for() -> None:
    with pytest.raises(Conflict, match=ASSISTANT_ALREADY_APPROVED):
        _ask(assistant_application())


def test_an_unmarked_applications_owner_must_name_a_scope_set(
    moderator: "_User",
) -> None:
    application = _assistant()
    _mark(application, moderator, assistant=False)
    application = _stored(application)

    with pytest.raises(InvalidScopeSet, match=NO_SCOPE_SET):
        _ask(application)
    assert _ask(application, ScopeSet.READ_ONLY) is True


# The approval email.


def test_the_email_says_what_an_assistant_still_needs(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    rows: list[QueuedEmail] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        rows.append(instance)

    application = _assistant()
    post_save.connect(record, sender=QueuedEmail)
    try:
        with django_capture_on_commit_callbacks(execute=True):
            _approve(application)
    finally:
        post_save.disconnect(record, sender=QueuedEmail)

    row = rows[0]
    for part in (row.body, row.html):
        assert application.client_id in part
        assert "as an AI assistant" in part
        assert "has no Scope Set and uses no client secret" in part
        assert "cannot connect players until OPEN also approves it" in part
        assert "client ID and secret" not in part
        assert "wider Scope Set" not in part
        assert "no scopes" not in part


def test_the_assistants_email_is_clean() -> None:
    application = assistant_application()
    assert application.approved_at is not None

    message = render_approval_email(
        "owner@example.com",
        client_id=application.client_id,
        scope_set="",
        is_assistant=True,
        at=application.approved_at,
    )

    assert_clean_message(message)
