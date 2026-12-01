"""No approval email once the application is suspended (#430).

A suspension that commits before the approval's on_commit callback runs
must not be followed by an email saying the application is approved.
Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.db.models.signals import post_save
from django.utils import timezone

from apps.clubs.tests.factories import verified_organizer
from apps.emails.models import QueuedEmail
from apps.partners.approval import approve_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = pytest.mark.django_db


def test_a_suspension_before_the_callback_sends_none(
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    rows: list[QueuedEmail] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append(instance)

    application = reviewable_application(organizer=verified_organizer())
    with django_capture_on_commit_callbacks() as callbacks:
        approve_application(
            application,
            actor=reviewer(),
            scope_set=ScopeSet.SUBMITTER,
            reason="Made-up review reason.",
        )
    PartnerApplication.objects.filter(pk=application.pk).update(
        suspended_at=timezone.now()
    )

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="suspended-test")
    try:
        for callback in callbacks:
            callback()
    finally:
        post_save.disconnect(sender=QueuedEmail, dispatch_uid="suspended-test")

    assert rows == []
