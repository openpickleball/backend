---
paths:
  - "apps/operations/**"
  - "config/operations.py"
  - "apps/devdata/operations.py"
---

## Operations samples

ADR 0165 holds the rules, each with a number (OD1 to OD32). Read it before adding a metric, and name tests after the rule (`test_od13_...`).

- `apps/operations` (#804) stores numbers about OPEN's services over time. A metric is one named measurement, and a series is a metric with one of its labels. `Sample` holds one number for each series and time, for 30 days. `DailySample` holds one row for each series and UTC day, for 397 days.
- **To add a metric:** define a `Metric` in `apps/operations/collectors.py` and register it with `@collector(...)` on the function that reads it. The tables, the tasks, `read_series`, and the development seed need no change. One collector's metrics share one cadence.
- **Give a metric a new name when its cadence or `combine` changes.** Two changes break its history: from daily or weekly to a faster cadence, its old daily rows count as rolled-up days, so real days could be skipped, and to `Combine.TOTAL`, its old daily rows have no total and read as gaps. Any other change only mixes two meanings in one chart.
- An hourly, daily, or weekly collector that fails is tried again every 5 minutes. One that loads something heavy, such as the engine snapshot (OD19, at most once an hour), must limit that itself.
- `seen_by` has no default: `ALL_STAFF`, `SUPERUSERS`, or the one admin permission that guards the records a metric counts (OD26). A test checks that the permission exists. `typical` is read only by the seed.
- **Privacy:** a sample is a number, never text. Names and labels come from code, never from a request, a row, or another service's answer (OD2). Never a name, an email address, an OPEN Code, a row id, an IP address, a path, a host, or a partner application (OD3). Nothing that follows or counts different people (OD4). Counts of records are hourly, daily, or weekly at the finest, as OD8 says. When in doubt, leave it out (OD10).
- A collector returns its readings or raises. When it raises, or returns a series that is not its own, a repeated one, or a number that is not finite, nothing of it is stored, and the log gets its metric names and the exception's class only. Return 0 for a real zero, and leave a reading out when it is not known: a missing row is a gap (OD21). A `ranking` stores no zeros, and a ranking whose values are all zero is read again on each run.
- `database=True` (the default) reads in a transaction under the 2 second statement timeout of `config.operations.db_check`. Use `database=False` for a collector that waits on Valkey or another service, so no transaction stays open meanwhile.
- `registry.py` and `collectors.py` load in every process: import models and `config.operations` inside a function.
- Write the tables only through `apps/operations/services.py` (and the seed). `save()` and `bulk_create()` refuse a series outside the registry, and check constraints refuse text that is not shaped like a name. `QuerySet.update` and raw SQL skip the first check.
- `take_samples` lets `SoftTimeLimitExceeded` through: it is an `Exception`, and catching it would run into the hard limit, which kills the worker process. Keep that `except` first.
- `roll_up` rolls days up oldest first and deletes only after every day succeeded. Never delete samples anywhere else, except in the development seed, which replaces the history.
- `read_series` is the only read for charts. It combines in the database, runs one query for each step length (and one more for a year, to ask which day was rolled up last), and returns None for a gap. A year works out a finished day that has no daily row yet from its samples, with the same SQL as the roll-up (`_DAYS_FROM_SAMPLES`), so a late or missed roll-up leaves no false gap. Keep that read in one statement: a roll-up may commit at any moment.
- The series limits (200 every 5 minutes, 1,000 every hour, 1,400 in the daily rows, OD14) are tested. Raising one needs a new size estimate in the pull request.
- Beat: `take-operations-samples` runs at minute 3 of every 5 with `expire_seconds` 120, and `roll-up-operations-samples` runs daily at 00:27 UTC. Neither has a Sentry cron monitor (OD20, `OPERATIONS_BEAT_ENTRIES` in `config/sentry.py`). Keep other entries off the sampling minutes; a test checks it.
- `queue_length` for `webhooks` often reads 1 with nothing stuck: `send-due-webhook-events` runs each minute, so its message can still wait while the sampler reads. Never set a threshold there at 1.
- `config/operations.py` holds the checks behind today's Operations page (ADR 0066). Collectors reuse its public functions.
