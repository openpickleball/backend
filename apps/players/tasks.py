"""The daily sweep of old signup holds (issue #476, ADR 0094), on the
default queue."""

from celery import shared_task

from apps.players.signup import sweep_signup_holds as sweep


@shared_task(
    name="apps.players.tasks.sweep_signup_holds",
    soft_time_limit=240,
    time_limit=300,
)
def sweep_signup_holds() -> int:
    """Delete signup holds older than ``SIGNUP_HOLD_DAYS``, verified or not.

    Beat runs it daily. Takes no arguments and returns only the count
    deleted. Safe to run twice.
    """
    return sweep()
