"""The samples are taken in a minute no other timed entry uses (#804).

A task that beat sends in the same minute waits in its queue while the
sampler reads the queue lengths, so the chart would show a task waiting
at each such run, and the highest value of every hour would never be 0.
"""

from typing import Any

from django.conf import settings

ENTRY = "take-operations-samples"


def _minutes(name: str) -> set[int]:
    # celery's stubs leave out crontab.minute.
    schedule: Any = settings.CELERY_BEAT_SCHEDULE[name]["schedule"]
    return set(schedule.minute)


def test_no_other_entry_is_sent_in_a_sampling_minute() -> None:
    sampling = _minutes(ENTRY)
    assert len(sampling) == 12
    every_minute = set(range(60))

    sharing = {
        name
        for name in settings.CELERY_BEAT_SCHEDULE
        # An entry that runs each minute cannot be kept apart.
        if name != ENTRY
        and _minutes(name) != every_minute
        and _minutes(name) & sampling
    }

    assert sharing == set()
