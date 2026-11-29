"""The evidence check task and its queuing (#373, ADR 0064).

``run_verification_checks`` runs both checks over the (stand-in)
network with no lock held, then stores only the check fields and one
``organizer_verification_request.check`` Audit Event, unless the request
closed or its links changed meanwhile. It never verifies, unverifies, or
closes anything. ``request_verification`` queues it after commit, and a
broker error is logged by id and class only. Made-up data only.
"""

import json
import logging
from typing import Any
from unittest import mock

import pytest
from django.contrib.auth.models import Permission
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import tasks
from apps.clubs.models import (
    CheckState,
    EvidenceLevel,
    MemberRole,
    OrganizerVerificationRequest,
)
from apps.clubs.self_service import request_verification
from apps.clubs.services import VerificationEvidenceRefused, verify_organizer
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    request_form,
    verification_request,
    verify_login_address,
)
from apps.clubs.tests.network import FakeNetwork, page
from apps.clubs.verification_requests import blank_free_text
from config import celery_app

pytestmark = pytest.mark.django_db

TOKEN = "made-up-token-0123456789abcdefghijklmnopqrstu"
WEBSITE = "https://example.com/made-up-ladder"
LINK = "https://example.com/made-up-ladder/events"
OTHER_LINK = "https://listings.example.com/made-up"
RECORD = "_open-verification.example.com"


def _request(**fields: Any) -> OrganizerVerificationRequest:
    values: dict[str, Any] = {
        "website": WEBSITE,
        "event_links": [LINK, OTHER_LINK],
        "domain_token": TOKEN,
    }
    values.update(fields)
    return verification_request(**values)


def _checks() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHECK
        )
    )


def test_the_task_is_named_on_default_with_time_limits() -> None:
    task = tasks.run_verification_checks
    route = celery_app.amqp.router.route({}, task.name)

    assert task.name == "apps.clubs.tasks.run_verification_checks"
    assert route["queue"].name == "default"
    assert task.soft_time_limit == 180
    assert task.time_limit == 240
    assert task.max_retries == 0


def test_a_run_stores_states_results_and_one_event(
    verification_network: FakeNetwork,
) -> None:
    request = _request()
    verification_network.records[RECORD] = [f"open-verification={TOKEN}"]
    verification_network.pages[LINK] = page()
    verification_network.pages[OTHER_LINK] = page(status=404)
    started = timezone.now()

    assert tasks.run_verification_checks(request.pk) is True

    request.refresh_from_db()
    assert request.domain_check == CheckState.PASSED
    assert request.listing_check == CheckState.FAILED
    assert request.domain_checked_at is not None
    assert request.domain_checked_at >= started
    assert request.listings_checked_at == request.domain_checked_at
    assert request.listing_results == [
        {
            "position": 1,
            "result": "passed",
            "reason": "answered",
            "status": 200,
            "on_domain": True,
            "redirect_host": None,
        },
        {
            "position": 2,
            "result": "failed",
            "reason": "status",
            "status": 404,
            "on_domain": True,
            "redirect_host": None,
        },
    ]
    [event] = _checks()
    assert event.actor_user_id is None
    assert event.actor_application_id is None
    assert event.target_object_id == str(request.pk)
    assert event.before == {"domain_check": "not_run", "listing_check": "not_run"}
    assert event.after == {"domain_check": "passed", "listing_check": "failed"}
    assert event.reason == ""
    text = json.dumps([event.before, event.after, event.reason])
    for secret in (TOKEN, "example.com", "https", "made-up-ladder"):
        assert secret not in text


def test_a_run_changes_nothing_about_verification(
    verification_network: FakeNetwork,
) -> None:
    request = _request()
    verification_network.records[RECORD] = [f"open-verification={TOKEN}"]
    verification_network.pages[LINK] = page()
    verification_network.pages[OTHER_LINK] = page()

    tasks.run_verification_checks(request.pk)

    request.refresh_from_db()
    organizer = request.organizer
    organizer.refresh_from_db()
    assert request.domain_check == CheckState.PASSED
    assert request.listing_check == CheckState.PASSED
    assert request.closed_at is None
    assert request.accepted_evidence_level == ""
    assert organizer.verified_at is None
    assert organizer.verified_by_id is None
    assert organizer.evidence_level == ""


def test_no_website_leaves_the_domain_check_not_run(
    verification_network: FakeNetwork,
) -> None:
    request = _request(website="")
    verification_network.pages[LINK] = page()
    verification_network.pages[OTHER_LINK] = page()

    tasks.run_verification_checks(request.pk)

    request.refresh_from_db()
    assert request.domain_check == CheckState.NOT_RUN
    assert request.domain_checked_at is None
    assert request.listing_check == CheckState.PASSED
    assert [result["on_domain"] for result in request.listing_results] == [None, None]
    assert verification_network.looked_up == []


def test_a_closed_or_missing_request_is_not_checked(
    verification_network: FakeNetwork,
) -> None:
    request = _request(closed_at=timezone.now())

    assert tasks.run_verification_checks(request.pk) is False
    assert tasks.run_verification_checks(request.pk + 1000) is False

    request.refresh_from_db()
    assert request.domain_check == CheckState.NOT_RUN
    assert request.listing_results == []
    assert verification_network.calls == 0
    assert _checks() == []


def test_links_blanked_while_it_ran_are_not_written(
    verification_network: FakeNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request()
    fetch = verification_network.fetch

    def blank_then_fetch(url: str) -> Any:
        # Account deletion blanks the free text between the read and the
        # write.
        blank_free_text(request.organizer_id)
        return fetch(url)

    from apps.clubs import verification_checks

    monkeypatch.setattr(verification_checks, "_fetch", blank_then_fetch)

    assert tasks.run_verification_checks(request.pk) is False

    request.refresh_from_db()
    assert request.event_links == []
    assert request.listing_results == []
    assert request.domain_check == CheckState.NOT_RUN
    assert _checks() == []


def test_a_request_closed_while_it_ran_is_not_written(
    verification_network: FakeNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request()
    fetch = verification_network.fetch

    def close_then_fetch(url: str) -> Any:
        OrganizerVerificationRequest.objects.filter(pk=request.pk).update(
            closed_at=timezone.now()
        )
        return fetch(url)

    from apps.clubs import verification_checks

    monkeypatch.setattr(verification_checks, "_fetch", close_then_fetch)

    assert tasks.run_verification_checks(request.pk) is False
    assert _checks() == []


def test_a_second_run_stores_the_same_result(
    verification_network: FakeNetwork,
) -> None:
    request = _request()
    verification_network.pages[LINK] = page(
        status=301, headers={"Location": "https://10.0.0.1/"}
    )

    tasks.run_verification_checks(request.pk)
    request.refresh_from_db()
    first = (request.domain_check, request.listing_check, request.listing_results)
    tasks.run_verification_checks(request.pk)
    request.refresh_from_db()

    assert (request.domain_check, request.listing_check, request.listing_results) == (
        first
    )
    assert first[0] == CheckState.FAILED
    assert [event.after for event in _checks()] == [
        {"domain_check": "failed", "listing_check": "failed"}
    ] * 2


def _verifier() -> Any:
    verifier = UserFactory.create()
    verifier.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return verifier


def test_strong_evidence_needs_the_passed_domain_check(
    verification_network: FakeNetwork,
) -> None:
    request = _request()
    organizer = request.organizer

    with pytest.raises(VerificationEvidenceRefused):
        verify_organizer(
            organizer, actor=_verifier(), evidence_level=EvidenceLevel.STRONG
        )
    verification_network.pages[
        "https://example.com/.well-known/open-verification.txt"
    ] = page(body=f"open-verification={TOKEN}\n".encode())
    tasks.run_verification_checks(request.pk)
    verified = verify_organizer(
        organizer, actor=_verifier(), evidence_level=EvidenceLevel.STRONG
    )

    assert verified.evidence_level == EvidenceLevel.STRONG


# Queuing


def _submit() -> tuple[Any, Any]:
    from apps.clubs.tests.factories import OrganizerFactory

    organizer = OrganizerFactory.create()
    admin = verify_login_address(UserFactory.create())
    OrganizerMemberFactory.create(
        organizer=organizer, account=admin, role=MemberRole.ADMIN
    )
    return organizer, admin


def test_a_new_request_queues_the_checks_after_commit(
    verification_network: FakeNetwork,
    django_capture_on_commit_callbacks: Any,
) -> None:
    organizer, admin = _submit()
    with mock.patch.object(tasks.run_verification_checks, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            made = request_verification(organizer.pk, actor=admin, form=request_form())
        delay.assert_not_called()
        for callback in callbacks:
            callback()

    delay.assert_called_once_with(made.pk)


def test_the_queued_checks_run_on_the_new_request(
    verification_network: FakeNetwork,
    django_capture_on_commit_callbacks: Any,
) -> None:
    organizer, admin = _submit()
    verification_network.pages["https://example.com/made-up-ladder/events"] = page()

    with django_capture_on_commit_callbacks(execute=True):
        made = request_verification(organizer.pk, actor=admin, form=request_form())

    made.refresh_from_db()
    assert made.listing_check == CheckState.PASSED
    assert made.domain_check == CheckState.NOT_RUN
    assert len(_checks()) == 1


@pytest.mark.parametrize("error", [OperationalError("made-up"), OSError("made-up")])
def test_a_broker_error_is_logged_by_id_and_class_only(
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Any,
    error: Exception,
) -> None:
    organizer, admin = _submit()
    form = request_form(website=WEBSITE)
    with (
        mock.patch.object(tasks.run_verification_checks, "delay", side_effect=error),
        caplog.at_level(logging.ERROR),
        django_capture_on_commit_callbacks(execute=True),
    ):
        made = request_verification(organizer.pk, actor=admin, form=form)

    [record] = [r for r in caplog.records if "checks" in r.getMessage()]
    message = record.getMessage()
    assert str(made.pk) in message
    assert type(error).__name__ in message
    assert "made-up" not in message
    assert "example.com" not in message
    assert made.domain_token not in message
    assert OrganizerVerificationRequest.objects.filter(pk=made.pk).exists()
