"""The admin shows the structured request and a moderator checklist (#372).

The request page shows every field of the form, the old statement, the
automated check fields, and a read-only checklist from the same function
``verify_organizer`` uses. The Organizer admin's verify action needs an
evidence level, refuses too little evidence per Organizer by OPEN Code
only, and shows the accepted level. Nothing of the request is shown on
the Organizer page. Made-up data only.
"""

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.admin import EVIDENCE_LEVEL_PROBLEM, TRIAL_DAYS_PROBLEM
from apps.clubs.models import (
    CheckState,
    EvidenceLevel,
    MemberRole,
    Organizer,
    OrganizerVerificationRequest,
    SubmissionMethod,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    verification_request,
)
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db

ORGANIZER_CHANGELIST = "admin:clubs_organizer_changelist"
REQUEST_CHANGE = "admin:clubs_organizerverificationrequest_change"
NAME = "Made-up Organizer Person"
WEBSITE = "https://example.com/made-up-website"
LINK = "https://example.com/made-up-ladder/spring"
NOTE = "Made-up note about the weekly ladder."
PLATFORM = "Made-up Bracket App"
REASON = "Made-up reason: checked the listing."


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _page(client: Client, request: OrganizerVerificationRequest) -> str:
    response = client.get(reverse(REQUEST_CHANGE, args=[request.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _verify(client: Client, organizer: Organizer, **data: str) -> list[str]:
    response = client.post(
        reverse(ORGANIZER_CHANGELIST),
        {
            "action": "verify_selected",
            "_selected_action": [str(organizer.pk)],
            "reason": REASON,
            **data,
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(m) for m in get_messages(response.wsgi_request)]


def test_the_request_page_shows_every_field_and_the_checklist() -> None:
    granted, named = ClubFactory.create_batch(2)
    request = verification_request(
        OrganizerFactory.create(name=NAME),
        clubs=[granted],
        website=WEBSITE,
        event_links=[LINK, "https://example.com/made-up-ladder/fall"],
        events_per_month=3,
        matches_per_month=45,
        submission_method=SubmissionMethod.PLATFORM,
        platform_name=PLATFORM,
        note=NOTE,
    )
    request.club_codes = [granted.public_code, named.public_code]
    request.save(update_fields=["club_codes"])

    page = _page(_client(_moderator()), request)

    for text in (
        WEBSITE,
        LINK,
        "https://example.com/made-up-ladder/fall",
        PLATFORM,
        NOTE,
        "A platform",
        granted.public_code,
        named.public_code,
        "Moderator checklist",
        "Event listings given: 2",
        f"{granted.public_code}: allowed this organizer",
        f"{named.public_code}: has not allowed this organizer",
        "Attestations: all given",
        "Domain check: Not run",
        "Listing check: Not run",
        "Evidence level met now: Basic",
        "Accepted evidence level",
    ):
        assert text in page, text
    assert NAME not in page


def test_the_checklist_says_when_there_is_not_enough_to_verify() -> None:
    request = verification_request(grant=False, attests_honest_results=False)

    page = _page(_client(_moderator()), request)

    assert "Evidence level met now: Not enough to verify" in page
    assert "Attestations: missing" in page


def test_the_checklist_shows_strong_with_a_passed_domain_check() -> None:
    request = verification_request(domain_check=CheckState.PASSED)

    page = _page(_client(_moderator()), request)

    assert "Evidence level met now: Strong" in page
    assert "Domain check: Passed" in page


def test_a_closed_old_request_shows_its_statement() -> None:
    request = verification_request(
        event_links=[],
        statement="Made-up old statement.",
        closed_at="2026-11-01T00:00:00Z",
    )

    page = _page(_client(_moderator()), request)

    assert "Made-up old statement." in page


def test_a_member_moderator_cannot_open_their_organizers_request() -> None:
    request = verification_request(note=NOTE)
    moderator = _moderator()
    OrganizerMemberFactory.create(
        organizer=request.organizer, account=moderator, role=MemberRole.ADMIN
    )

    response = _client(moderator).get(reverse(REQUEST_CHANGE, args=[request.pk]))

    assert response.status_code in (302, 404)
    assert NOTE not in response.content.decode()


def test_the_organizer_page_shows_the_level_and_nothing_of_the_request() -> None:
    request = verification_request(website=WEBSITE, note=NOTE)
    client = _client(_moderator())
    _verify(client, request.organizer, evidence_level="basic")

    page = client.get(
        reverse("admin:clubs_organizer_change", args=[request.organizer.pk])
    ).content.decode()

    assert "Evidence level" in page
    assert "Basic" in page
    assert NOTE not in page
    assert WEBSITE not in page


def test_the_changelist_has_an_evidence_level_select() -> None:
    OrganizerFactory.create()
    page = _client(_moderator()).get(reverse(ORGANIZER_CHANGELIST)).content.decode()
    assert 'name="evidence_level"' in page


def test_verify_as_basic_sets_the_level_and_the_basic_trial() -> None:
    request = verification_request()

    messages = _verify(_client(_moderator()), request.organizer, evidence_level="basic")

    organizer = Organizer.objects.get(pk=request.organizer.pk)
    assert messages == ["1 organizer(s) verified."]
    assert organizer.is_verified
    assert organizer.evidence_level == EvidenceLevel.BASIC
    assert organizer.trial_days == 90
    event = AuditEvent.objects.get(action=AuditAction.ORGANIZER_VERIFY)
    assert event.after is not None
    assert event.after["evidence_level"] == "basic"
    assert event.reason == REASON


@pytest.mark.parametrize("level", [None, "", "weak"])
def test_verify_without_a_valid_level_changes_nothing(level: str | None) -> None:
    request = verification_request()
    data = {} if level is None else {"evidence_level": level}

    messages = _verify(_client(_moderator()), request.organizer, **data)

    assert messages == [EVIDENCE_LEVEL_PROBLEM]
    assert not Organizer.objects.get(pk=request.organizer.pk).is_verified
    assert not AuditEvent.objects.exists()


def test_refused_evidence_warns_by_code_and_others_still_verify() -> None:
    refused = verification_request(OrganizerFactory.create(name=NAME), grant=False)
    accepted = verification_request()
    response = _client(_moderator()).post(
        reverse(ORGANIZER_CHANGELIST),
        {
            "action": "verify_selected",
            "_selected_action": [str(refused.organizer.pk), str(accepted.organizer.pk)],
            "reason": REASON,
            "evidence_level": "basic",
        },
        follow=True,
    )
    messages = [str(m) for m in get_messages(response.wsgi_request)]

    assert (
        f"{refused.organizer.public_code} was not verified: No club named on the "
        "request has allowed this organizer to name it."
    ) in messages
    assert "1 organizer(s) verified." in messages
    assert all(NAME not in message for message in messages)
    assert not Organizer.objects.get(pk=refused.organizer.pk).is_verified
    assert Organizer.objects.get(pk=accepted.organizer.pk).is_verified


def test_verify_with_no_open_request_is_refused_by_code() -> None:
    organizer = OrganizerFactory.create()

    messages = _verify(_client(_moderator()), organizer, evidence_level="basic")

    assert messages == [
        f"{organizer.public_code} was not verified: This organizer has no open "
        "verification request. Verify only on one."
    ]
    assert not AuditEvent.objects.exists()


def test_strong_is_refused_until_the_domain_check_passes() -> None:
    request = verification_request()

    messages = _verify(
        _client(_moderator()), request.organizer, evidence_level="strong"
    )

    assert messages == [
        f"{request.organizer.public_code} was not verified: Strong evidence needs "
        "a passed domain check."
    ]


@override_settings(ORGANIZER_TRIAL_DAYS=30, ORGANIZER_TRIAL_DAYS_BASIC=90)
def test_trial_days_are_checked_against_the_chosen_level() -> None:
    basic = verification_request()
    strong = verification_request(domain_check=CheckState.PASSED)
    client = _client(_moderator())

    refused = _verify(client, basic.organizer, evidence_level="basic", trial_days="60")
    _verify(client, strong.organizer, evidence_level="strong", trial_days="60")

    assert refused == [TRIAL_DAYS_PROBLEM]
    assert not Organizer.objects.get(pk=basic.organizer.pk).is_verified
    assert Organizer.objects.get(pk=strong.organizer.pk).trial_days == 60
