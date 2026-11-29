"""The moderator checklist shows the automated checks (#373, ADR 0064).

Beside the check states, the request page lists each event listing's
result by position with plain reason text and whether it is on the
Organizer's domain, whether the submitting admin's verified address is
on the website host (information only, never the address), and earlier
Organizers by OPEN Code that share the domain or a member and were
refused, unverified, or reported. None of it changes the evidence level
the request meets. Every value is escaped. Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import delete_access_row, save_access_row
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.models import (
    CheckState,
    MemberRole,
    Organizer,
    OrganizerMember,
    OrganizerReport,
    OrganizerReportReason,
    OrganizerVerificationRequest,
)
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verification_request,
    verify,
    verify_login_address,
)
from apps.clubs.verification_checks import (
    RepeatApplicant,
    address_on_website,
    repeat_applicants,
)
from apps.clubs.verification_requests import (
    close_verification_request,
    evidence_level_met,
)
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db

REQUEST_CHANGE = "admin:clubs_organizerverificationrequest_change"
WEBSITE = "https://example.com/made-up-ladder"
RESULTS = [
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
        "reason": "redirect",
        "status": 301,
        "on_domain": False,
        "redirect_host": "<b>listings.example.com</b>",
    },
    {
        "position": 3,
        "result": "failed",
        "reason": "not_https",
        "status": None,
        "on_domain": None,
        "redirect_host": None,
    },
]


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _verifier() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return account


def _page(request: OrganizerVerificationRequest) -> str:
    client = Client()
    client.force_login(_moderator())
    response = client.get(reverse(REQUEST_CHANGE, args=[request.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _submitted(
    website: str = WEBSITE, *, email: str = "made.up.admin@example.com", **fields: Any
) -> tuple[OrganizerVerificationRequest, User]:
    request = verification_request(website=website, **fields)
    admin: User = UserFactory.create(email=email)
    OrganizerMemberFactory.create(
        organizer=request.organizer, account=admin, role=MemberRole.ADMIN
    )
    record_event(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE,
        target=request,
        actor=admin,
        after={"organizer": request.organizer.public_code},
    )
    return request, admin


# Listing results


def test_the_page_lists_each_link_result_escaped() -> None:
    request, _ = _submitted(
        listing_check=CheckState.FAILED,
        listings_checked_at=timezone.now(),
        listing_results=RESULTS,
    )

    page = _page(request)

    assert "Listing 1: passed, answered; on the organizer&#x27;s domain" in page
    assert (
        "Listing 2: failed, redirected to &lt;b&gt;listings.example.com&lt;/b&gt;;"
        " not on the organizer&#x27;s domain" in page
    )
    assert "Listing 3: failed, not served over https; no domain to compare" in page
    assert "<b>listings.example.com</b>" not in page


def test_a_stored_value_this_code_did_not_write_reads_as_unknown() -> None:
    request, _ = _submitted(listing_results=[{"position": "<i>x</i>"}, "junk"])

    page = _page(request)

    assert "<i>x</i>" not in page
    assert "unknown" in page


# The submitting admin's address


def test_a_verified_primary_address_on_the_website_host_is_yes() -> None:
    request, admin = _submitted()
    verify_login_address(admin)

    assert address_on_website(request) == "yes"
    page = _page(request)
    assert "Submitting admin's verified address is on the website host: yes" in page
    assert admin.email not in page


@pytest.mark.parametrize(
    ("email", "verified", "primary", "answer"),
    [
        ("made.up.admin@example.com", False, True, "no"),
        ("made.up.admin@example.com", True, False, "no"),
        ("made.up.admin@mail.example.com", True, True, "no"),
        ("made.up.admin@other.example.org", True, True, "no"),
    ],
)
def test_otherwise_it_is_no(
    email: str, verified: bool, primary: bool, answer: str
) -> None:
    request, admin = _submitted(email=email)
    EmailAddress.objects.create(
        user=admin, email=admin.email, verified=verified, primary=primary
    )

    assert address_on_website(request) == answer


def test_no_website_and_no_submitter() -> None:
    no_website, _ = _submitted(website="")
    unknown = verification_request(website=WEBSITE)

    assert address_on_website(no_website) == "no website"
    assert address_on_website(unknown) == "unknown"


def test_the_address_line_never_sets_the_domain_check() -> None:
    request, admin = _submitted()
    verify_login_address(admin)

    _page(request)

    request.refresh_from_db()
    assert request.domain_check == CheckState.NOT_RUN
    level = evidence_level_met(request)
    assert level is not None
    assert level.value == "basic"


# Repeat applicants


def _refused(website: str, links: list[str] | None = None) -> Organizer:
    other = verification_request(
        website=website,
        event_links=links or ["https://made-up.example.net/events"],
    )
    close_verification_request(other, actor=_verifier(), reason="Made-up reason.")
    return other.organizer


def test_a_refused_organizer_on_the_same_domain_is_listed() -> None:
    request, _ = _submitted()
    same_host = _refused("https://example.com/other-page")
    subdomain = _refused(
        "https://made-up.example.org", ["https://events.example.com/made-up"]
    )
    _refused("https://notexample.com/")
    _refused("https://example.com.other.test/")
    # Closed by a verify, not refused.
    verify(OrganizerFactory.create())

    applicants = repeat_applicants(request, viewer=_moderator())

    assert applicants == sorted(
        [
            RepeatApplicant(same_host.public_code, True, False, False, True, False),
            RepeatApplicant(subdomain.public_code, True, False, False, True, False),
        ],
        key=lambda applicant: applicant.organizer,
    )


def test_a_parent_domain_is_not_a_match() -> None:
    request, _ = _submitted("https://events.example.com/")
    _refused("https://example.com/")

    assert repeat_applicants(request, viewer=_moderator()) == []


def test_no_website_matches_no_domain() -> None:
    request, _ = _submitted(website="")
    _refused("https://example.com/")

    assert repeat_applicants(request, viewer=_moderator()) == []


def test_a_closed_unflagged_organizer_is_not_listed() -> None:
    request, admin = _submitted()
    clean = verification_request(website="https://example.com/clean")
    OrganizerMemberFactory.create(organizer=clean.organizer, account=admin)

    assert repeat_applicants(request, viewer=_moderator()) == []


def test_a_current_member_of_an_unverified_organizer_is_listed() -> None:
    request, admin = _submitted()
    other = OrganizerFactory.create()
    verification_request(
        other,
        website="https://made-up.example.net/",
        event_links=["https://made-up.example.net/events"],
    )
    verify(other)
    OrganizerMemberFactory.create(organizer=other, account=admin)
    unverify_organizer(other, actor=_verifier(), reason="Made-up reason.")

    [applicant] = repeat_applicants(request, viewer=_moderator())

    assert applicant == RepeatApplicant(
        other.public_code, False, True, False, False, True
    )


def test_a_past_member_from_the_audit_events_is_listed() -> None:
    request, admin = _submitted()
    reported = OrganizerFactory.create()
    staff = UserFactory.create()
    membership = OrganizerMember(
        organizer=reported, account=admin, role=MemberRole.MATCH_MANAGER
    )
    save_access_row(membership, actor=staff)
    delete_access_row(membership, actor=staff)
    OrganizerReport.objects.create(
        organizer=reported,
        reporter=UserFactory.create(),
        reason=OrganizerReportReason.values[0],
    )

    [applicant] = repeat_applicants(request, viewer=_moderator())

    assert applicant == RepeatApplicant(
        reported.public_code, False, False, True, False, True
    )


def test_a_past_member_of_this_organizer_links_to_their_current_one() -> None:
    request, _ = _submitted(website="")
    former: User = UserFactory.create()
    staff = UserFactory.create()
    membership = OrganizerMember(
        organizer=request.organizer, account=former, role=MemberRole.MATCH_MANAGER
    )
    save_access_row(membership, actor=staff)
    delete_access_row(membership, actor=staff)
    elsewhere = OrganizerFactory.create()
    OrganizerMemberFactory.create(organizer=elsewhere, account=former)
    OrganizerReport.objects.create(
        organizer=elsewhere,
        reporter=UserFactory.create(),
        reason=OrganizerReportReason.values[0],
    )

    assert [
        applicant.organizer
        for applicant in repeat_applicants(request, viewer=_moderator())
    ] == [elsewhere.public_code]


def test_the_page_lists_repeat_applicants_by_code_only() -> None:
    request, admin = _submitted()
    other = _refused("https://example.com/other")
    OrganizerMemberFactory.create(organizer=other, account=admin)

    page = _page(request)

    assert f"{other.public_code}: refused; matched by domain and member" in page
    assert other.name not in page
    assert admin.email not in page


def test_the_page_says_when_there_are_none() -> None:
    request, _ = _submitted()

    assert "Repeat applicants: none found" in _page(request)
