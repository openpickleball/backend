"""The Celery app for OPEN background work.

`celery -A config worker` and `celery -A config beat` load this module
through config/__init__.py. Settings come from Django settings, under the
CELERY_ prefix (see the Celery section of config/settings.py). Nothing
here reads settings at import time.

Logging (#66, ADR 0076): the ``setup_logging`` receiver applies
``settings.LOGGING``, so worker and beat write the same JSON lines on
stdout as the web process. With a receiver connected, Celery sets up no
logging of its own and does not send stdout to a logger. The
``task_prerun`` and ``task_postrun`` receivers put the running task's
name, id, and queue on every record logged inside it.

Worker liveness (#66): beat sends ``config.heartbeat`` every 5 minutes,
and the task stores the time in the cache, where the staff Operations
page (#141) reads it.

Status page checks (#544): beat sends ``config.check_status_page_runs``
every 15 minutes, and config/status_page_alert.py does the work.

Late or failing scheduled jobs (#142, ADR 0169): the ``task_success`` and
``task_failure`` receivers record the runs beat sent, and beat sends
``config.check_scheduled_jobs`` every 15 minutes. config/scheduled_jobs.py
does the work of both.

Counting tasks (#807, ADR 0165): a group of receivers tells
config/task_counters.py what the worker runs, for the Tasks tab of the
staff Operations pages. Each does nothing outside a worker, but one: the
``before_task_publish`` receiver runs where a live rating update is queued,
and puts the time in its message, so the worker can count the wait (#812).

Counting refusals (#816, ADR 0165): the last two receivers let
config/security_counts.py write what a task refused after the task ended.
"""

import os
from datetime import UTC, datetime
from typing import Any

from celery import Celery
from celery.signals import (
    before_task_publish,
    heartbeat_sent,
    setup_logging,
    task_failure,
    task_postrun,
    task_prerun,
    task_retry,
    task_success,
    worker_init,
    worker_process_init,
    worker_ready,
    worker_shutdown,
)
from django.core.cache import cache

from config.logging import TaskContext, task_context

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("config")
app.config_from_object("django.conf:settings", namespace="CELERY")
# Finds a tasks module in each installed app.
app.autodiscover_tasks()

# The cache key of the latest worker heartbeat, and how long it is kept.
HEARTBEAT_CACHE_KEY = "operations:worker-heartbeat"
HEARTBEAT_CACHE_SECONDS = 7 * 24 * 60 * 60

# The context tokens of the tasks running in this process, by task id, so
# a nested eager task restores the outer task's context.
_task_tokens: dict[str, Any] = {}


@setup_logging.connect
def configure_logging(**kwargs: Any) -> None:
    """Apply Django's logging setup (``settings.LOGGING``), not Celery's."""
    from django.conf import settings
    from django.utils.log import configure_logging as django_configure_logging

    django_configure_logging(settings.LOGGING_CONFIG, settings.LOGGING)


@task_prerun.connect
def set_task_context(
    task_id: str | None = None, task: Any = None, **kwargs: Any
) -> None:
    if task_id is None or task is None:
        return
    delivery_info = getattr(task.request, "delivery_info", None) or {}
    queue = delivery_info.get("routing_key")
    context = TaskContext(
        task_name=str(task.name),
        task_id=str(task_id),
        queue=queue if isinstance(queue, str) and queue else None,
    )
    _task_tokens[task_id] = task_context.set(context)


@task_postrun.connect
def reset_task_context(task_id: str | None = None, **kwargs: Any) -> None:
    token = _task_tokens.pop(task_id, None) if task_id is not None else None
    if token is not None:
        task_context.reset(token)


# Imported inside the receivers: the module reads settings, and this one
# must not at import.
@task_success.connect
def record_scheduled_success(sender: Any = None, **kwargs: Any) -> None:
    """Store the time of a run that beat sent and that succeeded."""
    from config import scheduled_jobs

    name = scheduled_jobs.beat_entry_name(sender.request)
    if name is not None:
        scheduled_jobs.record_success(name, datetime.now(UTC))


@task_failure.connect
def record_scheduled_failure(sender: Any = None, **kwargs: Any) -> None:
    """Count a run that beat sent and that failed.

    For a run stopped at its hard time limit, Celery sends this signal
    twice. Only one of the two has the run's request, so the run counts
    once. Do not find the name in another way for the other one.
    """
    from config import scheduled_jobs

    name = scheduled_jobs.beat_entry_name(sender.request)
    if name is not None:
        scheduled_jobs.record_failure(name)


# What the worker counts (config/task_counters.py). A child process runs the
# tasks, and the main process sends the heartbeats.
@worker_init.connect
def count_from_the_main_process(**kwargs: Any) -> None:
    from config import task_counters

    task_counters.main_started()


@worker_ready.connect
def count_with_this_many_children(sender: Any = None, **kwargs: Any) -> None:
    from config import task_counters

    task_counters.main_ready(sender.controller.concurrency)


@heartbeat_sent.connect
def count_busy_children(**kwargs: Any) -> None:
    from config import task_counters

    task_counters.main_tick()


@worker_shutdown.connect
def stop_counting(**kwargs: Any) -> None:
    from config import task_counters

    task_counters.main_stopped()


@worker_process_init.connect
def count_from_a_child(**kwargs: Any) -> None:
    from config import task_counters

    task_counters.child_started()


@task_prerun.connect
def count_start(task: Any = None, **kwargs: Any) -> None:
    from config import task_counters

    task_counters.run_started(task)


@before_task_publish.connect(sender="apps.ratings.tasks.update_ratings_for_match")
def mark_queued_live_update(headers: Any = None, **kwargs: Any) -> None:
    from config import task_counters

    task_counters.mark_queued(headers)


@task_success.connect
def count_success(sender: Any = None, result: Any = None, **kwargs: Any) -> None:
    from config import task_counters

    task_counters.run_outcome(sender.request, "succeeded")
    task_counters.rating_updated(sender, result)


@task_failure.connect
def count_failure(
    sender: Any = None,
    task_id: str | None = None,
    exception: BaseException | None = None,
    **kwargs: Any,
) -> None:
    """In a child, a run that failed. In the main process, one that was lost."""
    from config import task_counters

    task_counters.run_outcome(sender.request, "failed")
    task_counters.run_lost(sender, task_id, exception)


@task_retry.connect
def count_retry(sender: Any = None, **kwargs: Any) -> None:
    from config import task_counters

    task_counters.run_outcome(sender.request, "retried")


@task_postrun.connect
def count_end(task: Any = None, state: str | None = None, **kwargs: Any) -> None:
    from config import task_counters

    task_counters.run_ended(task, state)


# What a task refuses, such as an outbound request, is written after its end
# (#816). An eager run belongs to the request or the task around it.
@task_prerun.connect
def begin_security_counts(task: Any = None, **kwargs: Any) -> None:
    from config import security_counts

    if not task.request.is_eager:
        security_counts.begin()


@task_postrun.connect
def finish_security_counts(task: Any = None, **kwargs: Any) -> None:
    from config import security_counts

    if not task.request.is_eager:
        security_counts.finish()


# Named explicitly: queued messages carry the name, so a rename or move
# must not strand them.
@app.task(name="config.ping")
def ping() -> str:
    """Return "pong". Proves a worker picks up and runs tasks."""
    return "pong"


@app.task(name="config.heartbeat")
def heartbeat() -> None:
    """Store the current UTC time as the latest worker heartbeat.

    It takes no arguments and only overwrites one key, so a second run
    (a redelivery) is harmless.
    """
    cache.set(HEARTBEAT_CACHE_KEY, datetime.now(UTC), HEARTBEAT_CACHE_SECONDS)


@app.task(
    name="config.check_status_page_runs",
    # The request itself ends within 15 seconds, apart from its name lookup.
    soft_time_limit=45,
    time_limit=60,
)
def check_status_page_runs() -> None:
    """Log an error when the public status page's checks have stopped.

    Off unless ``STATUS_CHECKS_ALERT_ENABLED`` is on (#544, ADR 0112). It
    reads one public URL, writes one of two cache keys, and may delete the
    other, so a second run (a redelivery) is harmless.
    """
    from django.conf import settings

    if not settings.STATUS_CHECKS_ALERT_ENABLED:
        return
    from config.status_page_alert import check_runs

    check_runs(datetime.now(UTC))


@app.task(
    name="config.check_scheduled_jobs",
    # It only reads and writes a few cache keys for each beat entry.
    soft_time_limit=45,
    time_limit=60,
)
def check_scheduled_jobs() -> None:
    """Log an error for each scheduled job that is late or keeps failing.

    Always on (#142, ADR 0169): it asks nothing outside OPEN. It takes no
    arguments, and a stoppage it has just reported is not reported again,
    so a second run (a redelivery) is harmless.
    """
    from config.scheduled_jobs import check_jobs

    check_jobs(datetime.now(UTC))
