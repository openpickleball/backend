"""The daily sweep of old signup holds (#476, ADR 0093). Made-up data only."""

from datetime import timedelta

import pytest
from celery.schedules import crontab
from django.conf import settings
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.players import tasks
from apps.players.models import SignupHold
from apps.players.signup import SignupDetails, store_signup_hold
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db

DETAILS = SignupDetails(
    birth_year=1993,
    birth_month=5,
    gender_division="womens",
    first_name="Made",
    last_name="Upwright",
    city="",
    region="",
)


def _hold(age: timedelta) -> SignupHold:
    hold = store_signup_hold(UserFactory.create(), DETAILS)
    SignupHold.objects.filter(pk=hold.pk).update(created_at=timezone.now() - age)
    return hold


def test_the_retention_is_thirty_days() -> None:
    assert settings.SIGNUP_HOLD_DAYS == 30


def test_the_sweep_deletes_rows_older_than_the_retention_only() -> None:
    _hold(timedelta(days=30, minutes=1))
    kept = _hold(timedelta(days=29, hours=23))

    assert tasks.sweep_signup_holds() == 1

    assert list(SignupHold.objects.values_list("pk", flat=True)) == [kept.pk]


def test_a_second_run_deletes_nothing() -> None:
    _hold(timedelta(days=31))

    assert tasks.sweep_signup_holds() == 1
    assert tasks.sweep_signup_holds() == 0


def test_the_sweep_task_and_its_beat_entry() -> None:
    task = tasks.sweep_signup_holds
    assert task.name == "apps.players.tasks.sweep_signup_holds"
    assert celery_app.amqp.router.route({}, task.name)["queue"].name == "default"
    entry = settings.CELERY_BEAT_SCHEDULE["sweep-signup-holds"]
    assert entry["task"] == task.name
    assert entry["options"] == {"expire_seconds": 3600}
    assert entry["schedule"] == crontab(hour=4, minute=35)
