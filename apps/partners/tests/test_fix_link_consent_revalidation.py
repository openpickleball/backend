"""A remembered Link Consent never outlives a review of its application,
and is never read from a stale copy of it (issue #76, review round 1).

Suspension, revocation, and withdrawal of the linking approval delete the
application's consents, so unsuspending or approving again asks every
player again. A consent page opened before the current linking approval
records no consent. The approval reads the application's linking approval
again under a lock, so a re-approval that lands while it runs is seen.
Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_grant_model

from apps.audit.models import AuditAction, AuditEvent
from apps.partners import linking
from apps.partners.approval import (
    revoke_application,
    suspend_application,
    unsuspend_application,
    withdraw_linking,
)
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import linking_application, reviewer
from apps.partners.tests.linking_flow import (
    approve,
    authorize_url,
    base,
    consent_handle,
    query,
    signed_in,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

Grant = get_grant_model()

PROFILE = "profile:read"
BOTH = "profile:read ratings:read"
REASON = "Made-up review reason."


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.fixture
def application() -> PartnerApplication:
    # Meets the approval rules, so a moderator may unsuspend it.
    return linking_application(
        requested_scope_set=ScopeSet.SUBMITTER,
        security_contact_email="security@partner.example.com",
        sharing_rules_accepted_at=timezone.now(),
    )


@pytest.fixture
def account() -> "_User":
    player: Player = PlayerFactory.create()
    return player.account


@pytest.fixture
def client(account: "_User") -> Client:
    return signed_in(account)


def _consent(
    client: Client, application: PartnerApplication, scope: str = BOTH
) -> None:
    handle = consent_handle(client.get(authorize_url(application, scope=scope)))
    response = approve(client, handle)
    assert response.status_code == 200, response.content
    assert "code" in query(response.json()["redirect_to"])


def _goes_to_consent(response: Any) -> None:
    assert response.status_code == 302, response.content
    assert base(response["Location"]) == settings.OAUTH_CONSENT_URL


def _authorize_count() -> int:
    return AuditEvent.objects.filter(action=AuditAction.OAUTH_LINK_AUTHORIZE).count()


def _reapprove_linking_in_database(application: PartnerApplication) -> None:
    """A new linking approval, committed by someone else: only the
    database row changes, never ``application``."""
    PartnerApplication.objects.filter(pk=application.pk).update(
        linking_approved_at=timezone.now()
    )


# Defect 1: suspension, revocation, and withdrawal end the consents


def test_unsuspending_asks_the_player_again(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)
    moderator = reviewer()

    suspend_application(application, actor=moderator, reason=REASON)
    unsuspend_application(application, actor=moderator, reason=REASON)

    assert not LinkConsent.objects.exists()
    _goes_to_consent(client.get(authorize_url(application)))
    assert not Grant.objects.exists()
    assert _authorize_count() == 1


def test_suspension_deletes_only_the_applications_consents(
    application: PartnerApplication, client: Client, account: "_User"
) -> None:
    other = linking_application()
    _consent(client, application)
    _consent(client, other)

    suspend_application(application, actor=reviewer(), reason=REASON)

    assert list(LinkConsent.objects.values_list("application_id", flat=True)) == [
        other.pk
    ]


def test_revocation_deletes_the_applications_consents(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)

    revoke_application(application, actor=reviewer(), reason=REASON)

    assert not LinkConsent.objects.exists()


def test_withdrawing_linking_deletes_the_applications_consents(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)

    withdraw_linking(application, actor=reviewer(), reason=REASON)

    assert not LinkConsent.objects.exists()


# Defect 2: a consent page opened before the current linking approval


def test_a_request_from_before_the_linking_approval_records_no_consent(
    application: PartnerApplication, client: Client
) -> None:
    handle = consent_handle(client.get(authorize_url(application)))
    application.linking_approved_at = None
    application.linking_approved_by = None
    application.save(update_fields=["linking_approved_at", "linking_approved_by"])
    application.linking_approved_at = timezone.now()
    application.linking_approved_by = application.user
    application.save(update_fields=["linking_approved_at", "linking_approved_by"])

    response = approve(client, handle)

    assert response.status_code == 200, response.content
    assert "code" in query(response.json()["redirect_to"])
    assert not LinkConsent.objects.exists()
    _goes_to_consent(client.get(authorize_url(application)))


# Defect 3: the approval reads the linking approval again under a lock


def _reapprove_after_the_request_lock(
    monkeypatch: pytest.MonkeyPatch, application: PartnerApplication
) -> None:
    """Re-approve linking in the database right after the approval locked
    the request row (and loaded the application with it)."""
    original = linking.live_link_request

    def live_link_request(account: Any, handle: str, *, lock: bool = False) -> Any:
        link = original(account, handle, lock=lock)
        if lock and link is not None:
            _reapprove_linking_in_database(application)
        return link

    monkeypatch.setattr(linking, "live_link_request", live_link_request)


def test_a_re_approval_during_a_remembered_approval_asks_again(
    application: PartnerApplication,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _consent(client, application)
    Grant.objects.all().delete()
    _reapprove_after_the_request_lock(monkeypatch, application)

    _goes_to_consent(client.get(authorize_url(application)))

    assert not Grant.objects.exists()
    assert _authorize_count() == 1


def test_a_re_approval_during_a_consent_page_approval_records_nothing(
    application: PartnerApplication,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _consent(client, application, PROFILE)
    stored = LinkConsent.objects.get()
    handle = consent_handle(client.get(authorize_url(application, scope=BOTH)))
    _reapprove_after_the_request_lock(monkeypatch, application)

    approve(client, handle)

    consent = LinkConsent.objects.get()
    assert consent.scope == PROFILE
    assert consent.granted_at == stored.granted_at
