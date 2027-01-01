"""Organizer and Club tasks (#229, #230, #371, #373, #394, #977), on the
default queue. ``open_unusual_reviews`` also opens app reviews (#560) and
emails moderators about every open review."""

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from apps.clubs.invites import sweep_expired
from apps.clubs.models import ClubInvite, OrganizerInvite
from apps.clubs.rereviews import open_flag_rereviews
from apps.clubs.review_emails import tell_moderators
from apps.clubs.trials import end_organizer_trials as end_trials
from apps.clubs.verification_checks import run_verification_checks as run_checks
from apps.clubs.verification_questions import close_stale_requests
from apps.partners.reviews import open_flag_reviews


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


@shared_task(
    name="apps.clubs.tasks.run_verification_checks",
    soft_time_limit=180,
    time_limit=240,
    max_retries=0,
)
def run_verification_checks(request_id: int) -> bool:
    """Run the automated evidence checks on one open Organizer
    Verification Request (#373, ADR 0064) and store what they found.

    Queued when a request is made and when an admin asks again. Takes the
    request's row id only and returns whether it stored a result. No
    retries: an admin asks again. Safe to run twice. Changes nothing
    about verification.
    """
    return run_checks(request_id)


@shared_task(
    name="apps.clubs.tasks.review_organizer_verifications",
    soft_time_limit=240,
    time_limit=300,
)
def review_organizer_verifications() -> int:
    """Close verification requests whose moderator question went
    unanswered (#394, ADR 0064 as amended).

    Beat runs it daily. Takes no arguments and returns only the count
    closed. Safe to run twice: each close is checked again under its lock.
    The notice code raises the soft time limit again at once.
    """
    return close_stale_requests()


@shared_task(
    name="apps.clubs.tasks.open_unusual_reviews",
    soft_time_limit=240,
    time_limit=300,
)
def open_unusual_reviews() -> int:
    """Open re-reviews of verified Organizers whose unusual submission flags
    passed the threshold (#394, ADR 0064 as amended), then app reviews of
    Partner Applications whose direct matches' flags passed theirs (#560,
    ADR 0128), then email the moderators of every open review they were not
    told of, whatever opened it (#977, ADR 0184).

    Beat runs it every 15 minutes. Takes no arguments and returns only the
    total count. One step's failure never skips another: it raises the
    first failure after all ran. The task and the email step raise the soft
    time limit again at once. The outbox's own broker step (``queue_email``
    after commit) logs and returns, as everywhere else, and the sweep sends
    that row later. Safe to run twice: each change is checked again under
    its lock.
    """
    total = 0
    failure: Exception | None = None
    for step in (open_flag_rereviews, open_flag_reviews, tell_moderators):
        try:
            total += step()
        except SoftTimeLimitExceeded:
            # Out of time: stop now, never start the next step.
            raise
        except Exception as exc:  # Raised again below, after every step.
            failure = failure or exc
    if failure is not None:
        raise failure
    return total
