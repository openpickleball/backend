"""The admin shows an application's trial (#557, ADR 0128): its state and
progress on the change page, read-only. Made-up data only."""

from datetime import UTC
from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import MatchStatus
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.partners.models import PartnerApplication
from apps.partners.trials import trial_progress

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGE = "admin:partners_partnerapplication_change"


@pytest.fixture
def superuser_client(client: Client) -> Client:
    account: _User = UserFactory.create(is_staff=True, is_superuser=True)
    client.force_login(account)
    return client


def _page(client: Client, application: PartnerApplication) -> str:
    return client.get(reverse(CHANGE, args=[application.pk])).content.decode()


def test_the_page_shows_the_trials_progress(
    superuser_client: Client, settings: Any
) -> None:
    settings.PARTNER_TRIAL_MATCHES = 7
    application = direct_application()
    for status in (MatchStatus.CONFIRMED, MatchStatus.PENDING):
        MatchFactory.create(
            direct=True,
            submitted_by_application=application,
            application_trial=True,
            status=status,
        )
    end = trial_progress(application).earliest_end
    assert end is not None

    page = _page(superuser_client, application)

    assert "Direct submission trial" in page
    assert (
        "In trial: 1 of 7 trial matches confirmed; earliest end "
        f"{end.astimezone(UTC).date().isoformat()} (UTC)" in page
    )


def test_the_page_shows_an_ended_trial(superuser_client: Client) -> None:
    application = direct_application(trial=False)
    assert application.direct_trial_ended_at is not None
    ended = application.direct_trial_ended_at.astimezone(UTC).date().isoformat()

    page = _page(superuser_client, application)

    assert f"Ended {ended} (UTC)" in page
    assert "In trial:" not in page
    assert 'name="direct_trial_ended_at' not in page


def test_an_application_without_the_approval_has_no_trial(
    superuser_client: Client,
) -> None:
    application = direct_application()
    PartnerApplication.objects.filter(pk=application.pk).update(
        direct_approved_at=None, direct_approved_by=None
    )

    page = _page(superuser_client, application)

    assert "In trial:" not in page
    assert "Ended 2" not in page
