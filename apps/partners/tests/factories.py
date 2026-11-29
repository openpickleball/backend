"""Factories for Partner Applications. Made-up data only."""

from typing import Any

from django.utils import timezone
from factory.declarations import LazyFunction, SubFactory
from factory.django import DjangoModelFactory
from faker import Faker

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerFactory
from apps.partners.models import (
    APPROVAL_FIELDS,
    OrganizerApplicationGrant,
    PartnerApplication,
)
from apps.partners.scopes import ScopeSet

_faker = Faker()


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


def approve(
    application: PartnerApplication, scope_set: ScopeSet = ScopeSet.SUBMITTER
) -> PartnerApplication:
    """Approve a saved application with ``scope_set``, for tests only.

    It stands in for the approval service (#29), which does not exist yet.
    It writes ``approved_at``, ``approved_by``, and ``scope_set`` through
    ``update_fields``, the only write path the model allows. It records no
    Audit Event. The default Scope Set holds every scope, so a test that
    needs fewer passes ``ScopeSet.READ_ONLY``.
    """
    application.approved_at = timezone.now()
    application.approved_by = UserFactory.create()
    application.scope_set = scope_set
    application.save(update_fields=list(APPROVAL_FIELDS))
    return application


def approved_application(
    scope_set: ScopeSet = ScopeSet.SUBMITTER, **kwargs: Any
) -> PartnerApplication:
    """A new application, approved with ``approve``."""
    application: PartnerApplication = PartnerApplicationFactory.create(**kwargs)
    return approve(application, scope_set)
