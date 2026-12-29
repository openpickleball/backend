"""The players app's tasks, all on the default queue: the daily sweep of
old signup holds (issue #476, ADR 0094) and the deletion of removed
player and Club pictures (#169, ADR 0107, #885, ADR 0172)."""

from celery import shared_task

from apps.players import pictures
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


@shared_task(
    name="apps.players.tasks.delete_removed_pictures",
    autoretry_for=(pictures.PictureStorageError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
    soft_time_limit=240,
    time_limit=300,
)
def delete_removed_pictures() -> int:
    """Delete the stored objects of replaced and removed pictures.

    Queued after the commit that removed a picture. Takes no arguments,
    so no key is ever in a message, and returns only the count. Safe to
    run twice.
    """
    return pictures.delete_removed()


@shared_task(
    name="apps.players.tasks.sweep_profile_pictures",
    soft_time_limit=240,
    time_limit=300,
)
def sweep_profile_pictures() -> int:
    """Retry queued deletions, then delete objects that no Player
    and no Club names.

    Beat runs it daily. Takes no arguments and returns the count of
    queued deletions it finished plus unnamed pictures it deleted. A
    failed deletion still lets the sweep run, then fails the task, so a
    stranded face is reported. Safe to run twice.
    """
    failure: pictures.PictureStorageError | None = None
    try:
        drained = pictures.delete_removed()
    except pictures.PictureStorageError as error:
        drained, failure = 0, error
    swept = pictures.sweep_unnamed()
    if failure is not None:
        raise failure
    return drained + swept
