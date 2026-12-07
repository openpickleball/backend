"""The Account that verified an Organizer never acts for it through an
application it owns (#231, ADR 0114).

A grant to an application owned by the Organizer's verifier is refused,
and so is a verify or unverify by an Account that owns an application
the Organizer owns or granted. Made-up data only.
"""

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.services import (
    NotAllowedToVerify,
    unverify_organizer,
    verify_organizer,
)
from apps.clubs.tests.factories import (
    OrganizerFactory,
    qualify_for_verify,
    verified_organizer,
)
from apps.partners.models import (
    VERIFIER_APPLICATION_MESSAGE,
    OrganizerApplicationGrant,
    PartnerApplication,
)
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
)

pytestmark = pytest.mark.django_db


def _verifier() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return account


def _verified_by(organizer: Organizer) -> User:
    verifier = organizer.verified_by
    assert verifier is not None
    return verifier


def test_a_grant_to_the_verifiers_application_is_refused() -> None:
    organizer = verified_organizer()
    application = PartnerApplicationFactory.create(user=_verified_by(organizer))

    with pytest.raises(ValidationError) as error:
        OrganizerApplicationGrantFactory.create(
            organizer=organizer, application=application
        )

    assert error.value.message_dict == {"application": [VERIFIER_APPLICATION_MESSAGE]}
    assert not OrganizerApplicationGrant.objects.filter(organizer=organizer).exists()


def test_clean_refuses_a_grant_to_the_verifiers_application() -> None:
    organizer = verified_organizer()
    application = PartnerApplicationFactory.create(user=_verified_by(organizer))
    grant = OrganizerApplicationGrant(organizer=organizer, application=application)

    with pytest.raises(ValidationError) as error:
        grant.full_clean()

    assert error.value.message_dict["application"] == [VERIFIER_APPLICATION_MESSAGE]


def test_a_grant_to_another_accounts_application_is_kept() -> None:
    organizer = verified_organizer()
    application = PartnerApplicationFactory.create(user=UserFactory.create())

    grant = OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )

    grant.full_clean()
    assert grant.pk is not None


def test_an_unverified_organizer_grants_any_application() -> None:
    organizer = OrganizerFactory.create()
    application = PartnerApplicationFactory.create(user=UserFactory.create())

    grant = OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )

    assert grant.pk is not None


def test_application_clean_refuses_the_verifier_as_owner_of_its_application() -> None:
    organizer = verified_organizer()
    application = PartnerApplication(
        name="Made-up App",
        user=_verified_by(organizer),
        organizer=organizer,
        client_type=PartnerApplication.CLIENT_CONFIDENTIAL,
        authorization_grant_type=PartnerApplication.GRANT_CLIENT_CREDENTIALS,
    )

    with pytest.raises(ValidationError) as error:
        application.clean()

    assert error.value.message_dict["organizer"] == [VERIFIER_APPLICATION_MESSAGE]


def test_verify_is_refused_to_the_owner_of_a_granted_application() -> None:
    organizer = OrganizerFactory.create()
    actor = _verifier()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=PartnerApplicationFactory.create(user=actor)
    )
    qualify_for_verify(organizer)

    with pytest.raises(NotAllowedToVerify):
        verify_organizer(organizer, actor=actor, evidence_level="basic")

    organizer.refresh_from_db()
    assert not organizer.is_verified


def test_verify_is_refused_to_the_owner_of_an_owned_application() -> None:
    organizer = OrganizerFactory.create()
    actor = _verifier()
    PartnerApplicationFactory.create(user=actor, organizer=organizer)
    qualify_for_verify(organizer)

    with pytest.raises(NotAllowedToVerify):
        verify_organizer(organizer, actor=actor, evidence_level="basic")

    organizer.refresh_from_db()
    assert not organizer.is_verified


def test_unverify_is_refused_to_the_owner_of_a_granted_application() -> None:
    organizer = verified_organizer()
    actor = _verifier()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=PartnerApplicationFactory.create(user=actor)
    )

    with pytest.raises(NotAllowedToVerify):
        unverify_organizer(organizer, actor=actor)

    organizer.refresh_from_db()
    assert organizer.is_verified


def test_another_verifier_still_verifies() -> None:
    organizer = OrganizerFactory.create()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer,
        application=PartnerApplicationFactory.create(user=UserFactory.create()),
    )
    qualify_for_verify(organizer)

    verify_organizer(organizer, actor=_verifier(), evidence_level="basic")

    organizer.refresh_from_db()
    assert organizer.is_verified
