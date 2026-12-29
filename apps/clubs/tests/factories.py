"""Factories for Clubs, Organizers, and their roles. Made-up data only.

``OrganizerMemberFactory`` enrolls its Account in TOTP (ADR 0043), since
Organizer authority needs MFA, unless the Account already has a method
or the test passes ``mfa=False``.
"""

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from allauth.account.models import EmailAddress
from django.contrib.auth.models import Permission
from django.utils import timezone
from factory.declarations import LazyFunction, PostGeneration, Sequence, SubFactory
from factory.django import DjangoModelFactory
from faker import Faker

from apps.accounts.mfa import has_mfa
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.invites import hash_invite_key, new_invite_key
from apps.clubs.models import (
    REMOVED_ORGANIZER_NAME,
    CheckState,
    Club,
    ClubInvite,
    ClubOrganizerGrant,
    ClubPictureReport,
    ClubPictureReportReason,
    ClubReport,
    ClubReportReason,
    ClubRole,
    ClubRoleKind,
    EvidenceLevel,
    MemberRole,
    Organizer,
    OrganizerInvite,
    OrganizerMember,
    OrganizerVerificationRequest,
    SubmissionMethod,
)
from apps.clubs.services import verify_organizer

_faker = Faker()


def _company_name() -> str:
    return str(_faker.company())[:200]


class ClubFactory(DjangoModelFactory[Club]):
    """A saved Club, created through ``objects.create`` so it gets a code."""

    class Meta:
        model = Club

    # factory_boy's declarations carry no type hints.
    name = LazyFunction(_company_name)  # type: ignore[no-untyped-call]
    city = LazyFunction(lambda: _faker.city()[:100])  # type: ignore[no-untyped-call]
    region = LazyFunction(lambda: _faker.state()[:100])  # type: ignore[no-untyped-call]


def taken_down_club(**kwargs: Any) -> Club:
    """A Club taken down by a raw write (#888), with no Audit Event or
    notice. For tests of what a taken-down Club hides and refuses;
    ``club_moderation.take_down_club`` takes one down."""
    club: Club = ClubFactory.create(**kwargs)
    club.taken_down_at = timezone.now()
    club.save(update_fields=["taken_down_at"])
    return club


class ClubReportFactory(DjangoModelFactory[ClubReport]):
    """An open Club Report, with no Audit Event (``report_club`` records
    one). The reporter has no Player unless the test gives one."""

    class Meta:
        model = ClubReport

    club = SubFactory(ClubFactory)  # type: ignore[no-untyped-call]
    reporter = SubFactory(UserFactory)  # type: ignore[no-untyped-call]
    reason = ClubReportReason.OTHER


class ClubPictureReportFactory(DjangoModelFactory[ClubPictureReport]):
    """An open Club Picture Report (#885), with no Audit Event
    (``report_club_picture`` records one)."""

    class Meta:
        model = ClubPictureReport

    club = SubFactory(ClubFactory)  # type: ignore[no-untyped-call]
    reporter = SubFactory(UserFactory)  # type: ignore[no-untyped-call]
    reason = ClubPictureReportReason.OTHER
    picture_version = "0" * 32


class OrganizerFactory(DjangoModelFactory[Organizer]):
    """A saved, unverified Organizer. Verify it through the services."""

    class Meta:
        model = Organizer

    name = LazyFunction(_company_name)  # type: ignore[no-untyped-call]


def closed_organizer() -> Organizer:
    """An Organizer closed by a raw write (#889): the closed state and the
    placeholder name, with no Audit Event. For tests of what a closed
    Organizer refuses; ``self_service.close_organizer`` closes one."""
    organizer: Organizer = OrganizerFactory.create()
    Organizer.objects.filter(pk=organizer.pk).update(
        name=REMOVED_ORGANIZER_NAME, closed_at=timezone.now()
    )
    organizer.refresh_from_db()
    return organizer


def verify_login_address(account: Any) -> Any:
    """Give ``account`` a verified row for its login address, as an admin
    role needs (#232), and return it."""
    EmailAddress.objects.update_or_create(
        user=account,
        email=account.email,
        defaults={"verified": True, "primary": True},
    )
    return account


def _enroll_member(
    member: OrganizerMember, create: bool, extracted: object, **kwargs: Any
) -> None:
    """The ``mfa`` flag: enroll the member's Account unless told not to."""
    if create and extracted is not False and not has_mfa(member.account):
        enroll_totp(member.account)


class OrganizerMemberFactory(DjangoModelFactory[OrganizerMember]):
    """An Account acting for an Organizer, as a match manager by default,
    enrolled in TOTP (``mfa=False`` leaves it without a method)."""

    class Meta:
        model = OrganizerMember
        # ``mfa`` writes its own rows; the member needs no second save.
        skip_postgeneration_save = True

    organizer = SubFactory(OrganizerFactory)  # type: ignore[no-untyped-call]
    account = SubFactory(UserFactory)  # type: ignore[no-untyped-call]
    role = MemberRole.MATCH_MANAGER
    mfa = PostGeneration(_enroll_member)  # type: ignore[no-untyped-call]


class ClubRoleFactory(DjangoModelFactory[ClubRole]):
    """An Account's admin role at a Club, the only Club Role."""

    class Meta:
        model = ClubRole

    club = SubFactory(ClubFactory)  # type: ignore[no-untyped-call]
    account = SubFactory(UserFactory)  # type: ignore[no-untyped-call]
    role = ClubRoleKind.ADMIN


class ClubOrganizerGrantFactory(DjangoModelFactory[ClubOrganizerGrant]):
    """A Club's consent for an Organizer to name it."""

    class Meta:
        model = ClubOrganizerGrant

    club = SubFactory(ClubFactory)  # type: ignore[no-untyped-call]
    organizer = SubFactory(OrganizerFactory)  # type: ignore[no-untyped-call]


class OrganizerInviteFactory(DjangoModelFactory[OrganizerInvite]):
    """An open invite to a made-up address, as a match manager.

    The key is random and not kept; pass ``key_hash=hash_invite_key(key)``
    to know it.
    """

    class Meta:
        model = OrganizerInvite

    organizer = SubFactory(OrganizerFactory)  # type: ignore[no-untyped-call]
    invited_by = SubFactory(UserFactory)  # type: ignore[no-untyped-call]
    email = Sequence(lambda n: f"invitee{n}@example.com")  # type: ignore[no-untyped-call]
    key_hash = LazyFunction(lambda: hash_invite_key(new_invite_key()))  # type: ignore[no-untyped-call]
    role = MemberRole.MATCH_MANAGER
    expires_at = LazyFunction(lambda: timezone.now() + timedelta(days=7))  # type: ignore[no-untyped-call]


class ClubInviteFactory(DjangoModelFactory[ClubInvite]):
    """An open invite to a made-up address to be a Club admin.

    The key is random and not kept; pass ``key_hash=hash_invite_key(key)``
    to know it.
    """

    class Meta:
        model = ClubInvite

    club = SubFactory(ClubFactory)  # type: ignore[no-untyped-call]
    invited_by = SubFactory(UserFactory)  # type: ignore[no-untyped-call]
    email = Sequence(lambda n: f"club.invitee{n}@example.com")  # type: ignore[no-untyped-call]
    key_hash = LazyFunction(lambda: hash_invite_key(new_invite_key()))  # type: ignore[no-untyped-call]
    expires_at = LazyFunction(lambda: timezone.now() + timedelta(days=7))  # type: ignore[no-untyped-call]


class OrganizerVerificationRequestFactory(
    DjangoModelFactory[OrganizerVerificationRequest]
):
    """An open verification request on the structured form (#372), with
    one made-up event link and both attestations, naming no Club.
    ``verification_request`` also names a Club that granted the
    Organizer, so the request meets basic evidence."""

    class Meta:
        model = OrganizerVerificationRequest

    organizer = SubFactory(OrganizerFactory)  # type: ignore[no-untyped-call]
    website = "https://example.com/made-up-ladder"
    event_links = LazyFunction(lambda: ["https://example.com/made-up-ladder/events"])  # type: ignore[no-untyped-call]
    events_per_month = 4
    matches_per_month = 60
    submission_method = SubmissionMethod.CSV
    note = "Made-up weekly ladder at a community center."
    attests_honest_results = True
    attests_void_and_unverify = True


def verification_request(
    organizer: Organizer | None = None,
    *,
    clubs: Iterable[Club] | None = None,
    grant: bool = True,
    **fields: Any,
) -> OrganizerVerificationRequest:
    """An open structured request on ``organizer`` naming ``clubs`` (one
    new Club by default), each of which granted the Organizer unless
    ``grant`` is False, so it meets basic evidence. ``fields`` go to the
    factory. Records no Audit Event."""
    organizer = organizer or OrganizerFactory.create()
    request: OrganizerVerificationRequest = OrganizerVerificationRequestFactory.create(
        organizer=organizer, **fields
    )
    named = list(clubs) if clubs is not None else [ClubFactory.create()]
    request.club_codes = [club.public_code for club in named]
    request.save(update_fields=["club_codes"])
    if grant:
        for club in named:
            ClubOrganizerGrant.objects.get_or_create(club=club, organizer=organizer)
    return request


def request_form_body(**changes: Any) -> dict[str, Any]:
    """A valid body for ``request_organizer_verification`` (#372), with
    made-up links and every attestation; ``changes`` replace keys."""
    body: dict[str, Any] = {
        "event_links": ["https://example.com/made-up-ladder/events"],
        "events_per_month": 4,
        "matches_per_month": 60,
        "submission_method": "csv",
        "attests_honest_results": True,
        "attests_void_and_unverify": True,
    }
    body.update(changes)
    return body


def request_form(**changes: Any) -> Any:
    """A valid ``VerificationRequestForm`` for ``request_verification``
    (#372); ``changes`` replace fields."""
    from apps.clubs.self_service import VerificationRequestForm

    fields: dict[str, Any] = {
        "event_links": ("https://example.com/made-up-ladder/events",),
        "events_per_month": 4,
        "matches_per_month": 60,
        "submission_method": SubmissionMethod.CSV,
        "attests_honest_results": True,
        "attests_void_and_unverify": True,
    }
    fields.update(changes)
    return VerificationRequestForm(**fields)


def qualify_for_verify(
    organizer: Organizer, *, evidence_level: str = EvidenceLevel.BASIC
) -> None:
    """Give ``organizer`` an open request that meets ``evidence_level``,
    unless it already has an open request. Strong sets the request's
    domain check to passed, which only #373's check does for real."""
    if OrganizerVerificationRequest.objects.filter(
        organizer=organizer, closed_at__isnull=True
    ).exists():
        return
    domain_check = (
        CheckState.PASSED
        if evidence_level == EvidenceLevel.STRONG
        else CheckState.NOT_RUN
    )
    verification_request(organizer, domain_check=domain_check)


def end_trial_for_test(organizer: Organizer) -> Organizer:
    """End ``organizer``'s trial (#371) with a direct write. Test setup only.

    The daily task ``apps.clubs.trials.end_organizer_trials`` is the real
    path; this skips its conditions and records no Audit Event, so a test
    can start from a trusted, post-trial Organizer.
    """
    organizer.trial_ended_at = timezone.now()
    organizer.save(update_fields=["trial_ended_at"])
    return organizer


def verify(
    organizer: Organizer,
    *,
    trial: bool = False,
    evidence_level: str = EvidenceLevel.BASIC,
) -> Organizer:
    """Verify ``organizer`` through ``verify_organizer``, the real path.

    The verifier is a new Account with ``clubs.verify_organizer`` that is
    not a member of the Organizer. Verifying needs an open request that
    meets ``evidence_level`` (#372): unless one is open, a qualifying one
    is built first (``qualify_for_verify``), with a Club grant. Records
    the verify Audit Event and the request's close event. Verifying
    starts a trial (#371, ADR 0064); unless ``trial`` is True, it is ended
    at once with ``end_trial_for_test``, so the Organizer is a trusted
    submitter as before the trial existed.
    """
    verifier = UserFactory.create()
    verifier.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    qualify_for_verify(organizer, evidence_level=evidence_level)
    # The verifier names the open request, as after a withdrawal they must.
    reviewed = OrganizerVerificationRequest.objects.filter(
        organizer=organizer, closed_at__isnull=True
    ).first()
    verified = verify_organizer(
        organizer,
        actor=verifier,
        evidence_level=evidence_level,
        reviewed_request=None if reviewed is None else reviewed.pk,
    )
    if not trial:
        end_trial_for_test(verified)
    return verified


def verified_organizer(
    *,
    trial: bool = False,
    evidence_level: str = EvidenceLevel.BASIC,
    **kwargs: Any,
) -> Organizer:
    """A new Organizer, verified through the services on ``evidence_level``,
    out of its trial unless ``trial`` is True."""
    organizer: Organizer = OrganizerFactory.create(**kwargs)
    return verify(organizer, trial=trial, evidence_level=evidence_level)
