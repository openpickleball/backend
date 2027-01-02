# The Operations dashboard

The staff Operations page in the admin (`<ADMIN_URL>operations/`) is an overview with a tab for each area (#806, ADR 0165). It reads only: it changes nothing and sends nothing. `docs/runbook.md` says how staff use it. This page is for the people who change it.

## Where things are

| What | File |
| --- | --- |
| The tabs and what each one shows | `apps/operations/tabs.py` |
| The parts a tab is made of, and `build_page()` | `apps/operations/dashboard.py` |
| The limits | `apps/operations/thresholds.py` |
| The live checks, each with its own time limit | `config/operations.py`, and `config/data_stores.py` for Postgres and Valkey |
| The sections of the Tasks tab | `apps/operations/task_health.py` |
| The parts of the Release tab, with its lists of settings | `apps/operations/release_tab.py` |
| The release markers | `apps/operations/releases.py` |
| The sections of the Data stores tab, and the estimate of the growth | `apps/operations/data_stores.py` |
| The counters of the worker | `config/task_counters.py`, over `config/counters.py` |
| The Requests tab | `apps/operations/request_health.py` |
| The counters of the web | `config/request_counters.py`, over `config/counters.py`, with the hooks in `gunicorn.conf.py` |
| The operation ids and error codes that may be counted | `config/request_labels.py` |
| The Services tab | `apps/operations/service_health.py` |
| The Ratings tab | `apps/operations/rating_health.py` |
| The Matches tab, and what its samples count | `apps/operations/match_health.py`, `apps/operations/match_records.py` |
| The Delivery tab, and what its samples count | `apps/operations/delivery_health.py`, `apps/operations/delivery_records.py` |
| What became of emails and pushes | `config/delivery_counts.py`, over `config/counters.py` |
| How calls to outside services went | `config/service_calls.py`, over `config/counters.py` |
| The Security tab | `apps/operations/security_tab.py` |
| What OPEN refused | `config/security_counts.py`, over `config/counters.py` |
| The Activity tab | `apps/operations/activity.py` |
| The review queues, and what their samples hold | `apps/operations/review_queues.py` |
| The group of each Audit Event action | `apps/operations/audit_groups.py` |
| The Totals tab | `apps/operations/totals_tab.py` |
| The ranges for response times | `config/response_times.py` |
| The rules for a late or failing scheduled task | `config/scheduled_jobs.py` |
| The view and its addresses | `config/admin.py` (`OpenAdminSite.operations`) |
| The templates | `apps/operations/templates/admin/operations/` |
| The script and styles | `apps/operations/static/operations/` |
| The charts, tiles, and their refresh | `apps/charts`, `docs/charts.md` |

## Add to a tab

Everything is in the `TABS` list. The overview is built from it, so a new tab gets its tile without more work.

- **A number:** add a `Fact(title, seen_by, read)`. `read` gets the `View` and returns text, or a `Value` with a link.
- **A chart:** add a `HistoryChart` with the name of a metric in `apps/operations/registry.py`. The metric says who may see it. `on_overview=True` also shows the chart on the overview. `kind=ChartKind.STACKED_BARS` stacks its labels, for parts of a whole. `drawn=Drawn(unit, lines)` works out other lines from the stored series, such as p50 and p95 from counts in ranges. `Drawn(..., seen_by=ALL_STAFF)` shows those lines to people who may not see the metric. Use it only when the lines do not tell the numbers behind them, and give the reason in `reviewed_dashboard.py`. `seen_by` can also guard more tightly than the metric does, when the lines tell more than the metric alone. The rated players chart does that. It needs no entry there. `usual=True` adds what is usual at each hour of the day (see "The usual range"). `markers=function` adds lines at a time beside the releases, such as a new engine version (see "The Ratings tab"). All charts of a page are read with one call.
- **One chart of several metrics:** `also=((metric, line name), ...)` adds more metrics without labels to a chart, with the same unit and cadence. Each keeps its own permission. A person gets the lines they may see, and nothing says that there are others, so the title must name none of them. `hides` takes out a line for one more reason than the permission. It must not raise. With `drawn`, the metrics may have labels, and `drawn` works the lines out from all of them. When `drawn` has a `seen_by`, all of them share it. The rated players chart on the Totals tab is an example.
- **A table or other content:** add a `Section(title, seen_by, template, build)`. `build` returns the values the template needs. `uses_range=True` says that it follows the time range, so the page shows the ranges even when a person sees no chart.
- **A tab:** add a `Tab` with a `slug`, a `title`, and a `judge`. The judge returns a `Finding`: the status, one sentence, and the runbook heading that helps. Every warning, problem, and unavailable result needs one. OK, "Off", and "No recent calls" need none. Add the heading to `Runbook` in `dashboard.py`, and test each way your judge is not OK (`config/tests/test_fix_operations_runbook_targets.py` has the first ones, `apps/operations/tests/test_task_health.py` those of the scheduled tasks).
- **A tab without a judge:** leave `judge` out when nothing on the tab can be good or bad, as on Totals. Its tile on the overview then reads OK with "Nothing is checked here." Add its slug to `test_every_tab_is_covered` in `config/tests/test_fix_operations_runbook_targets.py`, which lists these tabs.

```python
Tab(
    slug="delivery",
    title="Delivery",
    judge=delivery_health.judge,
    facts=delivery_health.FACTS,
    sections=delivery_health.SECTIONS,
    charts=delivery_health.CHARTS,
)
```

Rules:

- **Read through the view.** `view.need(name, function)` runs a check once for each page, however many parts use it. When the check fails, only the parts that need it say "unavailable". Use one name for one check. Pass `database=False` for a check that does not use Postgres.
- **A failed read must not hide a problem.** A judge that uses two reads first looks at what it knows. It is "unavailable" only when nothing it could read is wrong.
- **Use `kept_check()` for a slow check.** A page load runs it and keeps the result for up to an hour. A refresh shows the kept result with its time, and never runs the check.
- **Take a limit from `thresholds.py`**, or from the function behind the public status page, so the dashboard and the status page agree. The warning of the email budget comes from `apps/emails/budget.py`, so the dashboard and the log line agree. When a scheduled task is late comes from `config/scheduled_jobs.py`, so the dashboard and the alert agree. Never write a limit in a judge.
- **No personal data.** Show counts, times, and codes. A count that only some staff may see goes in its own part.

## The Requests tab

The tab (#808) shows how many requests the web handles, which fail, how fast it answers, and how full it is. `RequestCountersMiddleware` counts each request after its answer. Health checks are not counted.

- **The area** comes from the route that matched, never from the path as it was sent. An operation with `PartnerAuth` is partner, one without any auth is public, and every other one is app. An address without a route is `other`, and so are static files. A test walks every address of the project, so a new mount without an area fails.
- **Operation ids** are counted only for server errors and for requests over a second (OD5).
- **Partner codes** come from the `code` and `errors` of a refused answer. The bulk operation answers 200 also when it refuses matches, so it reports them itself with `note_failures()`. Each match, or each request, counts a code once. The codes of a refused token (`TOKEN_REFUSALS`) and the errors of OAuth are not counted, also not as `other`. So an answer of the token or the revoke address counts only when it has a `code`, such as `throttled`, and nothing when it cannot be read: how often OPEN refuses one is for superusers, on the Security tab (OD26).
- **The sign-in area** is every address under `_allauth/`, and `/oauth/authorize/`, the page that a player opens in Log in with OPEN. The token, revoke, and exchange addresses are partner, though only OPEN's own MCP server calls the last one (#945). Its number of requests, its 429 answers, and its slow requests are never shown to all staff, and the last two are not even counted (OD32). Every total leaves the area out, and its title or sentence says so, because the overview does not show the note of the tab. All staff see its server errors, and p50 and p95 as the end of a range ("at most"). A time over 25 seconds reads as 25 seconds. The judge looks at the number of its errors only, because a share would tell the number of requests.
- **429 answers here and on the Security tab** are two counts. This tab shows all staff how many each area answered, without sign-in. The Security tab shows superusers which limit refused, sign-in included.
- **How busy the web is** comes from a thread that looks at each process once a second. "Most requests at once" is the most processes that were in use in the same second. It does not see the time after an answer in which a process writes what it refused (#816).
- **Restarts and timeouts** come from the hooks in `gunicorn.conf.py`. A worker that replaces another one is a restart. The first ones after a start are not.
- **The rankings** add the hours that are not stored yet from the counters. The range of 13 months has whole days only.

**A new operation or a new error code** needs its name in `config/request_labels.py`. A new error of OAuth needs none there, but its reason in `config/security_counts.py`. A test fails until it is there, and says what to add. For error codes this holds only for those in `config/error_codes.py`. An operation that is hidden from the API document counts as `other`.

## The Tasks tab

What the tab (#807) says about schedules and runs has three sources. They answer different questions, so do not mix them up. The heartbeat, the workers, and the queues are live checks in `config/operations.py`.

| Source | Answers | Lives |
| --- | --- | --- |
| `scheduled_jobs.job_statuses()` | Is each entry of `CELERY_BEAT_SCHEDULE` on time? The alert uses the same rules (ADR 0169) | 30 days in the cache |
| The counters in Valkey | What runs now, the last starts, and the counts of the last hours | 6 hours for the counts, 7 to 30 days for the rest |
| The stored samples | The same counts, for each hour | 30 days, then 397 days by day |

- A row of "Scheduled tasks" is one entry of the schedule. A row of "Task runs" is one task, whoever sent it, so its numbers also hold the runs that a request or a person started.
- **Late:** no run succeeded for the grace time after one was due. **Failing:** runs failed since the last success. It is a warning at first, and a problem once the entry is also overdue, which is when the alert is sent. **Never ran:** OPEN knows of no success yet, and none is overdue.
- While beat or the worker is stopped, the page shows entries as late, though no alert can say so: beat sends the check that alerts, and the worker runs it. Once they are back, the next run of `check-scheduled-jobs` gives each entry its grace time again. That takes up to 15 minutes, and until then the page still shows the entries as late.
- **Never finished:** the run started, and its process was killed or stopped at the hard time limit. A long run is not that. The worker's main process counts such a run when Celery reports it. When the whole worker is gone, which means no sign of life for 3 minutes, another worker counts its runs, or the same one after it starts again. A worker does this only once its own writes to Valkey have worked for 3 minutes, and then once in each 5 minutes. So after a restart it takes about 4 minutes, and otherwise up to about 9. After an outage of Valkey, this wait gives every worker the time to say that it lives. Until the run is counted, "Running now" shows it as "Never finished". While Valkey stays slow, the wait starts again after each pause, so the runs of a worker that is gone are shown but not counted.
- An entry in "Running now" alone proves nothing, because the end of a run may not have been written. An entry that is 2 minutes past its time limit, on a worker that lived that long, was left behind. The page leaves it out, and nothing counts it. One case remains where a run that ended counts as lost: its end was not written, neither a new child process nor a later run took its place, and the worker was killed before those 2 minutes were over.
- The list of runs that never finished shows when each was lost, not when it started. For a worker that is gone, that is its last sign of life.
- A worker that takes over 3 minutes to finish its last task while it stops looks gone until it ends. A worker with the solo pool counts its runs, but it gives no sign of life, does not measure how busy it is, and counts no lost runs. So after 3 minutes a long run there reads "Never finished", and another worker counts it as lost. Use the prefork pool, as production does.
- A message that expired before a worker took it is no run and no failure.
- The hours without a stored sample are added from the counters, so the numbers include the last minutes. The 13-month range has whole days only.
- A new entry in the schedule needs nothing here. A new task that beat does not send goes in `OTHER_TASKS` in `config/task_counters.py`. Both need their task's name in `reviewed_dashboard.py`. A test fails without them.

## The Services tab

The tab (#820) shows whether the services OPEN does not run answer it. Nothing calls a service to find out (OD31). The five places below record how each call went (`config/service_calls.py`), and the tab reads that. No other call is covered: social login and partner webhooks are not on this tab.

| Service | Recorded in | Off when |
| --- | --- | --- |
| Email | `apps/emails/tasks.py` | The email backend is not Resend's |
| Pictures | `apps/players/pictures.py` | No bucket is set |
| Breached password check | `apps/accounts/breached.py` | Never |
| Push | `apps/notifications/push.py` | No VAPID key is set |
| Status checks | `config/status_page_alert.py` | `STATUS_CHECKS_ALERT_ENABLED` is off |

- **Six results:** success, refused (4xx), rate limited (429), server error (5xx, or an answer OPEN cannot read), no answer in time, and could not connect. An answer that is normal for a service is a success, such as a picture that does not exist or a push subscription that has ended.
- **The status** counts the failures since the last success: one is a warning, and three are a problem (`thresholds.py`). A service that nobody outside OPEN notices is never a problem.
- **Off and No recent calls** are their own statuses, so a service that nobody asked never looks OK. After one day without a call, OPEN does not know if a service works.
- **The breached password check shows less** (OD32). Its calls are mostly sign-ups, so only the day of the last call and the number of failures are stored. It has no counts, no times, and no chart. Its tile says "Working", "Failing", or "No calls in the past 7 days".
- **Push is one total.** Never record or show which push service it was: that describes a player's device.
- **p50 and p95 are estimates.** Calls are counted in fixed ranges, because percentiles cannot be combined (OD30). Slower than 25 seconds reads as 25 seconds.
- **Do not count the cleanup after a failure,** such as the deletes after a failed picture upload. A service that refuses one kind of call may still answer another, and a success would hide the failure.
- **When a call must not be repeated, record it after its outcome is stored,** such as an email's row. Always record outside the `except` that caught the error. In a task with a soft time limit use `record_at_end()`: it does not let the limit undo work that is done.

To add a service: add it to `Service` and `is_on()`, record its calls, add its texts to `_ABOUT` in `service_health.py`, and add it to `CHARTED_SERVICES` in `collectors.py`. Review its metrics in `reviewed_dashboard.py`. Then add a call to `run_marked_calls()` in `dashboard_privacy.py`, and a section to the runbook.

## The Delivery tab

The tab (#811) shows how emails, pushes, and webhook events went, for all of OPEN together. It names no recipient, template, partner application, or endpoint (OD3), and nothing on it counts opens or clicks (OD4). How the calls to the email and push services went is on the Services tab.

| Part | Comes from | Seen by |
| --- | --- | --- |
| Whether emails and webhook events are on time, and the emails waiting | A live check, by the rule of the public status page | All staff |
| Emails and pushes by what became of them, and the time from queued to sent | Counts of the send tasks, by the hour (`config/delivery_counts.py`) | All staff |
| The email budget of today | The count of the budget (`apps/emails/budget.py`), once an hour | All staff |
| Emails by group | Counts of the send tasks, by the UTC day | `accounts.view_user` |
| Webhook tries, response times, retries, and lost events | The rows of the tries and the events, once for each hour that ended | All staff |
| Webhook events waiting, how long the due ones have waited, and the endpoints that rest or fail | Hourly samples | All staff |
| Webhook endpoints that are on, and those turned off by OPEN | One count a day | `webhooks.view_webhookendpoint` |

- **No try and no event is counted while the page is open** (OD8). Only the public status looks whether an event is late.
- **Counting comes last.** A send task counts after the database says what became of the message. So a Valkey that fails can never send an email twice.
- **"Tried again"** counts each run after which OPEN tries again, by a retry or by the sweep. One email can count there several times. "Given up" also counts the emails that the sweep deletes after three days. "Sent" and "Given up" count an email once: only the run that deleted its row counts it. So an email that the sweep deleted while its send ran is "Given up", also when it went out. An email or a push subscription that is deleted for another reason, such as an Account deletion, counts nowhere.
- **The emails by group** need a permission, because the account emails follow the sign-ups (OD32). They are of whole UTC days. No key in Valkey holds a group by a shorter time, and the key of a day expires at a fixed time. `apps/emails/groups.py` gives each template its group. Nothing that all staff see says that the part exists.
- **The status warns** when the emails of today reach `EMAIL_BUDGET_WARNING_PERCENT` of the budget, the same number as the log line. It uses the newest hourly count of this UTC day. With none yet, it says nothing. Late emails and late webhook events come first.
- **An endpoint that rests or fails never sets the status.** The receiver is the partner's, and OPEN turns the endpoint off and tells the partner by itself.
- **"Failing"** is an endpoint that is on, whose last tries failed, and that does not rest now. So each endpoint counts once.
- **Two times tell how long the due events have waited** (`due_waits()` in `apps/webhooks/status.py`). "The oldest due" counts from when the event was due, whatever happened since. The chart with the "Late" line shows the longest time without a try at the event's endpoint and without a rest of it, which the public status judges. Any try at the endpoint, of any event, and the end of its rest start that one again. So for a backlog look at the events waiting and the oldest due one. An event that waits for a later try is not due, so both can be zero while events wait.
- **The tries and the lost events are read apart.** When only one of them is stored, the page says so of the other. It never shows zero for it.
- **The endpoints that OPEN turned off** need a permission, because their number by day tells what the Activity tab reads from the Audit Events.
- **Test events** of a sandbox are not counted.
- **The links to the list of tries** show only to who may open it (`webhooks.view_webhookdelivery`). They set a filter for the result or the status, never for an application or an endpoint. The list has 30 days, not the time range of the page.
- **An Account deletion moves no stored number.** It deletes the player's rating events with their tries, so the events that wait, and how long, can fall at the next hour. An email that waits goes too. An hour that ended is read once, and stays. `test_delivery_and_deletions.py` names what moves.

To add an email template: a new first part of its name needs a group in `apps/emails/groups.py`. To add a `DeliveryError`: add it to `TRY_RESULTS` in `delivery_records.py`, give it a title in `_RESULT_TITLES` and a place in `_TRY_PARTS` and `_ERROR_PARTS` in `delivery_health.py`, and add the label to `reviewed_dashboard.py`. Tests compare the lists. The labels are stored, so never rename one.

## The Security tab

The tab (#816) shows how often OPEN refused something, for superusers only. It never says who caused it (OD3, OD4): not an address, an IP address, an app, a page, or a hash of one.

| Kind | Counted in | Reasons |
| --- | --- | --- |
| Failed sign-ins | `apps/accounts/lockout.py` | None. One total, for an address that exists and one that does not |
| Failed two-factor codes | `apps/accounts/lockout.py` | None |
| Requests over a limit | `config/throttling.py`, the middleware in `config/security_counts.py` for allauth's limits, `lockout.py`, and `social_urls.py` | The name of the limit |
| Refused partner tokens | `apps/partners/auth.py`, `apps/partners/views.py` for the token and the revoke endpoint, and `apps/webhooks/api.py` | Four of our own, and the errors of OAuth |
| Failed token exchanges | `apps/partners/exchange_view.py`, for OPEN's own MCP server (#945) | Three of our own. Only failures of a caller with the server's secret. A player who has to do something in OPEN first, a limit, and a player's token that only expired are no failure |
| Token exchanges without the server's secret | The same file | None. Any stranger can send these, so they never share a count with the failures |
| Refused API tokens of AI assistants | `apps/partners/assistant_auth.py`, on the reads that take one (#946) | None. Any stranger can send junk, so they never share a count with the two above |
| Refused outbound requests | `apps/outbound_http/client.py`: `request()` and `validate_destination()`. `count_refusal()` is for a caller that gives up a send or a registration on its own `validate_url()` | `RefusalReason` |
| Refused admin visits | `config/admin.py` | Not staff, no method that the admin takes, or no permission |

- **Counting comes after the answer.** `note()` only adds to a counter in the thread's memory. `begin()` and `finish()` run on Django's `request_started` and `request_finished`, and the write is in `finish()`. Never write sooner: the time of an answer could then tell whether an address has an Account. The web process can take no other request for as long as the write takes, at most 0.25 seconds, or about 0.35 when it first waits for the thread that writes the requests (see "Counters"). After a write that fails or takes more than 0.1 seconds, the process does not write for 30 seconds, whichever of its counters wrote.
- **In a task,** `finish()` runs after the task ended. A task that runs eagerly inside a request belongs to that request.
- **What is not counted:** malformed input at sign-in, a request without a token, a wrong code while a player adds an authenticator app, a wrong current password at a password change, an email address limit that allauth skips without an answer, a player's token without the player it needs (`PlayerTokenRequired`), and an admin session that ended, also while a password page waited for a lock. A URL that OPEN only reads counts nothing either, because OPEN sends nothing: `validate_url()` alone does not count, and the domain check of an Organizer does not count a website whose host is refused or an IP address. One exception does count: a listing link that redirects to a refused address, though OPEN never follows it. A passkey that is malformed does count, because its answer is the same as for a wrong one.
- **One hour has one hash,** `open-counters:security:<start>`. It expires 6 hours after the hour, at a time that no write moves, so its time to live does not show when somebody failed to sign in. The readiness check adds to `ticks`, so a quiet hour is zero and an hour in which the API was down is a gap.
- **The totals store zeros, and the reasons do not.** "Refusals by reason" adds up the stored hours of the time range.
- **The status** is a warning when one of the last 3 hours has at least 30 of one kind, and more than 3 times the usual high end of that hour (`thresholds.py`). It is never a problem.
- **"Staff without the permission"** also has a few late refusals of an admin save, when somebody else changed the record meanwhile.
- **Two-factor:** active staff and superusers, with and without a method. An Account with only a passkey counts as "with two-factor", though the admin refuses it while `ADMIN_WEBAUTHN_ORIGIN` is empty. An Account with only TOTP counts as "with two-factor" too, though the admin refuses it while `ADMIN_REQUIRE_PASSKEY` is on. The refusal reason "Staff without two-factor" follows the admin's rule, so it includes both. "Staff without a passkey" counts those who lose the admin when `ADMIN_REQUIRE_PASSKEY` is on (#979). It is shown whatever the setting, and the status does not judge it.
- **What ends soon:** the first old secret to end while an app or a webhook endpoint changes its secret, and Valkey's certificate. The page reads the certificate from a connection of OPEN's own, on a page load only (`kept_check()`). Those of Postgres and of the public sites are not shown: psycopg does not give the first, and the page asks no other host (OD31).

To count another limit: a new throttle scope, or a new entry in `ACCOUNT_RATE_LIMITS` or `MFA_RATE_LIMITS`, needs its name in `REASONS` in `config/security_counts.py`, a readable name in `security_tab.py`, and an entry in `reviewed_dashboard.py`. A limit of allauth also needs its path in `_ALLAUTH_LIMITS`. A second allauth limit on a path that already has a name counts under that name instead. In `apps/accounts/tests/test_security_counts.py`, it needs an entry in `COUNTED_AS` and a request that reaches it, like every limit. Tests fail without them. A name that is not in the list counts as `other`.

### The usual range

`HistoryChart(usual=True)` adds the lines "Usual, low" and "Usual, high". For each hour of the day in UTC, 8 of 10 days of 4 weeks are between them (`read_usual()`). The 4 weeks end before the last 3 hours, which the status judges (`SECURITY_SPIKE_HOURS`), so a spike does not raise its own limit. The status and the chart use the same range. An hour of the day has a range once 10 days have a sample of it. One extreme day does not move it.

A spike that comes back at the same hour every day does become usual: once 2 of 10 to 19 counted days have it, or 3 of 20 to 28. So the status warns on the first 2 or 3 days and then stops. The chart still shows the spike.

It is for a metric that is a total for each hour and has no labels. It shows only in the ranges of 24 hours and 7 days, where one step is one hour. When the range cannot be read, the chart shows without it. `view.usual_ranges` holds all of them, read once for each page.

## The Activity tab

The tab (#814) shows the review queues, the Audit Events, and what the system itself did. It names no person and no record (OD3), and opening it writes no Audit Event. The queues and the Audit Events come from samples. The system events read their own rows when the page opens, except for what comes from Audit Events.

| Part | Comes from | Seen by |
| --- | --- | --- |
| Each review queue: a row, and a line in two charts | Hourly samples of how many wait and how old the oldest is. Daily samples of how many were closed in 30 days, and the median time that took | The permission of the queue's admin list |
| Audit Events by group, by day, and by action | A count for each UTC day (`audit_events`, `audit_actions`) | `audit.view_auditevent` |
| Releases, engine versions, and replays | `ReleaseMarker` and `RatingReplay` | All staff |
| Bulk voids, and webhook endpoints that OPEN turned off | The same daily counts, so a day and a number without a time | `audit.view_auditevent` |

- **No queue is counted while the page is open.** The time of a report could tell who sent it (OD8), so the page shows samples only. A sample older than 2 hours, or a daily row older than yesterday, reads "unavailable", never zero. `thresholds.py` has both limits.
- **A report about the viewer stays hidden.** The admin lists of reports leave out those about the viewer, also for a superuser. A number would tell of such a report, and about when it came. So a report queue is not shown to somebody it may hold a report about: Organizer reports to a member of any Organizer, both Club queues to an admin of any Club, and Picture reports to a player with a profile picture. The row says why. The number, the lines in the charts, and the share of the status are gone. `own_ties()` reads the viewer's own ties only, never whether a report exists. When it fails, all four are hidden.
- **What "closed" means for a Moderator Question:** the Organizer answered it. A question that was never answered, because its request was closed, is in neither number.
- **The median needs 5 closed items** (`LEAST_CLOSED` in `thresholds.py`). With fewer, no median is stored. Nothing is counted by moderator.
- **An Audit Event is read by its action and its time only** (OD7). A day is counted once, one hour after it ended, because a row gets its time before its transaction commits. A day that was missed is counted later, up to 397 days back. So the first run after the deploy fills the whole history.
- **Five actions are in no count of this tab and in no group total:** `player.underage_remove`, `session.end`, `account.delete`, `social.signup`, and `organizer.name_remove`, which only an Account deletion or an under-13 removal writes. `LEFT_OUT` in `audit_groups.py` says why, and the page names them.
- **The change from the period before** compares two periods of the same length. The 13-month range has none, because nothing older is kept. The page says when a day of either period is not counted yet.
- **System events** are whole UTC days, of every kind, from 00:00 of the first day of the time range. The section names that day. Bulk voids and endpoints also need their day to be counted, so it says up to which day that is. From 00:00 to about 01:10 UTC yesterday is still missing.
- **The status** is a warning when a Moderator Question is overdue. Else it gives the number that waits in the queues this person may see. Moderator Questions are not in that sum: a question waits for the Organizer, and its request is in the sum already. It never says that a hidden queue could not be read.

To add an `AuditAction`: give it a group in `GROUPS`, or a reason in `LEFT_OUT`, in `audit_groups.py`. Read OD6 to OD8 of ADR 0165 first. An action that is written only during something left out, such as an Account deletion, is left out too. Then add its name to `reviewed_dashboard.py`. Tests fail without them. When an action moves to another group, the daily rows of the groups keep the old totals.

To add a review queue: add a `ReviewQueue` to `QUEUES` with the permission of its admin list, and name the chart its lines go in (`chart`). Each has room for six lines. Its admin list must take `?open=yes`. If that list hides rows from some viewers, name the tie in `hidden_by`. Then add its metrics to `reviewed_dashboard.py`, a way to make an item to `queue_records.py`, and a marked record to `make_marked_records()`. Never change the `slug` of a queue: it is part of the names of its metrics.

A metric with `finished=True` and a daily cadence counts whole UTC days, as the Audit Events do. The collector gets the start of a day. Its charts and sums end with the last day that is counted.

## The Ratings tab

The tab (#812) shows whether live updates and replays keep up. All ratings are demonstration ratings, and the tab says so. It shows no rating, no player, and no number in rating points: a sum of points under one parameter set says nothing beside one under another (OD9).

- **No page loads the engine snapshot (OD19).** The `take_samples` task loads it, at most once an hour, also when the last load failed. That one read gives the unrated matches, the age of the oldest one, and the size of the snapshot. The page shows the newest sample of the last 3 hours, and "not known" without one. The status of the tab comes from the check behind the public rating status, which reads no snapshot.
- **The unrated matches have no number while it would tell the total of counted matches,** which needs `matches.view_match` (OD26). That is so while matches wait and the snapshot under the loaded parameters has considered none, or any stored rating is still under other parameters. The chart then has a gap, and the page says that the matches wait and how old the oldest is. The age and the size are still stored. A recompute under the new parameters ends it. With no unrated match the number is 0.
- **The size of the snapshot is stored rounded up to 100 KB.** One match between new players adds about a kilobyte, so the exact size would tell how many players were rated for the first time (OD8, OD26). No snapshot and an empty one are 0. The page gives the hour of that read, because the time of the last change beside it is live.
- **The time from a match counting to its live rating update** is measured by the worker. Every process that queues `update_ratings_for_match`, the web or a worker, adds the time to the message. That is just after the match counted. The worker counts the wait in ranges when that run rated the match. A match that a replay rates is not in the chart. Its wait shows in "Age of the oldest change not in the ratings". A match that the engine refused is in neither, because the public rating status leaves it out. It shows in the two charts of the unrated matches. p50 and p95 are estimates (OD30), and a wait over the last range reads as the end of that range.
- **Provisional and settled ratings** are counted in singles and doubles only (OD6). A rating is settled when a replay has confirmed it and no live update has changed it since. The Totals tab shows the two together as "Rated players".
- **Matches the engine refused** are counted for each UTC day that is over, so the chart ends with yesterday. A self-reported match that a trusted submitter confirmed before both teams did is refused once by design (#647), so it counts there too.
- **The replays come from their rows** (OD12): the versions, the run times, and the reasons. A day is a UTC day. The shorter ranges show 7 days.
- **Replays by reason and size** needs `matches.view_match`, because a reason can be a dispute, and the size tells how many matches were counted (OD26). One replay can have several reasons, and counts under each. Replays from before #812 have no reason, and the page says how many there are. Everybody else on the staff sees the run times and the versions.
- **A new reason** of `ReplayReason` needs a place in `REASON_GROUPS`. A test fails until it has one.
- **Every chart of the tab marks a change of version:** a replay that ran under another engine, spec, config, parameter set, or config fingerprint than the replay before it. The label says what changed. The Activity tab lists the changes of the engine from the same query, `version_changes()`.
- **When to redesign rating updates (#703)** compares OPEN with the points at which that work starts: 5,000 players, 25,000 counted matches, live updates that take a second on average over 7 days, or late ratings. The numbers are in `thresholds.py`. The average includes quick runs that change nothing, such as a second delivery. Late ratings count only when the load of the updates can be the cause. So the row is "not known" while the last worker heartbeat is late or missing, and while the loaded parameters have no snapshot because their replay has not run. A replay that takes longer than the limit of the heartbeat (`HEARTBEAT_LATE_AFTER`, 15 minutes) makes it "not known" too. The row cannot always tell the cause. It can still say "reached" for a short time while the worker is down, after that until the worker has caught up, and while the replay under new parameters has not run but a live update has left a snapshot row. The totals of players and of counted matches each need their own permission. Without it the row is not read, and nothing says that it is missing. The memory of the worker is not measured here.

## The Matches tab

The tab (#813) shows where matches come from, what waits for somebody, and what results files and bulk voids did. It names no match, person, organizer, club, event, or application (OD3, OD6). Moderators review no single match (ADR 0034), so disputes and holds are never a warning.

| Part | Comes from | Seen by |
| --- | --- | --- |
| Open disputes, held matches, open void disputes, bulk voids, and the matches in each state | Hourly samples | `matches.view_match` |
| Matches recorded by day and hour | An hourly count, for the past 30 days | `matches.view_match` |
| Counted matches | One count a day, at the first sample of the UTC day | `matches.view_match` |
| Matches recorded, the time to confirm, unusual flags, and results files | A count for each UTC day | `matches.view_match` |
| How matches ended | The daily counts of the Audit Events (`audit_actions`) | `audit.view_auditevent` |

- **No match is counted while the page is open.** A sample older than 2 hours reads "unavailable", never zero.
- **An Account deletion moves no number of this tab,** because the matches, flags, results files, and bulk voids stay. So the numbers may be daily and hourly (OD8). `test_matches_and_deletions.py` checks it.
- **The source of a match** is the first that fits: a partner application sent it ("Partner apps"), it came in a results file ("Results files"), it belongs to an Event ("Organizers"), or a player entered it ("Players"). A match of a Club without an Event is under "Players". A correction keeps the sender of the match, but not its results file. So in the counted charts, a corrected match of a results file moves to "Organizers", and one of a partner application stays. A match that an Organizer restores or corrects after a disputed void counts as sent by that Organizer, so it is under "Organizers".
- **A match counts as recorded on the day OPEN stored it,** in whatever state it is now. A correction, or a match that restores a voided one, is not recorded again. It is the one that counts, so it is in "Counted matches".
- **"Counted matches by source" adds up to the total** of #812 (`counted_matches`). One query gives both, once a day, for that moment. So it has no history from before the deploy. If the total already has a row for the day of the deploy, the split starts on the next UTC day.
- **The time to confirm** runs from the recording until a player on each team has confirmed. It covers only the matches that wait for their players: the reports of players, and trial matches. The confirmations give the time, because an Audit Event is read by its action and its time only (OD7). A match is counted on the day of the second team's confirmation, also when it is held or disputed. A time over 30 days reads as 30 days. p50 and p95 need 5 matches (`LEAST_CONFIRMED`). With fewer, they would describe one match and its players.
- **The age of the oldest dispute** is that of the first dispute that its player did not withdraw, of a match that is disputed now. A match that was settled and then disputed again can look older than its dispute is.
- **Held matches** are those that an open flag keeps from counting (`holding_flag_q`), in any state but voided. A pair of matches that hold each other counts as two.
- **How matches ended** counts Audit Events, so one match can be in more than one part. A dispute stays under "Disputed" after it is withdrawn or settled. Its withdrawal (`match.dispute_withdraw`), how the Organizer or the application settled it (`dispute.outcome`), and a correction (`match.edit`) are not shown. So a match that was voided by settling its dispute is not under "Voided". A day is zero once the Audit Events of that day are counted, and a gap until then.
- **Results files** counts a file as received on the day of its upload, and as processed or failed on the day when that ended. The rows are counted in the database, and no report is read. A file that was voided or that expired keeps the rows it had recorded. The time to process covers processed files only.
- **Bulk voids** are late when they are unfinished after an hour (`BULK_VOID_LATE_AFTER`). That is the only warning of the tab. A late run may keep failing, but it can also be very large, or wait for another run of the same scope or for long replays. The time of the last progress cannot tell it, because `sweep-bulk-void-runs` moves that every 15 minutes.
- **Matches recorded by day and hour** starts empty after the first deploy: an hour is counted once it ended, and at most 6 hours are made up. The numbers for whole UTC days fill 397 days at the first run. The counted matches do not.

To add a source of matches: add it to `SOURCES` and to `_by_kind()` in `match_records.py`, and give it a title in `match_health.py`. To add a `FlagRule`, or an error code of a results file: add it to `FLAG_RULES` or `FILE_ERRORS`, and give an error code a title in `_ERROR_TITLES`. A code that is not in the list counts as "other". Then add the label to `reviewed_dashboard.py`. Tests compare the lists with the code. The labels are stored, so never rename one, and give changed ranges (`CONFIRM_BOUNDS`) a new metric.

## The Totals tab

The tab (#815) shows how many records there are and how that changed. Totals only: nothing says who came back or was active (OD4), and nothing is split by age, gender division, place, or Club (OD6). It has no status of its own, because a number of records is neither good nor bad. The page reads stored rows and counts nothing.

| Total | Counted | What it holds | Seen by |
| --- | --- | --- | --- |
| Accounts | Weekly | Every Account, also one that staff deactivated. Not the rows that stay of deleted ones (`is_deleted_account()`) | `accounts.view_user` |
| Players | Weekly | Every Player, also one whose Account was deleted but whose matches stay | `players.view_player` |
| Rated players | Daily | The provisional and the settled ratings together, in singles and in doubles. A Player with both ratings is in both | `players.view_player` |
| New Accounts, Account deletions | Weekly | The whole week before, from Monday to Sunday in UTC | `accounts.view_user` |
| Linked apps | Weekly | Each pair of an Account and an app once, from the Link Consents and the players' own platform links. An AI assistant counts while it holds a live token or code of the Account, whatever consent is stored. Not a link that an Organizer made, and not a platform's token or code that has no consent | `partners.view_partnerapplication` |
| Profile pictures | Weekly | Players with a picture | `players.view_player` |
| Organizers | Daily | Each in one state: closed, in trial, verified (its trial has ended), or unverified | `clubs.view_organizer` |
| Partner apps | Weekly | Each in one state. The first that fits counts: revoked, suspended, approved, requested, no open request. A rejected app is in the last | `partners.view_partnerapplication` |
| Clubs, Events, webhook endpoints | Daily | Every row, also a Club that was taken down and an endpoint that is off | The view permission of each |
| Pictures waiting to be deleted | Weekly | Stored pictures of players and of Clubs that OPEN has still to delete | `players.view_player` |
| Data exports waiting, and the age of the oldest | Hourly | Exports that are not built yet | `accounts.view_user` |

- **A total of this tab that an Account deletion moves, up or down, is weekly.** The difference between two daily numbers would show the day on which somebody left (OD8). A deletion also closes the open requests of the owner's apps, and queues the player's picture to be deleted. `test_totals_and_deletions.py` checks every number in `TOTALS` that is counted more often than weekly. Give its Account a record of each new kind. `test_rated_players_and_deletions.py` checks the rated players, which are daily.
- **The one exception is the data exports that wait.** They are hourly, because they are there to show a stuck build. A deletion moves them only while a build of that Account waits, and only `accounts.view_user` sees them.
- **Accounts and Players do not subtract.** An Account can be without a Player. And a deletion takes the Account out of the first number, but a Player with a match stays, without personal data, and so do the ratings. So that Player is still in "Players" and in "Rated players". The difference between the two numbers is not the number of Accounts without a Player.
- **Players and rated players are samples of the Ratings tab** (`players_total`, `provisional_ratings`, `settled_ratings`), and nothing is stored twice. The Ratings tab shows the provisional and the settled ratings apart, and this tab shows their sum. All staff may see the provisional ones there, but the sum needs `players.view_player`. A day that has only one of the two is a gap, never a part of the sum. A deletion moves neither daily number (`test_rated_players_and_deletions.py`).
- **New Accounts and deletions are those of the week before.** So a late run, another try, or a first run in the middle of a week counts whole weeks only. An Account that is deleted before the count is not a new one: who joined and left in one week is only in the deletions. The past before the first run is not filled in.
- **Deletions are one number.** It holds the removals by a moderator too, and nothing may split it or name them on the page. OD7 in ADR 0165 says why.
- **A row that is too old** reads "unavailable", never zero: a weekly one after 8 days, a daily one from before yesterday, and the data exports after 2 hours (`thresholds.py`).
- **Data export builds** come from the counts of the task `build_data_export` (see "The Tasks tab"), because no row says how a build went: a download or a new request deletes the export. The numbers are runs, not exports, and one export can have several. A run that finds nothing to build also ends without an error, and it lowers the average. That happens when the export is gone or built already, such as after two quick requests, or when its Account is not active. The average leaves out the wait for the worker.
- **The titles of the shared charts and the note name no total.** A person may see one line and not the others.

To add a total: define it with `_total()` in `collectors.py`, put it in `TOTALS`, and give it a collector of its own. Then add a fact and a line in `totals_tab.py`, an entry in `reviewed_dashboard.py`, an entry in `ALLOWED` in `test_totals_collectors.py`, and a marked record in `make_marked_records()`. Read OD3 to OD8 first.

## Counters

`config/counters.py` writes to Valkey for any process that wants to count (OD18). `write()` never raises. After a failure the process counts nothing for 30 seconds. A write that took more than 0.1 seconds still counts, and then starts the same pause, so a slow Valkey does not delay every task. Only a failure closes the connection. `read()` is for the pages and the sampler, and does raise.

How long a write may take depends on the process:

- **A process that runs tasks** waits at most 0.25 seconds in all. A helper thread does the writing.
- **A web process** does the same. A request waits for a write before its answer only when it calls an outside service, and then at most 0.25 seconds for each. If the thread that writes the requests is at work just then, the request first waits for that write: under 0.1 seconds, or else counting pauses and the request does not write. So it waits at most about 0.35 seconds in all. The counts of the requests themselves are written by a thread of their own, so no request waits for them. The refusals (#816) are written after the answer, by the thread of the request. So the player or partner does not wait, but the process does, with the same limits, before it takes the next request. Gunicorn does not load the app before it forks (`preload_app` is off), so the thread starts in each web worker and never in the process that forks them. Keep it so.
- **The worker's main process** passes `helper=False`. It starts new child processes with a fork, and a fork beside a thread can hang, so it has no helper. There the 0.25 seconds are the limit of each step on the socket, not of the whole write. It runs no task, so no task waits for it.

Each 5 minutes have one hash, `open-counters:worker:<start>`. A field is a word and a task's name from code, such as `failed:config.ping`. No field may hold an argument, a result, an error's text, a task id, or a host. A window without any field is a gap and not a zero (OD23). The main process adds to `ticks` every 30 seconds, so a quiet worker has a field too. For the hourly numbers any field will do, and an hour is a gap only when all its windows are. "How busy the worker is" divides by `ticks`, so a window without that field is a gap there.

A live rating update that rated its match also adds one to `rating_wait:<range>`, such as `rating_wait:to_5000ms`, in the same write as the end of its run. The ranges are `WAIT_BOUNDS` in `config/task_counters.py`. They are stored, so changed ranges need a new metric name.

The calls to outside services have a hash of their own, `open-counters:services:<start>`, with fields such as `email:success` and `email:to_200ms`. The tiles read two more hashes. `open-counters:service-state` is kept for 30 days after the last call. The password check has its own, `open-counters:password-check-state`, which expires 30 days after the day of the last check. In a shared hash, or with a time to live that starts again at each check, Valkey would show when somebody set a password. No call is normal for a service, so an hour without one is zero when the worker's hash shows that OPEN was counting, and a gap when it does not. An hour in which only the web failed to count therefore reads as zero, not as a gap.

What became of emails and pushes has the hash `open-counters:delivery:<start>`, with fields such as `email:sent`, `email_wait:to_5000ms`, and `push:expired`. The emails by group have a hash for each UTC day, `open-counters:email-groups:<start>`, with fields such as `account:sent`. It expires at a time that the day alone decides, so it never shows when the last email went. The email sweep adds to `ticks` in both, every 15 minutes. An hour without an email or a push is zero when it has any key of its own, and a gap when it has none. The worker's own key does not tell it, because the worker had one before it counted emails.

The alerts for the email provider's limits (#955, `apps/emails/provider_limits.py`) have two more hashes. No page shows them.

- `open-counters:email-limits:<year>-<month>`, for each UTC month. `sent` counts the emails that the provider accepted. `warned:<limit>` and `reached:<limit>`, such as `warned:3000`, are the claims of the month's two alerts. It expires 45 days after the start of the month.
- `open-counters:email-limits:<date>`, for each UTC day with a refused email. `refused` is the claim of that day's alert. It expires 3 days after the start of the day.

A claim holds a random name of the process that made it, so only that process sends the alert. The name says nothing about the host or the task. Both expire at a time that no write moves.

The requests have the hash `open-counters:web:<start>`, with fields such as `result:app:2xx`, `time:partner:to_50ms`, `errors:get_player`, and `partner:throttled`. The thread of each process adds `looks` once a second, `busy` and `on:<second>` while a request is handled, and `up:<second>` every 30 seconds. A window without `looks` is a gap for the numbers of 5 minutes. A process keeps at most 4 windows in memory, and writes them every 10 seconds and when it ends.

What the counting of a request costs, measured in a loop: 2 to 6 microseconds. Under gunicorn with two workers, an address that is not found took 2.73 ms at p50 with it and 2.61 ms without it, and a health check 0.85 and 0.84 ms. With Valkey hanging or stopped the times did not change.

What one write costs a web process, measured under gunicorn with two workers and Valkey on the same computer (#820). In production the network adds one round trip:

| Valkey | p50 | p95 | Highest |
| --- | --- | --- | --- |
| Answers, one write for each request (1,000 requests) | 0.10 ms | 0.57 ms | 1.2 ms |
| Answers, 100 writes in each request (4,000 writes) | 0.08 ms | 0.09 ms | 1.0 ms |
| Hangs | 0.007 ms | | 250.3 ms, once for each process in 30 seconds |
| Refuses connections | 0.007 ms | | 1.1 ms, once for each process in 30 seconds |

Between the failures a process counts nothing, and a write takes a few microseconds. A web worker with the thread stops within a second.

What OPEN refused has one hash for each hour, see "The Security tab". Its mark is its own (OD23): `ticks` from the readiness check there, `looks` from the thread here. So one of the two can have a gap where the other has none.

A metric that comes from counters has `finished=True`. Its numbers are complete only when the 5 minutes or the hour is over, so the sampler asks for each finished step without a row, and gives the collector the start of that step (OD22). It asks only for steps that began in the last 6 hours. The counters of an older one may have partly expired, so it stays a gap. The emails by group are the exception. They are daily, so every kept day without a row is asked for, and their key lives until 3 days after the day.

## The Release tab

The tab (#817) shows what runs: the commit of the web and of the worker, the versions, and which settings are on. All staff see it.

- **The running release** is `SENTRY_RELEASE`, the commit that the image was built from. The web's comes from the process that answers. The worker's is the last one it reported.
- **A marker** (`operations.ReleaseMarker`) is stored when a process reports another release than the last one of its kind. The web reports at the first readiness check that passes, and the worker each time before it takes samples. So a restart adds nothing, and a rollback adds a marker. Markers are kept 397 days, and the newest of each kind always stays.
- **A process compares again every 4 minutes.** Its first comparison stores a change at once. A later one replaces another release's marker only when that is at least 15 minutes old, or stores one when there is none. So the old and new processes of a deploy do not take turns, and the marker of an abandoned deploy corrects itself within about 20 minutes. Two releases that run side by side for longer add a marker each time. A release that is deployed again soon after it was abandoned may get no second marker.
- **A report never waits for another one.** A process that finds another one storing, or whose report failed, tries again after 30 seconds. That try does not count as a comparison. Each query has half a second, because the readiness check waits for the report. ADR 0088 says what no timeout bounds.
- **A value of another shape** than a commit or a version is never stored or shown. The tab then says that a release is set, but is not a commit or a version.
- **The migrations and the version of Valkey** are read on a page load only (`kept_check()`). The first loads every migration file.
- **The status page check** is the time that the alert keeps in the cache (`config/status_page_alert.py`). The page asks nobody. The task renews the time every 15 minutes, so the page warns only after 90 minutes (`status_check_delay()`), later than the alert. With the alert on and no known time, it warns too.

To show another setting, add it to `SWITCHES` (on or off) or `SERVICES` (set or not set) in `release_tab.py`, with a function that returns a bool. Never show a value: a setting can hold a key or an address. A setting that is not in a list does not appear. The tests in `test_release_tab.py` name every entry, and every setting that may hold a secret, so a new one of either fails there until you add it.

### Show releases on a chart

Every `HistoryChart` shows the releases of its range by itself, as a line with a label such as "Release 1a2b3c4". For any other chart with a time axis, pass them as its `markers`:

```python
from apps.operations.releases import page_markers, release_markers

TimeChart(..., markers=page_markers(view))  # on a page: read once, never fails
TimeChart(..., markers=release_markers(since))  # anywhere else
```

They are the releases of the web only. One deploy moves the worker too, and two lines for it would lie on each other. The chart leaves out what is outside its times. The 13 month range ends yesterday, so a release of today shows there from tomorrow. A chart of a metric with `finished=True` ends with its last finished step, so a release shows there after the next one is stored: some minutes for "How busy the worker is" and most charts of the Requests tab, up to a little over an hour for "Task runs by how they ended", the charts of the Services tab, the hourly ones of the Requests tab (sign-in, server errors, 429 answers, and restarts), the wait for a live rating update on the Ratings tab, and the charts of the Delivery tab that count emails, pushes, webhook tries, and lost events, and up to about 25 hours for "Audit Events by group", "Emails sent each day by group", "Matches the engine refused in a live update", and most charts of the Matches tab, which get a day after it ended.

## The Data stores tab

The tab (#809) shows how full Postgres and Valkey are, and how well they work. `config/data_stores.py` reads the numbers, for the page and for the samples.

- **What may be read.** Counts, times, sizes, and the names of OPEN's own tables and indexes. Sessions are counted in SQL. Never select the text of a query, a user, an application name, or an address. From Valkey's `INFO`, only the fields of `ValkeyInfo` are kept, because the answer also holds hosts and paths.
- **Locks.** No read takes more than an `ACCESS SHARE` lock. The sizes of the tables wait at most 0.2 seconds for a migration, and then show "unavailable".
- **Another database user.** Postgres tells OPEN that such a session exists, but not its state or its transaction. The page counts these apart, and the chart puts them in `other`. The longest open transaction and its warning cover the sessions of OPEN's own user only.
- **Refused reads.** Each part reads alone, so one that production refuses is "unavailable" alone. Never widen a grant for this tab.
- **Rates.** Valkey counts since it started, and Postgres since its statistics were last reset, as after a crash. The sampler keeps the last numbers in the cache, and stores the difference to those of exactly the 5 minutes before. It stores a gap when that sample is missing, when a number went down, when Postgres reset its statistics, or when Valkey's uptime grew over 30 seconds less than the time that passed. A run starts between minute 3 and 5, so a total covers about 5 minutes, not exactly 5.
- **The estimate of the growth** is the straight line that fits the sizes of the last 30 days best. It needs samples on 14 different days, whatever the range of the page.
- **Limits.** Postgres cannot tell the size of its disk, so `OPERATIONS_POSTGRES_DISK_GIB` gives it. `OPERATIONS_VALKEY_MEMORY_GIB` is used only when Valkey gives no limit itself. Without a limit, the page shows the size alone and judges nothing.
- **Live only.** Locks waited on, rows waiting for cleanup, sizes of tables, and Valkey's clients and uptime have no chart. Keep the rows waiting for cleanup out of the samples: each sign-in leaves one (OD32).

The connections chart has 6 lines, the most that a chart may have.

## Who sees what

Each part has a `seen_by`: `ALL_STAFF`, `SUPERUSERS`, or a permission such as `matches.view_match`. Use the permission that guards the admin list the records are in. A part a person may not see is left out, and its check does not run for them. A tab with no visible part has no link and no tile, and its address answers 403.

A judge must also respect this. It uses `view.may_see()` before it counts anything that is not for all staff, because its sentence is on the overview.

## The privacy test

`apps/operations/tests/test_dashboard_privacy.py` (#818) makes records with marked, made-up personal data. Then it runs every collector. A superuser, a moderator, and other staff each open every tab they may, in every range. An Account that is not staff must get a 404. The test looks for that data in the stored samples, the cache, the logs, and the pages. It reads the tabs and collectors from the code, so a new one is tested without more work.

A person has to look at three things, so they are listed with a reason in `apps/operations/tests/reviewed_dashboard.py`:

- **Every metric,** with its labels and who may see it.
- **Every chart for all staff whose metric they may not see.** The reason says why its lines do not tell the numbers.
- **Every fact and section for all staff.** If your part should need a permission, set its `seen_by` and add nothing to the list. A tab that forgot its permission fails here.

Read OD1 to OD10, OD26, and OD32 in ADR 0165 before you add an entry.

When the test fails, it names the place and what it found:

| Message | What to do |
| --- | --- |
| "holds" or a page name, with a kind such as "an OPEN Code" or "a row id" | Take the value out of the sample, cache, log line, or page. Never loosen the search |
| "is not reviewed", "other labels", "seen by others" | Check the rules, then add or change the entry with its reason |
| "is reviewed but" | The metric or part is gone or needs a permission now. Remove the entry |
| "answers", "shows", or "hides" | Somebody gets a page or part they should not, or does not get theirs. Fix the code |
| "loads" or "the policy" | Serve the file from OPEN's own static files, and leave the Content Security Policy as it is. Remove a meta refresh: `dashboard.js` refreshes the page |
| "not tested" | A collector or check failed, or stored nothing, so the test proved nothing about it. Fix it, or add the made-up record it needs to `make_marked_records()` in `dashboard_privacy.py` |

The test also runs made-up tasks through the real signals, with marked arguments, errors, results, task ids, and host names (`run_marked_tasks()`). It looks at every write of the counters, those of the main process too. `run_marked_calls()` does the same for the calls to outside services, through the code that makes them, `run_marked_deliveries()` for each end of an email and a push, through the real tasks, and `run_marked_refusals()` for one refusal of each kind, through the real views. `run_marked_requests()` sends marked requests through the middleware that counts them.

A new kind of record that a panel counts needs a marked one in `make_marked_records()`. The test cannot see that a judge used a guarded count without `view.may_see()`: write a test for that in `test_tabs.py`.

## Addresses

Each tab has its own address, `operations/<tab>/`, with `?range=` for the time range. All of it works without JavaScript. The server sends the whole page, or only the panel (`fragment.html`) when HTMX asks for it.

## The refresh

`dashboard.js` asks for the panel again 60 seconds after the last answer.

- It uses `OpenCharts.refresh()`, so an open table, the scroll position, the focus, and a hover value stay.
- It waits while the browser tab is hidden, while it is paused, and while a link is loading. After more than a minute hidden, it refreshes at once.
- It sends the header `X-Operations-Refresh`. A request with it never makes the admin session longer, and never counts as activity.
- It never waits longer than 60 seconds, also when the clock of the computer is set back.
- After a server error or no answer it says so, and tries again a minute later.
- When the admin session has ended, the server answers a refresh with 403, never with a redirect to the login page. The browser would follow the redirect with the same header, and the login page counts as activity. A link still leads to the login page.
- After a 401, 403, or 404, or any other answer without the panel, it stops, says so, and shows a link to the page.

A tab, range, or tile link swaps the panel. If the answer is not the panel, the link opens as a normal page.

## HTMX

There is one pinned copy, served from our own static files and never from a CDN. Only the Operations pages load it.

| | |
| --- | --- |
| File | `apps/operations/static/operations/vendor/htmx/htmx-2.0.11.min.js` |
| Version | 2.0.11 |
| License | Zero-Clause BSD (0BSD), in `LICENSE` beside the file |
| Source | npm package `htmx.org`, file `dist/htmx.min.js` |
| Package integrity | `sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==` |
| sha256 of the npm file | `d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717` |

Our file is the npm file with a line break added at its end, which the `end-of-file-fixer` hook asks for. `test_vendored_htmx.py` checks the rest.

The settings are in the `htmx-config` meta tag in `page.html`:

- `allowEval` and `includeIndicatorStyles` are off. The Content Security Policy refuses both. For the same reason, use no `hx-on`, no `js:` value, and no filter in square brackets.
- `historyCacheSize` is 0 and `refreshOnHistoryMiss` is on. The browser keeps no copy of a staff page, and Back loads the page from the server. HTMX still stores the current address in `sessionStorage`.
- `attributesToSettle` is only `class`. Otherwise HTMX copies the inline style of the old chart to the new one, and the policy refuses it.
- `scrollIntoViewOnBoost` is off, so the page does not jump when a tab changes.
- `timeout` is 30 seconds.

`hx-boost` is on the tabs, the ranges, and the tiles only. Put it on nothing wider: a "Review" link or an outside link has to open as a page. After a refresh, `dashboard.js` calls `htmx.process()`, because HTMX does not see the links that a refresh adds or changes (`docs/charts.md`, "Refresh and swap").

pip-audit does not cover this file. Look at the [HTMX advisories](https://github.com/bigskysoftware/htmx/security/advisories) by hand before each release that changes the dashboard, and when an advisory is announced.

To upgrade:

1. Download the new package with `npm pack htmx.org@<version>` in an empty directory. Check that the sha512 of the file is the `dist.integrity` that `npm view htmx.org@<version>` shows.
2. Copy `dist/htmx.min.js` and `LICENSE`. Delete the old file.
3. Change the name in `page.html`, the version and hashes in `test_vendored_htmx.py`, the table above, and the Stack line in `CLAUDE.md`.
4. Read the release notes for changes to `htmx.ajax()`, `hx-boost`, `hx-sync`, history, and the settings above.
5. Open the page in a real browser with `CSP_REPORT_ONLY=false`. Check each tab and range, a refresh with an open table, Back, and a link after the session has ended. The console must show no policy violation.
