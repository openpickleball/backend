"""The owning Organizer's admin check waits for a member change (#430).

A removal or demotion takes the Organizer row ``FOR UPDATE`` before it
changes the membership. Registration read the membership with no lock,
so while a removal was in flight it still made an Organizer-owned
application for an Account that was no longer an admin. It now locks the
Organizer row after the Account, so it waits and sees the removal. Runs
in real transactions, with Audit Events switched off. Made-up data only.
"""

import threading

import pytest
from allauth.account.models import EmailAddress
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import services as audit_services
from apps.clubs.models import EvidenceLevel, MemberRole, Organizer, OrganizerMember
from apps.clubs.tests.factories import OrganizerFactory, OrganizerMemberFactory
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    InvalidOrganizer,
    Registration,
    register_application,
)
from apps.partners.scopes import ScopeSet

pytestmark = pytest.mark.django_db(transaction=True)


def _verified_without_events() -> Organizer:
    """Verified by a raw write: the audit table refuses the teardown's
    flush once it has a row."""
    organizer: Organizer = OrganizerFactory.create()
    Organizer.objects.filter(pk=organizer.pk).update(
        verified_at=timezone.now(),
        verified_by=UserFactory.create(),
        evidence_level=EvidenceLevel.BASIC,
        trial_ended_at=timezone.now(),
    )
    return Organizer.objects.get(pk=organizer.pk)


def test_registration_waits_for_a_removal_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audit_services, "record_event", lambda **kwargs: None)
    account: User = UserFactory.create(mfa=True)
    EmailAddress.objects.create(user=account, email=account.email, verified=True)
    organizer = _verified_without_events()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    locked = threading.Event()
    release = threading.Event()
    outcome: list[str] = []

    def remove() -> None:
        try:
            with transaction.atomic():
                Organizer.objects.select_for_update().get(pk=organizer.pk)
                locked.set()
                release.wait(timeout=10)
                OrganizerMember.objects.filter(
                    organizer=organizer, account=account
                ).delete()
        finally:
            connection.close()

    def register() -> None:
        try:
            locked.wait(timeout=10)
            register_application(
                actor=account,
                registration=Registration(
                    name="Made-up Partner App",
                    purpose="Made-up purpose.",
                    requested_scope_set=ScopeSet.READ_ONLY,
                    security_contact_email="security@example.org",
                    redirect_uris=(),
                    organizer_code=organizer.public_code,
                ),
            )
            outcome.append("registered")
        except InvalidOrganizer:
            outcome.append("refused")
        finally:
            connection.close()

    remover = threading.Thread(target=remove)
    registrar = threading.Thread(target=register)
    remover.start()
    registrar.start()
    registrar.join(timeout=1)
    release.set()
    remover.join(timeout=30)
    registrar.join(timeout=30)

    assert outcome == ["refused"]
    assert not PartnerApplication.objects.exists()
