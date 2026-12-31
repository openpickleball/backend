"""Factories for Partner Applications. Made-up data only."""

from typing import TYPE_CHECKING, Any

from django.contrib.auth.models import Permission
from django.utils import timezone
from factory.declarations import LazyFunction, SubFactory
from factory.django import DjangoModelFactory
from faker import Faker

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
)
from apps.partners.approval import review_version
from apps.partners.models import (
    APPROVAL_FIELDS,
    ASSISTANT_FIELDS,
    LINKING_FIELDS,
    REQUEST_FIELDS,
    ClubApplicationGrant,
    OrganizerApplicationGrant,
    PartnerApplication,
)
from apps.partners.scopes import ScopeSet

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

_faker = Faker()

# The raw client secret of every ``linking_application()``. Made up.
LINKING_SECRET = "made-up-linking-client-secret-for-tests-only"
LINKING_REDIRECT_URI = "https://partner.example.com/oauth/callback"


class PartnerApplicationFactory(DjangoModelFactory[PartnerApplication]):
    """A saved, unapproved, confidential client credentials application.

    Its client secret is stored hashed, so a test that needs the raw secret
    passes ``client_secret`` itself.
    """

    class Meta:
        model = PartnerApplication

    # factory_boy's declarations carry no type hints.
    name = LazyFunction(lambda: f"{_faker.company()} App"[:255])  # type: ignore[no-untyped-call]
    client_type = PartnerApplication.CLIENT_CONFIDENTIAL
    authorization_grant_type = PartnerApplication.GRANT_CLIENT_CREDENTIALS


class OrganizerApplicationGrantFactory(DjangoModelFactory[OrganizerApplicationGrant]):
    """An Organizer's grant to a new Partner Application."""

    class Meta:
        model = OrganizerApplicationGrant

    organizer = SubFactory(OrganizerFactory)  # type: ignore[no-untyped-call]
    application = SubFactory(PartnerApplicationFactory)  # type: ignore[no-untyped-call]


class ClubApplicationGrantFactory(DjangoModelFactory[ClubApplicationGrant]):
    """A Club's grant to a new Partner Application (#556)."""

    class Meta:
        model = ClubApplicationGrant

    club = SubFactory(ClubFactory)  # type: ignore[no-untyped-call]
    application = SubFactory(PartnerApplicationFactory)  # type: ignore[no-untyped-call]


def approve(
    application: PartnerApplication, scope_set: ScopeSet = ScopeSet.SUBMITTER
) -> PartnerApplication:
    """Approve a saved application with ``scope_set``, for tests only.

    A test-only shortcut that skips the approval service
    (``apps.partners.approval``): no actor check, no approval rules. It
    writes ``approved_at``, ``approved_by``, and ``scope_set`` through
    ``update_fields``, the only write path the model allows, and sets
    ``is_sandbox`` to False, as the approval service does (#74). It records
    no Audit Event. The default Scope Set is the widest, so a test that
    needs fewer scopes passes a narrower one.
    """
    application.approved_at = timezone.now()
    application.approved_by = UserFactory.create()
    application.scope_set = scope_set
    application.is_sandbox = False
    application.save(update_fields=[*APPROVAL_FIELDS, "is_sandbox"])
    return application


def approved_application(
    scope_set: ScopeSet = ScopeSet.SUBMITTER, **kwargs: Any
) -> PartnerApplication:
    """A new application, approved with ``approve``."""
    application: PartnerApplication = PartnerApplicationFactory.create(**kwargs)
    return approve(application, scope_set)


def reviewer(**kwargs: Any) -> "_User":
    """A new Account with TOTP and ``partners.review_partnerapplication``,
    which may review applications through ``apps.partners.approval``."""
    account: _User = UserFactory.create(mfa=True, **kwargs)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="partners", codename="review_partnerapplication"
        )
    )
    return account


def reviewable_application(
    scope_set: ScopeSet = ScopeSet.SUBMITTER, **kwargs: Any
) -> PartnerApplication:
    """A new, unapproved application that meets the approval rules.

    Its owner Account has TOTP, it requested ``scope_set``, its redirect
    URI uses https, it has a security contact, and its partner accepted
    the sharing rules, and its owner asked for production access (an
    open request, written with ``open_request``). With no ``organizer`` it
    is a platform; pass a verified Organizer for an Organizer-owned one,
    whose owner is then made its admin member.
    Made-up data only.
    """
    kwargs.setdefault("user", UserFactory.create(mfa=True))
    kwargs.setdefault("requested_scope_set", scope_set)
    kwargs.setdefault("redirect_uris", "https://partner.example.com/callback")
    kwargs.setdefault("security_contact_email", _faker.safe_email())
    kwargs.setdefault("sharing_rules_accepted_at", timezone.now())
    application: PartnerApplication = PartnerApplicationFactory.create(**kwargs)
    if application.organizer_id is not None and application.user_id is not None:
        # The owner administers its owning Organizer (#430). mfa=False
        # leaves the owner's MFA as the caller made it.
        OrganizerMemberFactory.create(
            organizer_id=application.organizer_id,
            account_id=application.user_id,
            role=MemberRole.ADMIN,
            mfa=False,
        )
    return open_request(application)


def review_versions(applications: list[PartnerApplication]) -> dict[str, str]:
    """The review version of each stored application, as the changelist
    posts it with an approving action (#631): ``review_version_<pk>``.

    For a test that posts an action; the list's hidden inputs themselves
    are tested in ``test_fix_approve_reviewed_version``."""
    return {
        f"review_version_{app.pk}": review_version(
            PartnerApplication.objects.get(pk=app.pk)
        )
        for app in applications
    }


def open_request(application: PartnerApplication) -> PartnerApplication:
    """Open a production access request on a saved application, for tests.

    A test-only shortcut that skips ``apps.partners.registration``: no
    MFA check and no Audit Event. It writes ``production_requested_at``
    through ``update_fields``, the only write path the model allows.
    """
    application.production_requested_at = timezone.now()
    application.save(update_fields=list(REQUEST_FIELDS))
    return application


def approve_linking(application: PartnerApplication) -> PartnerApplication:
    """Approve a saved, approved application for Log in with OPEN (#75),
    for tests only.

    A test-only shortcut that skips the approval service: no actor check,
    no rules, no Audit Event. It writes ``linking_approved_at`` and
    ``linking_approved_by`` through ``update_fields``, the only write path
    the model allows. The application must be approved (a check
    constraint).
    """
    application.linking_approved_at = timezone.now()
    application.linking_approved_by = UserFactory.create()
    application.save(update_fields=list(LINKING_FIELDS))
    return application


def linking_application(
    scope_set: ScopeSet = ScopeSet.SUBMITTER, **kwargs: Any
) -> PartnerApplication:
    """A new confidential application, approved with ``scope_set`` and
    approved for Log in with OPEN through the test shortcuts, with one
    https redirect URI (``LINKING_REDIRECT_URI``) and the raw client
    secret ``LINKING_SECRET``. Made-up data only."""
    kwargs.setdefault("client_secret", LINKING_SECRET)
    kwargs.setdefault("redirect_uris", LINKING_REDIRECT_URI)
    kwargs.setdefault("user", UserFactory.create(mfa=True))
    return approve_linking(approved_application(scope_set, **kwargs))


def mark_assistant(application: PartnerApplication) -> PartnerApplication:
    """Make a saved, unapproved application an AI assistant (#942), for
    tests only.

    A test-only shortcut that skips the approval service: no actor check
    and no Audit Event. A public client with no Scope Set requested, as
    ``apps.partners.approval.set_assistant`` leaves it.
    """
    application.is_assistant = True
    application.client_type = PartnerApplication.CLIENT_PUBLIC
    application.requested_scope_set = ScopeSet.NONE
    application.save(
        update_fields=[*ASSISTANT_FIELDS, "client_type", "requested_scope_set"]
    )
    return application


def assistant_application(
    *, approved: bool = True, linking: bool = True, **kwargs: Any
) -> PartnerApplication:
    """A new AI assistant (#942) that meets the approval rules, with one
    https redirect URI (``LINKING_REDIRECT_URI``), approved for production
    and for Log in with OPEN through the test shortcuts unless told not
    to. Its stored secret is ``LINKING_SECRET``, which it can never use.
    Made-up data only."""
    kwargs.setdefault("client_secret", LINKING_SECRET)
    kwargs.setdefault("redirect_uris", LINKING_REDIRECT_URI)
    application = mark_assistant(reviewable_application(**kwargs))
    if approved:
        application.production_requested_at = None
        application.save(update_fields=list(REQUEST_FIELDS))
        approve(application, ScopeSet.NONE)
        if linking:
            approve_linking(application)
    return application
