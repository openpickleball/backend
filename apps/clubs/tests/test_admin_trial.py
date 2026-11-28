"""The Organizer admin shows the trial and takes a longer one (#371).

Moderators see whether each Organizer is in its trial on the list and
the trial fields on its page. The verify action takes an optional
"trial days" input for a longer trial (ADR 0064). Made-up data only.
"""

from typing import TYPE_CHECKING

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.storage.base import Message
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.admin import TRIAL_DAYS_PROBLEM
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    qualify_for_verify,
    verified_organizer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:clubs_organizer_changelist"
REASON = "Made-up verification reason."


@pytest.fixture
def superuser_client(client: Client) -> Client:
    account: _User = UserFactory.create(is_staff=True, is_superuser=True)
    client.force_login(account)
    return client


def _verify(
    client: Client, organizer: Organizer, trial_days: str | None
) -> list[Message]:
    """Verify on strong evidence, whose shortest trial is the setting."""
    qualify_for_verify(organizer, evidence_level="strong")
    data = {
        "action": "verify_selected",
        "_selected_action": [str(organizer.pk)],
        "reason": REASON,
        "evidence_level": "strong",
    }
    if trial_days is not None:
        data["trial_days"] = trial_days
    response = client.post(reverse(CHANGELIST), data, follow=True)
    assert response.status_code == 200
    return list(get_messages(response.wsgi_request))


def test_the_changelist_has_a_trial_days_box(superuser_client: Client) -> None:
    OrganizerFactory.create()
    page = superuser_client.get(reverse(CHANGELIST)).content.decode()
    assert 'name="trial_days"' in page


@pytest.mark.parametrize("trial_days", [None, "", "  "])
def test_verify_without_trial_days_uses_the_setting(
    superuser_client: Client, trial_days: str | None
) -> None:
    organizer = OrganizerFactory.create()
    _verify(superuser_client, organizer, trial_days)
    organizer.refresh_from_db()
    assert organizer.is_verified
    assert organizer.in_trial
    assert organizer.trial_days is None


@override_settings(ORGANIZER_TRIAL_DAYS=30)
def test_verify_with_trial_days_gives_a_longer_trial(superuser_client: Client) -> None:
    organizer = OrganizerFactory.create()
    _verify(superuser_client, organizer, "60")
    organizer.refresh_from_db()
    assert organizer.trial_days == 60


@override_settings(ORGANIZER_TRIAL_DAYS=30)
@pytest.mark.parametrize("trial_days", ["10", "abc", "0", "-3", "1.5", "99999999"])
def test_bad_trial_days_change_nothing(
    superuser_client: Client, trial_days: str
) -> None:
    organizer = OrganizerFactory.create()
    messages = _verify(superuser_client, organizer, trial_days)
    organizer.refresh_from_db()
    assert not organizer.is_verified
    assert not AuditEvent.objects.filter(action=AuditAction.ORGANIZER_VERIFY).exists()
    assert [str(m) for m in messages] == [TRIAL_DAYS_PROBLEM]
    assert trial_days not in TRIAL_DAYS_PROBLEM


def test_the_list_and_page_show_the_trial(superuser_client: Client) -> None:
    organizer = verified_organizer(trial=True)
    page = superuser_client.get(reverse(CHANGELIST)).content.decode()
    assert "In trial" in page
    change = superuser_client.get(
        reverse("admin:clubs_organizer_change", args=[organizer.pk])
    ).content.decode()
    assert "Trial ended at" in change
    assert "Trial days" in change
    assert "Trial progress" in change
