"""Organizer and Club tasks (#229, #230, #371), on the default queue."""

from celery import shared_task

from apps.clubs.invites import sweep_expired
from apps.clubs.models import ClubInvite, OrganizerInvite
from apps.clubs.trials import end_organizer_trials as end_trials


@shared_task(
    name="apps.clubs.tasks.sweep_organizer_invites",
    soft_time_limit=240,
    time_limit=300,
)
def sweep_organizer_invites() -> int:
    """Delete expired Organizer invites, which hold an address.

    Beat runs it daily. Takes no arguments and returns only the count
    deleted. Safe to run twice.
    """
    return sweep_expired(OrganizerInvite)


@shared_task(
    name="apps.clubs.tasks.sweep_club_invites",
    soft_time_limit=240,
    time_limit=300,
)
def sweep_club_invites() -> int:
    """Delete expired Club invites, which hold an address.

    Beat runs it daily. Takes no arguments and returns only the count
    deleted. Safe to run twice.
    """
    return sweep_expired(ClubInvite)


@shared_task(
    name="apps.clubs.tasks.end_organizer_trials",
    soft_time_limit=240,
    time_limit=300,
)
def end_organizer_trials() -> int:
    """End the trial of each verified Organizer that meets every condition
    (#371, ADR 0064).

    Beat runs it daily. Takes no arguments and returns only the count
    ended. Safe to run twice: each end is checked again under the
    Organizer lock.
    """
    return end_trials()
