"""Verifying needs evidence from an open Verification Request (#372).

Only an open request counts, for staff too. Basic evidence is an event
link, the attestations, and a current Club Organizer Grant from a Club
the request names. Strong also needs a passed domain check (#373). A
refusal writes nothing and records nothing. The accepted level is stored
on the Organizer, in the verify Audit Event, and on the closed request,
and sets the shortest trial. Made-up data only.
"""

from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import Permission
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import (
    CheckState,
    Club,
    ClubOrganizerGrant,
    EvidenceLevel,
    Organizer,
    OrganizerVerificationRequest,
)
from apps.clubs.services import (
    NotAllowedToVerify,
    VerificationEvidenceRefused,
    unverify_organizer,
    verify_organizer,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    OrganizerFactory,
    verification_request,
)
from apps.clubs.verification_requests import evidence_level_met

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up reason: checked the event listing."
NO_REQUEST = "This organizer has no open verification request. Verify only on one."
NO_LISTING = "The request has no public event listing."
NO_ATTESTATIONS = "The request is missing an attestation."
NO_GRANT = "No club named on the request has allowed this organizer to name it."
NO_DOMAIN_CHECK = "Strong evidence needs a passed domain check."


def _verifier(**fields: object) -> "_User":
    account: _User = UserFactory.create(**fields)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return type(account)._default_manager.get(pk=account.pk)


def _refused(organizer: Organizer, actor: "_User", level: str, message: str) -> None:
    closed = dict(OrganizerVerificationRequest.objects.values_list("pk", "closed_at"))
    with pytest.raises(VerificationEvidenceRefused) as refused:
        verify_organizer(organizer, actor=actor, reason=REASON, evidence_level=level)
    assert str(refused.value) == message
    stored = Organizer.objects.get(pk=organizer.pk)
    assert stored.verified_at is None
    assert stored.evidence_level == ""
    assert stored.trial_days is None
    assert not AuditEvent.objects.exists()
    assert (
        dict(OrganizerVerificationRequest.objects.values_list("pk", "closed_at"))
        == closed
    )
    assert not OrganizerVerificationRequest.objects.exclude(
        accepted_evidence_level=""
    ).exists()


def test_verify_with_no_open_request_is_refused() -> None:
    _refused(OrganizerFactory.create(), _verifier(), "basic", NO_REQUEST)


def test_staff_are_refused_too_without_an_open_request() -> None:
    staff = _verifier(is_staff=True, is_superuser=True)
    _refused(OrganizerFactory.create(), staff, "basic", NO_REQUEST)


def test_a_closed_request_does_not_count() -> None:
    request = verification_request()
    OrganizerVerificationRequest.objects.filter(pk=request.pk).update(
        closed_at="2026-11-01T00:00:00Z"
    )
    _refused(request.organizer, _verifier(), "basic", NO_REQUEST)


def test_a_request_with_no_event_link_is_refused() -> None:
    request = verification_request(event_links=[])
    _refused(request.organizer, _verifier(), "basic", NO_LISTING)


def test_a_request_missing_an_attestation_is_refused() -> None:
    request = verification_request(attests_void_and_unverify=False)
    _refused(request.organizer, _verifier(), "basic", NO_ATTESTATIONS)


def test_a_request_whose_named_club_has_not_granted_is_refused() -> None:
    request = verification_request(grant=False)
    _refused(request.organizer, _verifier(), "basic", NO_GRANT)


def test_a_request_naming_no_club_is_refused() -> None:
    request = verification_request(clubs=[])
    _refused(request.organizer, _verifier(), "basic", NO_GRANT)


def test_a_grant_from_a_club_the_request_does_not_name_does_not_count() -> None:
    request = verification_request(grant=False)
    ClubOrganizerGrantFactory.create(
        club=ClubFactory.create(), organizer=request.organizer
    )
    _refused(request.organizer, _verifier(), "basic", NO_GRANT)


def test_strong_without_a_passed_domain_check_is_refused() -> None:
    request = verification_request()
    _refused(request.organizer, _verifier(), "strong", NO_DOMAIN_CHECK)


def test_strong_with_a_failed_domain_check_is_refused() -> None:
    request = verification_request(domain_check=CheckState.FAILED)
    _refused(request.organizer, _verifier(), "strong", NO_DOMAIN_CHECK)


@pytest.mark.parametrize("level", ["", "weak", "STRONG", None, 1])
def test_an_invalid_level_is_a_value_error_before_any_write(level: object) -> None:
    request = verification_request()

    with pytest.raises(ValueError, match="Choose an evidence level"):
        verify_organizer(
            request.organizer,
            actor=_verifier(),
            reason=REASON,
            evidence_level=level,  # type: ignore[arg-type]
        )

    assert Organizer.objects.get(pk=request.organizer.pk).verified_at is None
    assert not AuditEvent.objects.exists()


def test_an_invalid_level_is_checked_after_the_actor() -> None:
    request = verification_request()
    with pytest.raises(NotAllowedToVerify):
        verify_organizer(
            request.organizer,
            actor=UserFactory.create(),
            evidence_level="weak",
        )


def test_basic_verify_stores_the_level_everywhere_and_the_basic_trial() -> None:
    request = verification_request()
    organizer = request.organizer
    actor = _verifier()

    verify_organizer(organizer, actor=actor, reason=REASON, evidence_level="basic")

    stored = Organizer.objects.get(pk=organizer.pk)
    assert stored.is_verified
    assert stored.evidence_level == EvidenceLevel.BASIC
    assert stored.trial_days == 90
    assert organizer.evidence_level == EvidenceLevel.BASIC
    event = AuditEvent.objects.get(action=AuditAction.ORGANIZER_VERIFY)
    assert event.before is not None
    assert event.after is not None
    assert event.before["evidence_level"] == ""
    assert event.after["evidence_level"] == "basic"
    assert event.after["trial_days"] == 90
    request.refresh_from_db()
    assert request.closed_at is not None
    assert request.accepted_evidence_level == EvidenceLevel.BASIC
    close = AuditEvent.objects.get(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE
    )
    assert close.after is not None
    assert close.after["rule"] == "verified"


def test_strong_verify_with_a_passed_domain_check_keeps_the_default_trial() -> None:
    request = verification_request(domain_check=CheckState.PASSED)

    verify_organizer(
        request.organizer, actor=_verifier(), evidence_level=EvidenceLevel.STRONG
    )

    stored = Organizer.objects.get(pk=request.organizer.pk)
    assert stored.evidence_level == EvidenceLevel.STRONG
    assert stored.trial_days is None
    request.refresh_from_db()
    assert request.accepted_evidence_level == EvidenceLevel.STRONG


def test_basic_below_its_minimum_trial_is_refused() -> None:
    request = verification_request()

    with pytest.raises(ValueError, match="at least the shortest trial"):
        verify_organizer(
            request.organizer,
            actor=_verifier(),
            evidence_level="basic",
            trial_days=60,
        )

    assert Organizer.objects.get(pk=request.organizer.pk).verified_at is None
    assert not AuditEvent.objects.exists()


def test_basic_may_be_lengthened() -> None:
    request = verification_request()

    verify_organizer(
        request.organizer, actor=_verifier(), evidence_level="basic", trial_days=120
    )

    assert Organizer.objects.get(pk=request.organizer.pk).trial_days == 120


def test_strong_accepts_a_trial_between_the_default_and_the_basic_minimum() -> None:
    request = verification_request(domain_check=CheckState.PASSED)

    verify_organizer(
        request.organizer, actor=_verifier(), evidence_level="strong", trial_days=45
    )

    assert Organizer.objects.get(pk=request.organizer.pk).trial_days == 45


def test_strong_below_the_default_trial_is_refused() -> None:
    request = verification_request(domain_check=CheckState.PASSED)

    with pytest.raises(ValueError, match="at least the shortest trial"):
        verify_organizer(
            request.organizer, actor=_verifier(), evidence_level="strong", trial_days=29
        )


@override_settings(ORGANIZER_TRIAL_DAYS_BASIC=10, ORGANIZER_TRIAL_DAYS=40)
def test_the_basic_minimum_is_never_below_the_default_trial() -> None:
    request = verification_request()

    verify_organizer(request.organizer, actor=_verifier(), evidence_level="basic")

    assert Organizer.objects.get(pk=request.organizer.pk).trial_days == 40


@override_settings(ORGANIZER_TRIAL_DAYS_BASIC=120)
def test_the_basic_minimum_follows_its_setting() -> None:
    request = verification_request()
    with pytest.raises(ValueError, match="at least the shortest trial"):
        verify_organizer(
            request.organizer,
            actor=_verifier(),
            evidence_level="basic",
            trial_days=100,
        )

    verify_organizer(request.organizer, actor=_verifier(), evidence_level="basic")

    assert Organizer.objects.get(pk=request.organizer.pk).trial_days == 120


def test_an_already_verified_organizer_is_a_no_op() -> None:
    request = verification_request()
    organizer = request.organizer
    verify_organizer(organizer, actor=_verifier(), evidence_level="basic")
    count = AuditEvent.objects.count()

    again = verify_organizer(
        Organizer.objects.get(pk=organizer.pk),
        actor=_verifier(),
        evidence_level="basic",
    )

    assert again.verification_changed is False
    assert AuditEvent.objects.count() == count


def test_unverify_clears_the_level_and_records_it() -> None:
    request = verification_request()
    organizer = request.organizer
    verify_organizer(organizer, actor=_verifier(), evidence_level="basic")

    unverify_organizer(organizer, actor=_verifier(), reason=REASON)

    stored = Organizer.objects.get(pk=organizer.pk)
    assert stored.evidence_level == ""
    event = AuditEvent.objects.get(action=AuditAction.ORGANIZER_UNVERIFY)
    assert event.before is not None
    assert event.after is not None
    assert event.before["evidence_level"] == "basic"
    assert event.after["evidence_level"] == ""


def test_verifying_again_after_an_unverify_needs_a_new_request() -> None:
    request = verification_request()
    organizer = request.organizer
    verify_organizer(organizer, actor=_verifier(), evidence_level="basic")
    unverify_organizer(organizer, actor=_verifier())

    with pytest.raises(VerificationEvidenceRefused, match="no open verification"):
        verify_organizer(organizer, actor=_verifier(), evidence_level="basic")

    verification_request(
        organizer, clubs=list(Club.objects.filter(public_code__in=request.club_codes))
    )
    verify_organizer(organizer, actor=_verifier(), evidence_level="basic")
    assert Organizer.objects.get(pk=organizer.pk).is_verified


def test_a_removed_grant_no_longer_counts() -> None:
    request = verification_request()
    ClubOrganizerGrant.objects.filter(organizer=request.organizer).delete()

    _refused(request.organizer, _verifier(), "basic", NO_GRANT)


# The level the request meets now, which the admin checklist shows.


def test_evidence_level_met() -> None:
    assert evidence_level_met(verification_request()) == EvidenceLevel.BASIC
    assert (
        evidence_level_met(verification_request(domain_check=CheckState.PASSED))
        == EvidenceLevel.STRONG
    )
    assert evidence_level_met(verification_request(grant=False)) is None
    assert evidence_level_met(verification_request(event_links=[])) is None
    assert (
        evidence_level_met(
            verification_request(
                attests_honest_results=False, domain_check=CheckState.PASSED
            )
        )
        is None
    )
