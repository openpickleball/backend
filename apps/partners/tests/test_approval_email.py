"""The approval email to a Partner Application's owner (#430).

The owner's decision 4: ``approve_application`` sends it after commit,
through the email queue, on ``APPROVED`` only, to the owner's login
address, for the first approval and for a widening. Made-up data only.
"""

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models.signals import post_save

from apps.accounts.deletion import deleted_email
from apps.clubs.tests.factories import verified_organizer
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message, assert_clean_template
from apps.partners.approval import (
    ApprovalOutcome,
    ApprovalRefused,
    approve_application,
)
from apps.partners.emails import APPLICATION_APPROVED, render_approval_email
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    open_request,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."
TEMPLATES = Path(settings.BASE_DIR) / "templates" / "partners" / "email"
Capture = Callable[..., Any]


@pytest.fixture
def queued() -> Iterator[list[QueuedEmail]]:
    """Every QueuedEmail row created. The eager send task deletes a sent
    row, so the rows are recorded as they are created."""
    rows: list[QueuedEmail] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append(instance)

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="approval-email-test")
    yield rows
    post_save.disconnect(sender=QueuedEmail, dispatch_uid="approval-email-test")


@pytest.fixture
def owned() -> PartnerApplication:
    return reviewable_application(
        organizer=verified_organizer(), name="Made-up Secret Name App"
    )


def _approve(application: PartnerApplication, scope_set: ScopeSet) -> ApprovalOutcome:
    return approve_application(
        application, actor=reviewer(), scope_set=scope_set, reason=REASON
    )


def _owner(application: PartnerApplication) -> "_User":
    owner = application.user
    assert owner is not None
    return owner


def test_the_approval_queues_one_email_to_the_owner(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        outcome = _approve(owned, ScopeSet.READ_ONLY)

    assert outcome == ApprovalOutcome.APPROVED
    (row,) = queued
    assert row.to == _owner(owned).email
    assert row.template == APPLICATION_APPROVED
    assert owned.client_id in row.body
    assert "read only" in row.body
    assert owned.name not in f"{row.subject} {row.body} {row.html}"


def test_the_email_names_results_only_and_offers_a_wider_set(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _approve(owned, ScopeSet.RESULTS_ONLY)

    (row,) = queued
    for part in (row.body, row.html):
        assert "results only" in part
        assert "To ask for a wider Scope Set" in part


def test_nothing_is_queued_before_commit(
    owned: PartnerApplication, queued: list[QueuedEmail]
) -> None:
    with mock.patch("apps.partners.emails.queue_email") as queue:
        _approve(owned, ScopeSet.SUBMITTER)

    queue.assert_not_called()
    assert queued == []


def test_a_widening_sends_one_too(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _approve(owned, ScopeSet.READ_ONLY)
    open_request(owned)

    with django_capture_on_commit_callbacks(execute=True):
        outcome = _approve(owned, ScopeSet.SUBMITTER)

    assert outcome == ApprovalOutcome.APPROVED
    assert len(queued) == 2
    latest = queued[-1]
    assert "submitter" in latest.body


def test_a_platform_first_approval_sends_none(
    queued: list[QueuedEmail],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    platform = reviewable_application()

    with django_capture_on_commit_callbacks(execute=True):
        outcome = _approve(platform, ScopeSet.SUBMITTER)

    assert outcome == ApprovalOutcome.FIRST_RECORDED
    assert queued == []

    with django_capture_on_commit_callbacks(execute=True):
        assert _approve(platform, ScopeSet.SUBMITTER) == ApprovalOutcome.APPROVED

    assert len(queued) == 1


def test_an_unchanged_approval_sends_none(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _approve(owned, ScopeSet.SUBMITTER)
    open_request(owned)

    with django_capture_on_commit_callbacks(execute=True):
        assert _approve(owned, ScopeSet.SUBMITTER) == ApprovalOutcome.UNCHANGED

    assert len(queued) == 1


def test_a_refused_approval_sends_none(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    PartnerApplication.objects.filter(pk=owned.pk).update(production_requested_at=None)
    owned.refresh_from_db()

    with (
        django_capture_on_commit_callbacks(execute=True) as callbacks,
        pytest.raises(ApprovalRefused),
    ):
        _approve(owned, ScopeSet.SUBMITTER)

    assert callbacks == []
    assert queued == []


def test_a_rolled_back_approval_sends_none(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    class Undo(Exception):
        pass

    def approve_then_undo() -> None:
        with transaction.atomic():
            _approve(owned, ScopeSet.SUBMITTER)
            raise Undo

    with (
        django_capture_on_commit_callbacks(execute=True) as callbacks,
        pytest.raises(Undo),
    ):
        approve_then_undo()

    assert callbacks == []
    assert queued == []


def test_an_inactive_owner_gets_none(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks() as callbacks:
        _approve(owned, ScopeSet.SUBMITTER)
    get_user_model().objects.filter(pk=_owner(owned).pk).update(is_active=False)

    for callback in callbacks:
        callback()

    assert queued == []


def test_a_deletion_placeholder_address_gets_none(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks() as callbacks:
        _approve(owned, ScopeSet.SUBMITTER)
    get_user_model().objects.filter(pk=_owner(owned).pk).update(email=deleted_email())

    for callback in callbacks:
        callback()

    assert queued == []


def test_a_failure_is_logged_without_details_and_never_fails_approval(
    queued: list[QueuedEmail],
    owned: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    detail = "made-up detail that must not be logged"
    with (
        mock.patch(
            "apps.partners.emails.queue_email", side_effect=RuntimeError(detail)
        ),
        caplog.at_level(logging.ERROR, logger="apps.partners.emails"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        outcome = _approve(owned, ScopeSet.SUBMITTER)

    assert outcome == ApprovalOutcome.APPROVED
    (record,) = caplog.records
    message = record.getMessage()
    assert "RuntimeError" in message
    assert str(owned.pk) in message
    assert detail not in message
    assert _owner(owned).email not in message
    assert owned.client_id not in message


def test_the_rendered_email_is_clean() -> None:
    message = render_approval_email(
        "owner@example.org",
        client_id="made-up-client-id",
        scope_set=ScopeSet.SUBMITTER,
        at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )

    assert_clean_message(message)
    assert "made-up-client-id" in message.body
    assert "1 December 2026 at 09:30 UTC" in message.body
    assert "http" not in message.body


def test_the_templates_are_clean() -> None:
    files = sorted(TEMPLATES.glob("application_approved_*"))
    assert len(files) == 3
    for path in files:
        assert_clean_template(path)
