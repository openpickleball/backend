"""An older check run never overwrites a newer one (#373 review).

A run takes its time before any network step and stores that as when
each check ran. When the locked row already holds a later check time, a
newer run has stored meanwhile, so this run writes nothing and records
no event. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import verification_checks
from apps.clubs.models import CheckState, OrganizerVerificationRequest
from apps.clubs.tasks import run_verification_checks
from apps.clubs.tests.factories import verification_request
from apps.clubs.tests.network import FakeNetwork, page

pytestmark = pytest.mark.django_db

LINK = "https://example.com/made-up-ladder/events"
WEBSITE = "https://example.com/made-up-ladder"


def _request() -> OrganizerVerificationRequest:
    return verification_request(
        website=WEBSITE, event_links=[LINK], domain_token="made-up-token"
    )


def test_the_check_time_is_taken_before_the_network(
    verification_network: FakeNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request()
    seen: list[Any] = []
    fetch = verification_network.fetch

    def timed_fetch(url: str) -> Any:
        seen.append(timezone.now())
        return fetch(url)

    monkeypatch.setattr(verification_checks, "_fetch", timed_fetch)
    verification_network.pages[LINK] = page()

    assert run_verification_checks(request.pk) is True

    request.refresh_from_db()
    assert request.domain_checked_at is not None
    assert request.listings_checked_at is not None
    assert request.domain_checked_at < min(seen)
    assert request.listings_checked_at < min(seen)


@pytest.mark.parametrize("field", ["domain_checked_at", "listings_checked_at"])
def test_a_newer_stored_run_is_kept(
    verification_network: FakeNetwork, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    request = _request()
    newer = timezone.now() + timedelta(minutes=1)
    fetch = verification_network.fetch

    def newer_run_stores_first(url: str) -> Any:
        # A newer run stores its result while this one is on the network.
        OrganizerVerificationRequest.objects.filter(pk=request.pk).update(
            domain_check=CheckState.PASSED,
            listing_check=CheckState.PASSED,
            **{field: newer},
        )
        return fetch(url)

    monkeypatch.setattr(verification_checks, "_fetch", newer_run_stores_first)

    assert run_verification_checks(request.pk) is False

    request.refresh_from_db()
    assert request.domain_check == CheckState.PASSED
    assert request.listing_check == CheckState.PASSED
    assert getattr(request, field) == newer
    assert not AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHECK
    ).exists()
