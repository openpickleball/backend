# 0169. OPEN reports its own late or failing scheduled jobs

- Status: Accepted
- Date: 2026-12-27
- Amends: [ADR 0076](0076-structured-logs-and-worker-heartbeat.md), [ADR 0089](0089-off-platform-backups-pull-model.md), [ADR 0109](0109-rating-percentiles.md), [ADR 0112](0112-public-status-page-and-internal-monitoring.md), [ADR 0143](0143-public-network-stats.md), and [ADR 0165](0165-what-the-operations-dashboard-measures-keeps-and-shows.md) (which Celery Beat entries have a Sentry cron monitor)

This answers issue #142.

## Context

OPEN has about 30 scheduled jobs. Celery Beat sends them from `CELERY_BEAT_SCHEDULE`. A job that stops, or fails on every run, changes nothing a player sees that day. Old sessions stay, notices wait, and charts grow old.

Until now each entry was a cron monitor in Sentry, apart from a few. Sentry's free plan [includes one monitor](https://docs.sentry.io/pricing/quotas/manage-cron-monitors/), and OPEN stays on that plan. On 2026-12-27 production had 21 active monitors and three that Sentry had left off, and Sentry says it may turn off monitors without a budget. So a stopped job could go unreported.

The status page alert (#544, ADR 0112) already shows another way. A task on the worker looks at a stored time and logs an error, and Sentry sends the email. The free plan includes errors, up to a monthly limit.

## Decision

- **Only `worker-heartbeat` keeps a cron monitor.** Something outside OPEN has to notice a stopped worker or a stopped beat. One monitor does that for all jobs. The rating replay and `recompute_ratings` no longer check in. A person runs `recompute_ratings` and sees it fail.
- **OPEN watches every entry itself.** `config/scheduled_jobs.py` stores when each job last succeeded, from Celery's success and failure signals. Only runs that beat sent count. A replay queued after a match change does not, so it cannot hide a beat that stopped sending the entry.
- **`check-scheduled-jobs` runs every 15 minutes.** It reads the schedule from settings, so a new entry is watched without any other change. A test fails for an entry it cannot check.
- **A job is late when no run has succeeded for its grace time after one was due.** The grace is `expire_seconds` plus the task's hard time limit, and at least an hour. No run that beat sent can still end after that. The hour covers a long rating replay that holds the one worker.
- **One error for each stoppage, repeated once a day.** The events of one stoppage share a fingerprint, the job and its last success, so they join one Sentry issue. An event on each check would be 96 a day for one broken job, which would use up over half of the plan's monthly errors.
- **The error says "failing" when runs failed since the last success, and "late" when none did.** It names the job, the time, and the count. It holds no argument, exception text, or task id of the job's run. The log line and the Sentry event also carry the task id of the check's own run.
- **After a pause, each job gets its grace again.** When the check itself has not run for 55 minutes, the worker or beat was down. The heartbeat monitor reports that. Without this rule every frequent job would alert as soon as the worker comes back. A gap of 45 minutes is still normal: the 15 minutes between two checks, and a replay of 30.
- **The times are in the cache.** No table and no migration. When the cache is cleared, watching starts again, and a job that never succeeds is still reported after its grace.

## Consequences

- The check runs on the worker, so it is silent while the worker or beat is down. Only the heartbeat monitor reports that, so that monitor must stay on.
- A daily job is reported more than an hour after it was due, not at once. An error inside a task still reaches Sentry on its own at the time.
- A job that fails now and then, and succeeds between, is not reported here. Its errors are.
- A run stopped at its hard time limit counts as one failed run. Celery sends its failure signal twice for such a run, and only one of the two names the entry. Nothing may give the other one a name, or the run counts twice.
- The check cannot report its own stoppage when only its own entry is turned off. An entry that someone turns off in the admin is reported as late.
- The off-platform backup ([ADR 0089](0089-off-platform-backups-pull-model.md)) runs on another machine, so this check cannot cover it. It expects a Sentry cron monitor of its own, and the free plan's one monitor leaves no room for it. Before the backup is turned on, the owner chooses another free check-in service or pays for a second monitor. (2026-12-30: the owner chose Healthchecks.io, on its free plan.)
- If a success cannot be stored, a warning is logged, and a false alert may follow.
- Without Sentry, the error is a line in the worker's log.
- Queue length is not part of this. The operations samples measure it (ADR 0165).

## Alternatives considered

- **Pay for a monitor for each entry.** About 30 monitors, for a cost that grows with each new job.
- **A table of runs.** It would keep a history, which nothing needed then. The staff Operations page (#807) uses the same rules and times from `config/scheduled_jobs.py`, and shows a failed run before it is overdue.
- **Report each failed run.** Sentry already gets the task's own error. That says nothing about a job that never ran.
