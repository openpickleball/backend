"""What an Account deletion shows in the samples of the Totals tab (#815, ADR
0165, OD8). Made-up data only."""

from datetime import datetime

import pytest
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import ClubRoleFactory, OrganizerMemberFactory
from apps.exports.models import DataExport
from apps.operations import registry
from apps.operations.collectors import TOTALS
from apps.operations.registry import Cadence
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approve,
    open_request,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.webhooks.tests.factories import WebhookEndpointFactory

pytestmark = pytest.mark.django_db

# Hourly, though a deletion moves them while a data export waits to be built.
# ADR 0165 (OD8) has the reason. Nothing else may join them.
EXCEPTIONS = {"data_exports_waiting", "oldest_data_export_age"}


def _finer_than_a_week(now: datetime) -> dict[str, dict[str, float]]:
    """Each number of the tab that is counted more often than weekly, by label."""
    names = {one.name for one in TOTALS if one.cadence.value < Cadence.WEEK.value}
    found: dict[str, dict[str, float]] = {name: {} for name in names}
    for one in registry.collectors():
        if names & {metric.name for metric in one.metrics}:
            for reading in one.read(now):
                found[reading.metric][reading.label] = reading.value
    return found


def test_od8_an_account_deletion_moves_no_number_finer_than_a_week() -> None:
    """Up or down, in any label: a daily number would show the day of it."""
    now = timezone.now()
    account = UserFactory.create()
    # The only member of both, so the deletion also takes the Organizer's name.
    OrganizerMemberFactory.create(account=account)
    ClubRoleFactory.create(account=account)
    player = PlayerFactory.create(account=account)
    Player.objects.filter(pk=player.pk).update(picture_key="0" * 32)
    PartnerApplicationFactory.create(user=account)
    open_request(PartnerApplicationFactory.create(user=account))
    revoked = PartnerApplicationFactory.create(user=account)
    PartnerApplication.objects.filter(pk=revoked.pk).update(revoked_at=now)
    approved = approve(PartnerApplicationFactory.create(user=account))
    WebhookEndpointFactory.create(application=approved)
    LinkConsent.objects.create(
        account=account,
        application=approved,
        scope="ratings:read",
        first_granted_at=now,
        granted_at=now,
    )
    DataExport.objects.create(account=account, requested_at=now)
    later = now + (Cadence.HOUR.value / 2)
    before = _finer_than_a_week(later)

    delete_account(account, actor=account)

    after = _finer_than_a_week(later)
    assert {name for name in after if after[name] != before[name]} == EXCEPTIONS
