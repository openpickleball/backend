"""The structured Verification Request's fields and choices (#372).
Made-up data only."""

import pytest

from apps.clubs.models import (
    CheckState,
    EvidenceLevel,
    Organizer,
    OrganizerVerificationRequest,
    SubmissionMethod,
)
from apps.clubs.tests.factories import OrganizerFactory

pytestmark = pytest.mark.django_db


def test_there_are_two_evidence_levels_only() -> None:
    assert set(EvidenceLevel.values) == {"strong", "basic"}


def test_check_states_and_submission_methods() -> None:
    assert set(CheckState.values) == {"not_run", "passed", "failed"}
    assert set(SubmissionMethod.values) == {"csv", "platform", "own_integration"}


def test_a_new_request_has_fixed_defaults_for_the_automated_checks() -> None:
    request = OrganizerVerificationRequest.objects.create(
        organizer=OrganizerFactory.create()
    )
    request.refresh_from_db()

    assert request.domain_token == ""
    assert request.domain_check == CheckState.NOT_RUN
    assert request.domain_checked_at is None
    assert request.listing_check == CheckState.NOT_RUN
    assert request.listings_checked_at is None
    assert request.listing_results == []
    assert request.accepted_evidence_level == ""
    assert request.event_links == []
    assert list(request.clubs.all()) == []


def test_a_full_save_of_a_stale_organizer_never_writes_the_evidence_level() -> None:
    organizer = OrganizerFactory.create()
    stale = Organizer.objects.get(pk=organizer.pk)
    Organizer.objects.filter(pk=organizer.pk).update(evidence_level=EvidenceLevel.BASIC)
    stale.name = "Made-up Renamed Ladder"
    stale.save()

    stored = Organizer.objects.get(pk=organizer.pk)
    assert stored.name == "Made-up Renamed Ladder"
    assert stored.evidence_level == EvidenceLevel.BASIC


def test_the_evidence_level_is_not_editable() -> None:
    field = Organizer._meta.get_field("evidence_level")
    assert field.editable is False
