"""Small trial fixes (#371). Made-up data only.

- A raised ``ORGANIZER_TRIAL_DAYS`` is never shortened by a smaller
  stored ``trial_days``.
- ``verify_organizer`` refuses a refused actor before it judges
  ``trial_days``.
- ``end_organizer_trials`` keeps going after one Organizer's database
  error, the condition check included.
"""

from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from django.contrib.auth.models import Permission
from django.db import DatabaseError
from django.test import override_settings
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs import trials
from apps.clubs.models import Organizer
from apps.clubs.services import NotAllowedToVerify, verify_organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    qualify_for_verify,
    verified_organizer,
)
from apps.clubs.trials import TrialEndFailed, trial_length_days

pytestmark = pytest.mark.django_db


def _verifier() -> Any:
    account = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return account


def test_a_raised_setting_wins_over_a_smaller_stored_trial() -> None:
    organizer = OrganizerFactory.create()
    with override_settings(ORGANIZER_TRIAL_DAYS=30):
        qualify_for_verify(organizer, evidence_level="strong")
        verify_organizer(
            organizer, actor=_verifier(), trial_days=40, evidence_level="strong"
        )
    organizer.refresh_from_db()
    with override_settings(ORGANIZER_TRIAL_DAYS=60):
        assert trial_length_days(organizer) == 60
    with override_settings(ORGANIZER_TRIAL_DAYS=30):
        assert trial_length_days(organizer) == 40


def test_a_refused_actor_is_refused_before_the_trial_days() -> None:
    organizer = OrganizerFactory.create()
    qualify_for_verify(organizer, evidence_level="strong")
    with pytest.raises(NotAllowedToVerify):
        verify_organizer(
            organizer, actor=UserFactory.create(), trial_days=1, evidence_level="strong"
        )


@override_settings(ORGANIZER_TRIAL_MATCHES=1)
def test_one_failing_check_does_not_stop_the_run() -> None:
    broken = verified_organizer(trial=True, evidence_level="strong")
    fine = verified_organizer(trial=True, evidence_level="strong")
    real = trials.trial_complete

    def complete(organizer: Organizer, **kwargs: Any) -> bool:
        if organizer.pk == broken.pk:
            raise DatabaseError("made-up")
        return True if organizer.pk == fine.pk else real(organizer, **kwargs)

    later = timezone.now() + timedelta(days=400)
    with (
        mock.patch.object(trials, "trial_complete", complete),
        pytest.raises(TrialEndFailed),
    ):
        trials.end_organizer_trials(now=later)
    fine.refresh_from_db()
    assert fine.trial_ended_at is not None
