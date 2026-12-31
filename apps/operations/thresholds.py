"""The limits the Operations dashboard judges by (#806, ADR 0165).

Every limit of a tile, a status line, or a chart line is here, or comes
from a function that already holds it: emails, webhook events, and ratings
are judged by ``email_status()``, ``webhook_status()``, and
``rating_freshness()``, so the dashboard and the public status page agree.
Scheduled tasks are judged by ``config.scheduled_jobs``, so the dashboard and
the alert agree. The email budget is judged by ``apps.emails.budget``, so the
dashboard and the log line agree.

The first panel for hosting (#810) puts its 80% limits here. Keep them equal
to the alerts in ``.do/production.yaml``. Those of the data stores (#809)
equal the alerts that ``docs/runbook.md`` lists.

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

# Failed calls to an outside service since its last success (#820). One can
# be chance, and the next call may work.
SERVICE_WARNING: Final = 1
SERVICE_PROBLEM: Final = 3
# Without a call for this long, a service is not known to work or to fail.
SERVICE_QUIET_AFTER: Final = timedelta(days=1)
# "No calls in the past 7 days". Only the day of the last call is known, so
# this counts from the start of that day.
PASSWORDS_QUIET_AFTER: Final = timedelta(days=8)

# The requests of about the past 15 minutes (#808). A share of server errors, in
# percent, counts only from this many errors on, because one error in a quiet
# hour is a large share. The sign-in area has limits for the number alone: all
# staff see its errors but not its requests (OD32), so its share would tell.
# First choices: no alert sets a limit for any of them.
ERRORS_WARNING: Final = (1, 3)
ERRORS_PROBLEM: Final = (5, 5)
SIGN_IN_ERRORS_WARNING: Final = 3
SIGN_IN_ERRORS_PROBLEM: Final = 10

# How full the disk, the memory, or the connections of a data store may be, in
# percent. The DigitalOcean alerts of both clusters are at the first one.
# The web processes are judged by the same shares (#808).
FULL_WARNING: Final = 80
FULL_PROBLEM: Final = 90
# A transaction open for longer keeps Postgres from cleaning up. The longest
# task may run for 30 minutes.
TRANSACTION_WARNING: Final = timedelta(hours=1)

# A count of refusals in one hour that is worth a look (#816): at least this
# many, and more than this many times the most that is usual at that hour.
# First choices. Few refusals are noise, however unusual they are.
SECURITY_SPIKE_LEAST: Final = 30
SECURITY_SPIKE_FACTOR: Final = 3
# How long a spike stays a warning.
SECURITY_SPIKE_HOURS: Final = 3

# How old the stored numbers of a review queue may be (#814). An older hourly
# sample is not the queue as it is now. The closed items are counted once a day,
# so yesterday's row still tells, until today's is stored.
QUEUE_WAITING_KNOWN_FOR: Final = timedelta(hours=2)
QUEUE_CLOSED_KNOWN_FOR: Final = timedelta(days=1)

# The fewest closed items of a review queue that get a median time to close
# (#814). A median of one or two describes one item, or the work of one
# moderator.
LEAST_CLOSED: Final = 5

# How old the stored totals of records may be (#815). A weekly one is replaced
# after 7 days and a daily one after a day, and each gets one day more. The data
# exports are counted each hour.
WEEKLY_TOTAL_KNOWN_FOR: Final = timedelta(days=8)
DAILY_TOTAL_KNOWN_FOR: Final = timedelta(days=1)
EXPORTS_WAITING_KNOWN_FOR: Final = timedelta(hours=2)
# The fewest matches confirmed by their players that get p50 and p95 (#813). With
# fewer, they describe one match and how fast its players answered.
LEAST_CONFIRMED: Final = 5
# A bulk void of 1,000 matches takes minutes. One that is unfinished after this
# long may keep failing. It can also be very large, or wait for another run of the
# same scope or for long replays.
BULK_VOID_LATE_AFTER: Final = timedelta(hours=1)

# Where the work on lighter rating updates starts (#703): about this many
# players or counted matches, or live updates that often take this long.
REDESIGN_PLAYERS: Final = 5000
REDESIGN_COUNTED_MATCHES: Final = 25_000
REDESIGN_UPDATE_TIME: Final = timedelta(seconds=1)


def rating_delay() -> timedelta:
    """How long a change may wait before the public status says delayed."""
    return timedelta(seconds=settings.OPEN_RATING_DELAY_THRESHOLD_SECONDS)


def email_delay() -> timedelta:
    """How long an email may wait before the public status says delayed."""
    return timedelta(seconds=settings.OPEN_EMAIL_DELAY_THRESHOLD_SECONDS)


def webhook_delay() -> timedelta:
    """How long an event may wait on OPEN before the public status says delayed."""
    return timedelta(seconds=settings.OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS)


def postgres_disk_bytes() -> int | None:
    """The size of the Postgres disk, or None when it is not set."""
    size: int | None = settings.OPERATIONS_POSTGRES_DISK_GIB
    return None if size is None else size * 2**30


def valkey_memory_bytes() -> int | None:
    """The memory of the Valkey cluster, or None when it is not set."""
    size: int | None = settings.OPERATIONS_VALKEY_MEMORY_GIB
    return None if size is None else size * 2**30


def valkey_limit(own: int | None) -> int | None:
    """Valkey's own limit, which is 0 for none, or else the one that is set."""
    return own or valkey_memory_bytes()


def status_check_delay() -> timedelta:
    """How old the last known status page check may be on the page.

    The alert's own limit (#544), and two runs of its task: the task renews
    the time it keeps only every 15 minutes, and one run may be missed. The
    alert stays the first alarm, because it reads GitHub when it judges.
    """
    # Not at the top: it loads the outbound client and the cache.
    from config.status_page_alert import LATE_AFTER

    return LATE_AFTER + timedelta(minutes=30)
