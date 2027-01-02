---
paths:
  - "apps/operations/**"
  - "config/operations.py"
  - "config/data_stores.py"
  - "config/counters.py"
  - "config/task_counters.py"
  - "config/request_counters.py"
  - "config/request_labels.py"
  - "config/service_calls.py"
  - "config/security_counts.py"
  - "config/delivery_counts.py"
  - "config/response_times.py"
  - "apps/devdata/operations.py"
  - "docs/operations-dashboard.md"
---

## Operations samples and dashboard

ADR 0165 holds the rules, each with a number (OD1 to OD33). Read it before adding a metric, and name tests after the rule (`test_od13_...`).

- `apps/operations` (#804) stores numbers about OPEN's services over time. A metric is one named measurement, and a series is a metric with one of its labels. `Sample` holds one number for each series and time, for 30 days. `DailySample` holds one row for each series and UTC day, for 397 days.
- **To add a metric:** define a `Metric` in `apps/operations/collectors.py` and register it with `@collector(...)` on the function that reads it. The tables, the tasks, `read_series`, and the development seed need no change. One collector's metrics share one cadence.
- **Give a metric a new name when its cadence or `combine` changes.** Its old rows no longer fit: the roll-up could skip real days, or old days could read as gaps or as incomplete.
- An hourly, daily, or weekly collector that fails is tried again every 5 minutes. One that loads something heavy, such as the engine snapshot (OD19, at most once an hour), must limit that itself.
- `seen_by` has no default: `ALL_STAFF`, `SUPERUSERS`, or the one admin permission that guards the records a metric counts (OD26). A test checks that the permission exists. `typical` is read only by the seed.
- **Privacy:** a sample is a number, never text. Names and labels come from code, never from a request, a row, or another service's answer (OD2). Never a name, an email address, an OPEN Code, a row id, an IP address, a path, a host, or a partner application (OD3). Nothing that follows or counts different people (OD4). Counts of records are hourly, daily, or weekly at the finest, as OD8 says. When in doubt, leave it out (OD10).
- A collector returns its readings or raises. When it raises, or returns a series that is not its own, a repeated one, or a number that is not finite, nothing of it is stored, and the log gets its metric names and the exception's class only. Return 0 for a real zero, and leave a reading out when it is not known: a missing row is a gap (OD21). A `ranking` stores no zeros, and a ranking whose values are all zero is read again on each run.
- `database=True` (the default) reads in a transaction under the 2 second statement timeout of `config.operations.db_check`, with the JIT compiler of Postgres off. Use `database=False` for a collector that waits on Valkey or another service, so no transaction stays open meanwhile.
- `registry.py` and `collectors.py` load in every process: import models and `config.operations` inside a function. The one exception at the top of `collectors.py` is `audit_groups.py`, which imports `AuditAction` for its labels. It works because `OperationsConfig.ready()` runs after every model is loaded, so never import `collectors.py` before that, such as from a `models.py`.
- Write samples and daily rows only through `apps/operations/services.py` (and the seed). Release markers have their own module (see Releases). `save()` and `bulk_create()` refuse a series outside the registry, and check constraints refuse text that is not shaped like a name. `QuerySet.update` and raw SQL skip the first check.
- `take_samples` lets `SoftTimeLimitExceeded` through: it is an `Exception`, and catching it would run into the hard limit, which kills the worker process. Keep that `except` first.
- `roll_up` rolls days up oldest first and deletes only after every day succeeded. Never delete samples anywhere else, except in the development seed, which replaces the history.
- `read_series` is the only read for history charts. `read_totals` (sums over a range) and `read_days` (sums for each UTC day) serve the sections of the Requests, Tasks, Delivery, Security, Matches, Activity, and Totals tabs, and both leave out what has no row. `read_series` combines in the database, runs one query for each pair of a step length and a newest step (and one more for a year, to ask which day was rolled up last), and returns None for a gap. A year works out a finished day that has no daily row yet from its samples, with the same SQL as the roll-up (`_DAYS_FROM_SAMPLES`), so a late or missed roll-up leaves no false gap. Keep that read in one statement: a roll-up may commit at any moment.
- The series limits (200 every 5 minutes, 1,000 every hour, 1,400 in the daily rows, OD14) are tested. Raising one needs a new size estimate in the pull request.
- Beat: `take-operations-samples` runs at minute 3 of every 5 with `expire_seconds` 120, and `roll-up-operations-samples` runs daily at 00:27 UTC. Neither has a Sentry cron monitor (OD20): only `worker-heartbeat` has one, and `config/scheduled_jobs.py` reports a late or failing entry (ADR 0169). Keep other entries off the sampling minutes; a test checks it.
- `queue_length` for `webhooks` often reads 1 with nothing stuck: `send-due-webhook-events` runs each minute, so its message can still wait while the sampler reads. Never set a threshold there at 1.
- `config/operations.py` holds the live checks behind the Operations pages (ADR 0066), each under its own time limit. Collectors reuse its public functions.

### Counters (#807, OD18, OD22, OD23)

- `config/counters.py` is the only way to write a counter. `write()` never raises. A process that runs tasks waits at most 0.25 seconds in all, through a helper thread. The worker's main process passes `helper=False`, because it forks: there 0.25 seconds is the limit of each step on the socket, not of the whole write. A failure, or a write over 0.1 seconds (`SLOW_SECONDS`), stops counting in that process for 30 seconds. Only a failure closes the connection. `completes=True` ignores the pause: only for the rest of a write that worked, and only in the main process. Do not use the cache for a counter: its timeouts are 2 seconds, which is still too long.
- `config/task_counters.py` counts the worker's tasks, from the receivers in `config/celery.py`. The child process counts runs. The main process sends the marks (`ticks`), measures how busy the worker is, and counts lost runs. A receiver must never raise or change a task.
- A stored key, field, or value holds a name from code, a number, a time, or a random worker token. Never an argument, a result, a task id, an error's text, or a host. The privacy test sees every write.
- A run that was killed or stopped at its hard limit is `unfinished`, not `failed`. The main process counts it from Celery's `task_failure`, only for the one signal that has the run's request (a hard limit sends two). A worker that is gone cannot, so another one counts its runs, once its own writes have worked for 3 minutes (`working_since`): after an outage of Valkey the others need that time to say that they live. Never count a run because its entry in `RUNNING` is old: its end may only not have been written. Never remove an entry of a worker that lives, except from its own child or as it stops.
- `TASK_NAMES` are the metrics' labels. A task that beat does not send goes in `OTHER_TASKS`, and every name goes in `reviewed_dashboard.py`. Tests check both.
- A metric over counters has `finished=True`: the collector gets the start of a step that has ended, and may be asked again for one that had nothing. Return nothing when nothing was counted: no window with any field, or no `ticks` for a number that divides by it. The sampler asks only for steps that the counters still hold whole (`first_known_step()`), but for every kept day of a daily one: `emails_by_group` (#811), whose key lives until 3 days after the day, gives nothing for an older one.
- Tests get an in-memory store (`counter_store` in the root `conftest.py`). `config/tests/counted_tasks.py` runs a task through the real signals.

### Requests (#808, OD5, OD18, OD32)

- `config/request_counters.py` counts each request in memory, and one watcher thread for each web process writes the counts. Never write to Valkey from a request here. The middleware never changes an answer and never stops an exception, `SystemExit` included.
- The hooks in `gunicorn.conf.py` import inside the function: the process that forks must load no settings and start no thread.
- A field holds an area, a result, a range, or a name from `config/request_labels.py`. Never a path, a field's name, a message, or an application. A new operation id or error code goes in that file, and a test says so.
- Never count the code of a refused token (`TOKEN_REFUSALS`) or an error of OAuth, also not under `other`. An answer under `oauth/` counts only when it has a readable `code`, so never decide there by the `error` or a list: all staff see this tab, and those numbers are for superusers (#816).
- Never count a 429, a slow request, or an operation of the sign-in area, also not under `other`. Every total for all staff leaves the area out, except server errors. Its p50 and p95 are shown through `percentile_at_most()` only.
- `Drawn.seen_by` replaces the permission of every metric of a chart. It can open a guarded metric: only for lines that do not tell the counts, with an entry in `reviewed_dashboard.py` when it opens the chart to all staff. It can also guard more tightly than a metric does, as the rated players chart does with the open provisional ratings. That needs no entry. Never remove such a guard.
- Tests get no watcher thread (`_no_request_counter_thread` in the root `conftest.py`).
- A test that seeds a history of the whole registry has the marker `operations_history`, which empties the tables afterwards. Its dead rows would slow down the first read of a later test (`apps/operations/tests/history.py`). Tests in `apps/devdata/tests` seed one metric of each kind without it.

### Ratings (#812, OD6, OD9, OD12, OD19, OD26)

- Only the `read_unrated_matches` collector loads the engine snapshot, through `operations.unrated_matches()`. It sets a cache key for the hour before the load, so a failed load is not tried again in that hour. Never load the snapshot from `rating_health.py` or any page: a test reads the SQL of every page.
- `unrated_matches()` gives no count while it would tell the total of counted matches, and the size is stored rounded up to 100 KB, because the exact one counts players. Keep both: all staff see these two (OD8, OD26).
- `rating_health.py` shows no rating, no OPEN Code, and no number in rating points. Replays come from their rows, so never add a sample that copies one. How many matches a replay read and why it ran need `matches.view_match`.
- The wait of a match is measured from the header `open_queued_at`, which `before_task_publish` adds to the live update task only. It holds a time, nothing else. The receiver must never raise or stop a message. The worker counts the wait only when that run rated the match.
- `WAIT_BOUNDS` are stored in the labels, so changed ranges need a new metric name.
- The rows of the #703 section check `view.may_see()` before they read. Never say that a row is missing.

### Matches (#813, OD3, OD6, OD7, OD8, OD26)

- `match_records.py` counts and `match_health.py` shows. Never count a match, a flag, or a file while a page opens: a test reads the SQL of the tab.
- Never select a report, a file's content, or a typed reason, and never split a number by player, organizer, club, event, or application. Count the rows of a report in the database.
- The labels are written out, because `collectors.py` loads no model. Tests compare them with the enums and the error codes. A label is stored, so never rename one. `CONFIRM_BOUNDS` are in the labels, so changed ranges need a new metric name.
- A query over a range of `created_at` goes through `recorded()`, which names every state so that the index `matches_status_created_idx` serves it.
- Held matches use `holding_flag_q`. A test compares the count with `held_condition()`. Never write the hold rule again.
- "How matches ended" needs `audit.view_auditevent`, and every other part `matches.view_match`. The judge says nothing of the matches to somebody without the second.
- An Account deletion moves none of these numbers (OD8). `test_matches_and_deletions.py` checks every metric that needs `matches.view_match`, except `live_updates_refused` (#812): give its Account a record of each new kind.
- Disputes and holds are never a warning (ADR 0034). Only a bulk void unfinished after an hour is.

### Delivery (#811, OD3, OD4, OD8, OD26, OD32)

- `config/delivery_counts.py` counts what became of emails and pushes, `delivery_records.py` counts webhook rows, and `delivery_health.py` shows both. Never count a try or an event while a page opens: a test reads the SQL.
- **Count after the row's outcome is stored,** outside any transaction, and before the task's `raise`. A count must never raise, send again, or lose a retry. `test_delivery_counts.py` in `apps/emails` and `apps/notifications` runs the tasks with a Valkey that refuses and one that hangs.
- Never put a group in the key of the 5 minutes, and never give the day's key a time to live that starts again. The emails by group need `accounts.view_user`, daily, and no other part may hint at them.
- Never split webhook numbers by application, endpoint, or event type. Match events would show matches.
- `webhook_endpoints_on` and `webhook_endpoints_turned_off` stay guarded and apart from the open endpoint numbers. The first gives the guarded total with them, and the second tells by day what the Audit Events guard.
- Count SENT and FAILED only when `row.delete()` removed the row. The sweep counts in a `finally`, and its `mark()` is what makes a quiet hour or day zero (OD23). Never judge that by the worker's key.
- An endpoint that fails is never a warning. The budget warns from `budget.warning_from()`, which the log line uses too.
- "Late" and `due_waits()` share `_due_before()` in `apps/webhooks/status.py`. Never write that rule again. Only the time without a try has the "Late" line. Any try at the endpoint starts it again, so it never shows a backlog. `oldest_due_webhook_event` does.
- An Account deletion moves no stored number, only what waits (OD8). `test_delivery_and_deletions.py` names each one.

### Releases (#817, OD12)

- `releases.py` is the only place that writes `ReleaseMarker`. `report_release()` never raises, except `SoftTimeLimitExceeded`, and is cheap to call again: a process compares every 4 minutes. After its first comparison it replaces only a marker that is 15 minutes old, so the two releases of a deploy do not take turns. It tries the lock and never waits for it, and each query has half a second. The web calls it from the readiness check and the worker from the `take_samples` task. It must never change the answer of the check, or stop the samples.
- A marker holds a commit or a version of two or three numbers, never other text. Four numbers could be an IP address (OD3). Show the running release only through `running_release()`, which checks its shape.
- A chart gets the releases from `page_markers(view)` or `release_markers(since)`. `HistoryChart.markers` adds others, such as the version changes on the Ratings tab.
- `release_tab.py` tells of a setting only through `SWITCHES` and `SERVICES`, whose functions return a bool. Never put a setting's value on a page. The exception is the spec version and the parameter set of the engine, which are fixed in code. A new setting whose name says that it may hold a secret goes in one of the two lists in `test_release_tab.py`.

### Calls to outside services (#820, OD30 to OD32)

- `config/service_calls.py` records how a call went. `record()` raises no error of its own, but an exception that a signal raises, such as Celery's soft time limit, passes through. Call it outside the `except` that caught the error. For a call that must not be repeated, such as an email, call it after OPEN stored the outcome. `delete_removed` counts inside its transaction, because a delete may run twice. A task with a soft time limit uses `record_at_end()`, which drops the limit when it comes while counting. The picture sweep uses `record()`, because it must stop at its limit.
- Never call a service to test it (OD31). Never record an address, a key, a host, an error's text, or which push service it was.
- The breached password check records no time, no count, and no result (OD32): only the day of the last call and the failures since a success, in a key of its own that expires at a time counted from that day. Never add one, also not in a log line or a chart.
- `config/response_times.py` holds the ranges and works out p50 and p95. Its labels are stored, so a changed range needs a new metric name.
- The web counts too. Never turn on gunicorn's `preload_app`: the helper thread would start beside a fork.

### Data stores (#809)

- `config/data_stores.py` holds the live reads of Postgres and Valkey, for the page and the collectors. It returns numbers, times, and the names of OPEN's own tables and indexes. Never select a query's text, a user, an application name, or an address, and never keep a field of `INFO` that is not in `ValkeyInfo`.
- Every read must work for `open_app` with the grants it has. A test runs them as a role with the real grants file. Never add a grant or a database user for the dashboard. No read takes more than an `ACCESS SHARE` lock.
- A session of another database user has no state and no transaction time. Say so wherever the page shows them: unknown is not "none".
- A rate is the difference between two samples in a row (`_counted_since()`). When the counters may have started again, or the sample before is missing, store a gap, never a sum of several steps.
- The last cleanup of each table needs `accounts.view_user`, and the rows waiting for cleanup are one live total, never a sample (OD32).

### What OPEN refused (#816)

- `config/security_counts.py` counts refusals by kind and by a fixed reason. In a request or a task `note()` never raises and never waits: the write comes after the answer (`request_finished`), or after the task. Elsewhere, such as in a command, it writes at once. Never write before the answer, because its time could tell whether an address has an Account.
- Never pass anything but a `Kind` and a name from code: no address, IP address, app, path, or hash of one (OD3, OD4). No finer time than the hour, in a key that expires at a fixed time.
- A new throttle scope or allauth limit needs its name in `REASONS`, a readable name in `security_tab.py`, and an entry in `reviewed_dashboard.py`. A second allauth limit on a path that already has a name counts under that name instead, and goes in `COUNTED_AS` in `test_security_counts.py`. A new way to refuse a sign-in, a code, a partner token, or an admin visit calls `note()`. An outbound refusal counts where OPEN would send or register, never in `validate_url()`: a caller that gives up on its own `validate_url()` calls `count_refusal()`. One exception: the target of a listing link's redirect counts through `validate_destination()`, though OPEN sends nothing there.
- `Kind.TOKEN_EXCHANGES` counts failed exchanges of a caller with the MCP server's secret, and `Kind.EXCHANGE_CALLERS` calls without it, which any stranger can send (#945, `apps/partners/exchange_view.py`). Keep them apart. `apps/partners/exchange_alert.py` reads the same counts and uses `SECURITY_SPIKE_LEAST`, `SECURITY_SPIKE_FACTOR`, and `read_usual()`, so a change of these moves that alert too.
- `Kind.API_TOKENS` counts bearer tokens refused on the reads of AI assistants (#946, `apps/partners/assistant_auth.py`). Any stranger can send those, so it never shares a count with the two above, and nothing alerts on it.
- Everything on the Security tab is for superusers.

### Activity (#814)

- `review_queues.py` lists the review queues, and `audit_groups.py` the group of each `AuditAction`. A new action needs its group, or a reason in `LEFT_OUT` (read OD6 to OD8 first), and an entry in `reviewed_dashboard.py`.
- Read only the action and the time of an Audit Event, and only for whole UTC days that ended. Never show the time of one on the dashboard.
- A queue of reports may hold one about the viewer, which its admin list hides. So `hidden_by` names the tie that hides the queue from them everywhere: the row, the charts (`HistoryChart.hides`), the status, and what is read. Read only the viewer's own ties, treat a failed read as hidden, and never raise there: every page asks it for its links. A new queue of reports needs its tie.
- Never count a review queue while a page loads, and never sample one more often than each hour (OD8). Never count or time anything by moderator. A median needs `LEAST_CLOSED` closed items.
- `HistoryChart.also` puts metrics with different permissions in one chart. Its title must name none of them. `HistoryChart.for_viewer()` takes out the lines that a person may not see: draw charts only through `draw_charts()`.
- A daily metric with `finished=True` counts whole days: its collector gets the start of a day that ended an hour ago (`SETTLED_AFTER`), and every kept day without a row is asked for in one run. Its reads end with `last_shown_day()`.

### Totals (#815)

- `totals_tab.py` shows the metrics in `TOTALS`, and `players_total`, `provisional_ratings`, and `settled_ratings` of the Ratings tab. Rated players are the last two together, only for `players.view_player`, though all staff see the provisional ones alone. A total of this tab that an Account deletion moves, up or down, is weekly, never finer (OD8, as amended). The one exception is `data_exports_waiting` with `oldest_data_export_age`, hourly to show a stuck build. `test_totals_and_deletions.py` checks `TOTALS`: give its Account a record of each new kind. `test_rated_players_and_deletions.py` checks the rated players. Plain counts only: select no field of a row.
- New Accounts and deletions are those of the whole week before the row's Monday. Never fill the past in from other records.
- Deletions hold `account.delete` and `player.underage_remove` as one number (OD7, as amended). Never split it, never count either alone, and never name the second on the page.
- `is_deleted_account()` in `apps/accounts/deleted.py` finds the kept rows of deleted Accounts. Leave them out of every total of Accounts.
- Each total has its own permission. The note, the titles of the shared charts, and any status name none of them.

### The dashboard (#806)

`docs/operations-dashboard.md` shows how to add to it. Change it in the same pull request.

- `tabs.py` lists the tabs, and the overview is built from them. A tab has parts: facts, sections, and history charts. Each part names who may see it, a chart through its metric, and `may_see` alone decides. A tab has no permission of its own: with no visible part it is left out, and its address answers 403.
- A judge gives a tab's status, which the overview shows too. It calls `view.may_see()` before it uses a count that is not for all staff. It returns a problem that one read proves even when another read failed. Every warning, problem, and unavailable result names a heading of `docs/runbook.md` (`Runbook`) that helps with it. OK, off, and quiet name none.
- Limits live in `thresholds.py`, or in the function behind the public status page. The one of the email budget comes from `apps/emails/budget.py`. The late limit of a scheduled task comes from `config/scheduled_jobs.py`. Never write one in a judge or a template.
- Read through `view.need()` or `view.check()`, so a check runs once for a page and a failure shows "unavailable" in its own part only. The overview never inspects the workers.
- `test_dashboard_privacy.py` (#818) runs every collector and opens every tab with marked personal data, and looks for it in samples, cache, logs, and pages (OD3). A new metric, and a new fact or section for all staff, needs an entry with a reason in `apps/operations/tests/reviewed_dashboard.py`. A new kind of record needs a marked one in `make_marked_records()`. When it fails, fix the panel: never loosen a check, and never add an entry only to make it pass.
- `task_health.py` builds the sections of the Tasks tab. It reads the counters once for each page, and nothing at all when `view.cache_answers` is False. Whether an entry is late comes only from `config.scheduled_jobs.judge()`.
- A slow check goes through `kept_check()`, which runs it on a page load and never on a refresh. What it keeps in the cache follows OD3.
- A timed refresh sends `X-Operations-Refresh: true`. It never moves the session's "last seen" time (OD27), and gets 403 without a valid admin session. Never answer one with a redirect: the browser follows it, and the next page moves "last seen".
- `hx-boost` goes on the tab, range, and tile links only. No inline script or style, no `hx-on`, no `js:` value, and no trigger filter. The Content Security Policy does not change.
- No test runs `dashboard.js`. After a change to it, the templates, or HTMX, open the pages in a real browser with `CSP_REPORT_ONLY=false`, as the upgrade steps in the guide say.
