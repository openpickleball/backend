"""The limits the Operations dashboard judges by (#806, ADR 0165).

Every limit of a tile, a status line, or a chart line is here, or comes
from a function that already holds it: emails, webhook events, and ratings
are judged by ``email_status()``, ``webhook_status()``, and
``rating_freshness()``, so the dashboard and the public status page agree.
Scheduled tasks are judged by ``config.scheduled_jobs``, so the dashboard and
the alert agree.

The first panel for hosting (#810) or the data stores (#809) puts its 80%
limits here. Keep them equal to the alerts in ``.do/production.yaml``.

This module imports no model, so any process loads it cheaply.
"""

from datetime import timedelta
from typing import Final

from django.conf import settings

# A worker heartbeat older than this is late: three missed 5-minute runs.
HEARTBEAT_LATE_AFTER: Final = timedelta(minutes=15)
# The newest sample older than this gets a warning on every tab (OD25).
SAMPLES_LATE_AFTER: Final = HEARTBEAT_LATE_AFTER

# Tasks waiting in one queue. One long task may hold the one worker for 30
# minutes. ``send-due-webhook-events`` alone then leaves about 30 expired
# messages, and the other timed tasks more, with nothing wrong. No alert
# sets a limit for a queue, so both numbers are first choices.
QUEUE_WARNING: Final = 100
QUEUE_PROBLEM: Final = 1000


def email_delay() -> timedelta:
    """How long an email may wait before the public status says delayed."""
    return timedelta(seconds=settings.OPEN_EMAIL_DELAY_THRESHOLD_SECONDS)


def status_check_delay() -> timedelta:
    """How old the last known status page check may be on the page.

    The alert's own limit (#544), and two runs of its task: the task renews
    the time it keeps only every 15 minutes, and one run may be missed. The
    alert stays the first alarm, because it reads GitHub when it judges.
    """
    # Not at the top: it loads the outbound client and the cache.
    from config.status_page_alert import LATE_AFTER

    return LATE_AFTER + timedelta(minutes=30)
