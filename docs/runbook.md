# Runbook

## When something breaks

Start with what players see, then narrow down. Each step below says where to look and what it tells you.

### 1. Is the API up?

- `GET https://api.openpb.org/api/v1/health/live` answers `{"status": "ok"}` while the web process serves requests. It checks nothing else.
- `GET https://api.openpb.org/api/v1/health/ready` answers 200 with `{"status": "ok"}` when the database and the cache both work, and 503 with `{"status": "unavailable"}` when either fails. The body never names the check. To find it, search the runtime logs for `Readiness check`: each line names the failed check (`database` or `cache`) and the exception class only.

App Platform uses the same two checks on the `web` component (`.do/production.yaml`). A failing readiness check stops traffic to that container. A failing liveness check restarts it.

The public status page, [status.openpb.org](https://status.openpb.org) (ADR 0112), shows each public component as up, degraded, or down from checks GitHub Actions runs about every 5 minutes, outside DigitalOcean, so it loads while OPEN is down. Its source, incident issues, and how to post an incident or a maintenance notice are in [openpickleball/status](https://github.com/openpickleball/status) (`docs/operations.md`). Post an incident there when players are affected, in plain words, with no hostnames, versions, or error details. The page does not show when it last checked. If it seems to miss an outage, look at the [Uptime CI runs](https://github.com/openpickleball/status/actions/workflows/uptime.yml) in the status repository. GitHub starts some runs late, so one gap can reach 50 minutes. If no run has succeeded for more than an hour, the check timer may have stopped: see [The status page checks stopped](#the-status-page-checks-stopped). Rating updates, Email, or Webhooks degraded (`/api/v1/status/ratings`, `/status/email`, `/status/webhooks` answer `delayed`) usually means the worker stopped or is held by a long task, or beat stopped: start at step 2 for the `worker` and `beat` components, then Sentry Crons (a stopped worker or beat) and Sentry's issues (one job that is late or failing). For Webhooks, also see "Webhook events arrive late" below.

### 2. App Platform: insights and runtime logs

- In the App Platform console, open the app `open-backend-production`. The Insights tab shows CPU, memory, and restarts for each component (`web`, `worker`, `beat`). A component that restarts again and again, or sits at its memory limit, is the first suspect.
- The Activity tab shows deploys. A problem that started with a deploy points at that change. A failed `migrate` job stops a deploy before it goes live.
- Runtime logs are on the Runtime Logs tab, or from the command line: `doctl apps logs <app-id> web --type run` (use `worker` or `beat` for those components, and `--follow` to keep reading).

Every log line is one JSON object (ADR 0076) with `time` (UTC), `level`, `logger`, and `message`, and, when they apply, `request_id`, `task_name`, `task_id`, `queue`, `status_code`, `exc_type`, and `stack`. An error line gives the exception's class and its frames, not the exception's text. Where an exception is passed into a message as an argument (Celery's task failure lines, for example), the message names its class instead. Any other text a library puts in a message is only scrubbed. Logs hold no emails, tokens, or request bodies, and the private admin path is written `/[admin]`. Only OPEN's own code, Celery, and Django log at INFO; other libraries log warnings and errors only. Celery's startup banner is the one plain text block.

To follow one request: every API response carries an `X-Request-ID` header. Ask the person who hit the problem for it (browser developer tools, Network tab, the response headers), then search for it:

```bash
doctl apps logs <app-id> web --type run | grep '"request_id": "<the id>"'
```

When the runtime logs are gone, search Sentry's logs for the same ID (step 3), if they are on.

To follow one task, search the worker logs for its `task_id` the same way. To find failures, search for `"level": "ERROR"` or for an `exc_type`.

### 3. Sentry

Where `SENTRY_DSN` is set (#65), Sentry holds the errors from `web` and the worker.

- Issues: each unhandled error, grouped, with its stack trace and the request's method and path (scrubbed, see `config/sentry.py`). An issue does not show the request ID, so match an issue to log lines by its time and path. Both write the admin's path as `/[admin]`.
- Logs: once `SENTRY_ENABLE_LOGS` is on, Explore, Logs holds a copy of the app's log lines, which outlives a deployment (ADR 0183). It is off until the pilot opens. Search for `request_id:<the id>`, `task_id:<the id>`, `task_name:<the name>`, or `exc_type:<the class>`. A log has the same message as the runtime line, but not its `stack` field. Only lines logged inside a task have its name and id. The worker's "received" line and beat's "Sending due task" line do not, so search their text. See [Turn on Sentry logs](#turn-on-sentry-logs) for what these logs leave out.
- Email limits: an issue whose text starts with "Email:" and that has the tag `limit_alert` says that the email provider's limit is near or used up. See [Email limit alerts](#email-limit-alerts).
- Crons: one monitor, `worker-heartbeat`, which runs every 5 minutes (ADR 0169). A missed or failed check-in means that beat is down, or that no worker ran the task. A stopped beat shows as a missed check-in within about 5 minutes. A stopped worker leaves the check-in in progress until the monitor's maximum runtime (30 minutes by default), so the Operations page's "late" (step 4, after 15 minutes) is the quicker sign for a worker. One long task (a rating replay, for example) that holds the one worker can also delay a check-in or drop it. That is harmless if it ends with the long task. No other beat entry has a monitor: Sentry's free plan includes one. A single job that is late or keeps failing is an issue instead: see [A scheduled job is late or failing](#a-scheduled-job-is-late-or-failing).

  `take-operations-samples` (every 5 minutes) and `roll-up-operations-samples` (daily at 00:27 UTC) store the operations history (ADR 0165). An error in either task is a Sentry issue, "Operations samples task failed". One metric that fails is only a warning in the worker's log, "Operations collector for ... failed", and leaves a gap in that metric. The charts on the Operations pages (step 4) break their lines at these gaps. If the queue, email, and heartbeat charts have a gap at once, the worker was busy or stopped, or beat was down. The charts that come from the worker's counters are filled in afterwards, for up to 6 hours. In the 24-hour range, "How busy the worker is" keeps a gap for the time that the worker itself was stopped. "Task runs by how they ended" has a gap only for an hour in which the worker was stopped the whole time. A missed daily run needs no repair, though it is reported as late: the next one catches up, no sample is deleted before then, and the 13-month range uses the samples of the missed days until then.

### 4. The staff Operations page

At `<ADMIN_URL>operations/` (staff with a method that opens the admin: an authenticator app or a passkey, or only a passkey while `ADMIN_REQUIRE_PASSKEY` is on; #141, #806, ADR 0165). It reads only. The overview has a tile for each area: OK, Warning, Problem, Unavailable, Off, or No recent calls, with the reason in one line and a link to the area's tab. A warning, a problem, or "Unavailable" on a tab links to the section of this runbook that helps, when `OPERATIONS_RUNBOOK_URL` is set. "Off" and "No recent calls" have no link. The page refreshes every 60 seconds, unless it is paused or hidden, until the admin session ends.

- **Requests:** how many requests the web handles, how many end in a server error, how fast each area answers, and how full the web processes are (#808). The status looks at about the past 15 minutes: the last three whole 5 minutes and the one that is going on. See [The web server is slow, failing, or full](#the-web-server-is-slow-failing-or-full).
  - The totals leave out the sign-in area, and say so. For that area the page shows only its server errors and how fast it answers.
  - p50 and p95 are estimates. "At most" means the end of the range that the time falls in.
  - "Most requests at once" needs two numbers to read it: when it equals the number of web processes, all were in use in that second. During a deploy, the old and the new processes both count.
  - "Refused partner requests" adds up all partners. To find out which one, look at the partner's own report, not here. Refused tokens and clients are left out, and requests without a token too.
- **Tasks:** the last worker heartbeat, each scheduled task, the workers, the tasks waiting in each queue and whether a worker reads it, what runs now, and how the runs of each task ended (more below). "late" means no worker has run the heartbeat for over 15 minutes: the worker or beat is down, or the `default` queue is stuck. "none yet" after a deploy is normal for up to 5 minutes, and also follows a cache clear. The tile also warns when many tasks wait in one queue (`apps/operations/thresholds.py`). Whether a worker reads a queue is checked when the page is loaded, not on a refresh, and the page shows the time of the check.
  - **Scheduled tasks** has a row for each entry of the schedule, with those that need a look first. "Late" and "Failing" follow the rules of the alert, see [A scheduled job is late or failing](#a-scheduled-job-is-late-or-failing). "Never ran" is normal for a new entry, after the first deploy, and after a cache clear, until the entry's first run that succeeds. A later deploy does not cause it, because the times are kept for 30 days.
  - **Running now** shows how long each run has lasted. A rating replay may take 30 minutes. "Never finished" means that its process was killed, for example by a deploy or for lack of memory, or was stopped at its time limit. The section also lists the latest such run of each task in the last 7 days, with the time when it was lost. "Task runs" shows how many there were.
  - **Task runs** and **Failures by task and day** count every run, not only the scheduled ones. They show no error text: look for the task's name in Sentry or in the worker's log.
- **Data stores:** how full Postgres and Valkey are, and how well they work (#809). If Postgres is down, the admin does not open at all. A warning starts at 80% and a problem at 90%, for the disk, the connections, and the memory of Valkey. See [A data store is filling up](#a-data-store-is-filling-up).
  - **Disk** shows the size of OPEN's database, and an estimate of when the disk is full. The estimate needs 14 days of samples. DigitalOcean shows a higher number, because the disk also holds the write-ahead log and other files. "The size of the disk is not set" means that `OPERATIONS_POSTGRES_DISK_GIB` is empty.
  - **Connections by state** counts the connections of another database user apart, because Postgres does not tell OPEN what they do.
  - **Longest open transaction**, its chart, and the warning after one hour cover OPEN's own connections only. A transaction of another database user, such as the migrate job, a backup, or a person who connects to the cluster directly, never shows there. The row says so while such a user is connected.
  - **Last cleanup of each table** is only for staff who may view Accounts. "never" can also mean that Postgres lost its statistics, for example when it moved to another server.
  - The charts for transactions, deadlocks, hit rates, commands, and removed keys need two samples in a row. So they have a gap after a missed sample, a cache clear, a restart of Valkey, or a reset of Postgres's statistics, though no metric failed. A hit rate also has a gap for 5 minutes without any read. If the cache failed, the worker's log says "The last postgres counters failed" or "The last valkey counters failed". When Valkey fails during a run, its own charts fail before that, with "Operations collector for ... failed". While Valkey stays down, the worker gets no tasks, so no sample is taken and neither line appears.
- **Release:** the commit that the web and the worker run, and when each first reported it. Also the migrations that are not applied, the versions, which switches are on, which optional services are set, and the last successful check of the status page. See [A release is not complete](#a-release-is-not-complete). It never shows the value of a setting. The migrations and the version of Valkey are read when the page is loaded, not on a refresh. "Not checked" means that `STATUS_CHECKS_ALERT_ENABLED` is off, so OPEN does not ask.
- **Delivery:** whether emails and webhook events are on time, by the same rule as the public status page, the emails waiting, and how much of today's email budget is used. It also shows what became of emails, pushes, and webhook tries, how fast partners' receivers answer, and how many endpoints rest or fail. Staff who may view webhook endpoints also see how many are on and how many OPEN turned off. It never says whose.
- **Services:** whether the services OPEN does not run answer: Resend, DigitalOcean Spaces, the breached password check, push, and GitHub. OPEN never calls a service to test it, so the tab knows only what the last real calls did. "Off" means that the settings turn it off. For email it also means that a provider other than Resend is set. "No recent calls" means that OPEN recorded no call for a day (7 days for the password check), so nobody knows if it works. It also follows a cache clear, and calls made while counting was paused are missing. See [An outside service is failing](#an-outside-service-is-failing).
- **Security:** how many sign-ins, two-factor codes, requests over a limit, partner tokens, token exchanges, API tokens of AI assistants, outbound requests, and admin visits OPEN refused, by the hour and by reason. Also the staff Accounts with and without two-factor, and without a passkey ("Staff without a passkey", whatever `ADMIN_REQUIRE_PASSKEY` says), when the oldest partner secret that is being replaced ends, and when Valkey's certificate does. Only superusers see this tab. It never shows who caused a refusal, and OPEN does not store it. The certificate is read when the page is loaded, not on a refresh. "No recent calls" on this tile means that no count is stored for the last 3 hours. See [Sign-in failures or refused requests spike](#sign-in-failures-or-refused-requests-spike).
- **Ratings:** the latest rating change, how many matches are not rated yet and how old the oldest one is (read once an hour, and without a number while they wait for a replay under new parameters), the size of the engine snapshot, the replay requests that wait, the provisional ratings in singles and in doubles, and the last percentile refresh. Charts show how long matches wait for their rating, and mark each change of the engine or its parameters. The ten most recent replays show their versions and run times. Staff who may view matches also see why the replays ran and how many matches they read. The last table compares OPEN with the points at which the rating updates need a redesign (#703).
- **Matches:** the open disputes, the held matches, the disputes of a void, and the bulk voids that are not finished, each counted once an hour. Also where matches come from, how long players take to confirm them, what the results files did, and how matches ended. Only for staff who may view matches. "How matches ended" needs the permission for the audit log instead.
  - Disputes and holds are never a problem here: the players and the Organizer settle them. "Review" opens the list of both.
  - **"Bulk voids unfinished after an hour"** makes the tab a warning. The run may keep failing, or it may only be slow. See [A bulk void stopped partway](#a-bulk-void-stopped-partway).
  - **"The matches have no recent count"** means that no sample was stored in the last 2 hours. Look for "Operations collector for ... failed" in the worker's log.
- **Activity:** the review queues, the Audit Events, and what the system itself did (#814).
  - **Review queues** has a row for each queue: how many wait, for how long the oldest has, and how long closed items took. Each is only for staff who may open that list. "Review" opens it. What waits is counted at the start of each hour, so an item that you just closed may still count. What was closed, and the median, are counted once a day. "Closed" means answered for a Moderator Question. "Waiting for review" at the top adds up the queues without the questions, because a request with an open question is in it already. An overdue Moderator Question makes the tab a warning: the next daily run closes its request. For app reviews see [An app review is open](#an-app-review-is-open).
  - **"Not shown, because ..."** means that the queue may hold a report about you: you are a member of an Organizer, an admin of a Club, or have a profile picture. The list leaves out such a report, so the page does not count it for you either, also for a superuser. "Review" still opens the list. "OPEN could not check" means that this read failed.
  - **"How many wait is unavailable"**, or "No recent count", means that no sample was stored in the last 2 hours. **"How many were closed is unavailable"** means that no number was stored today or yesterday. Look for "Operations collector for ... failed" in the worker's log. After a first deploy it goes away within about 5 minutes.
  - **Audit Events** are counted for whole days in UTC, one hour after a day ended. Only staff who may view the audit log see them. Five kinds are never counted there, and the page names them.
  - **System events** lists releases, new engine versions, and replays for all staff. Bulk voids and webhook endpoints that OPEN turned off also need the permission for the audit log. They show a day without a time, about an hour after that day ended. The section names its first day, and the last day that is counted.
- **Totals:** how many Accounts, Players, rated players, Organizers, Clubs, Events, partner apps, linked apps, webhook endpoints, and profile pictures there are, and how many pictures wait to be deleted and data exports wait to be built (#815). Each is only for staff who may view those records. The tab gives no warnings.
  - Accounts, Players, partner apps, linked apps, profile pictures, and pictures waiting to be deleted are counted once a week, soon after Monday 00:00 UTC, or later when the worker was down. New Accounts and deletions are those of the whole week before. The others are counted once a day, and the waiting data exports each hour.
  - **"unavailable"** means that no number was stored lately. Look for "Operations collector for ... failed" in the worker's log. After a first deploy it goes away within about 5 minutes. For "Data export builds" it means that the worker counted no run in the time range, and it can take a little over an hour.
  - **A data export that waits for long:** look at `build_data_export` and the workers on the Tasks tab.

"Unavailable" means a check failed. The reason is in the web logs as `Operations check <name> failed: <exception class>`.

A warning that the last sample is old, or that none is stored, means that `take-operations-samples` has stored nothing for about 15 minutes. The worker is stopped or busy with a long task, or beat is down: look at the heartbeat on the Tasks tab. If the heartbeat is recent and the warning stays for more than 10 minutes, look for the Sentry issue "Operations samples task failed" (step 3). Without one, the worker is behind: look at the Queues table. After a first deploy it goes away within about 5 minutes. Until then the charts end early, and the Tasks tile does not know the queue lengths. A gap in only one chart is a metric that failed (step 3), except in the charts of rates on the Data stores tab: see "Data stores" above. A response time chart on the Services tab also has a gap for each step without calls. A gap in "How busy the worker is" or in "Task runs by how they ended" can also mean that the worker could not write its counters. Search the worker's log for "The counters were not written" and "The counters were slow": Valkey failed or answered slowly, and that process counted nothing for 30 seconds. The web log can have the same lines, because web processes count the calls to outside services. A gap in "How busy the web processes are" means the same for the web. "A task was not counted" is an error in OPEN's own code. The tasks themselves ran as usual.

The page is down when OPEN is down. The status page, the App Platform alerts, and Sentry stay the first alarm.

### 5. Alerts

App Platform alerts (`.do/production.yaml`, ADR 0088):

- `DEPLOYMENT_FAILED`: a deploy did not go live. Read the deploy's logs on the Activity tab, then see [Roll back a deploy](#roll-back-a-deploy).
- `DOMAIN_FAILED`: `api.openpb.org` or `app.openpb.org` failed its DNS or certificate check. Check the app's Settings, Domains, and the CNAME at the DNS provider ([Domains](deployment.md#domains)).
- `CPU_UTILIZATION` or `MEM_UTILIZATION` above 80% for five minutes on `web`, `worker`, or `beat`: check that component's Insights and runtime logs (step 2). Memory that climbs and stays high is the usual cause of a restart.
- `RESTART_COUNT` above 0.5 in five minutes (at least one restart): the component restarted. On `web` that can be a failed liveness check. On any component it can be an out-of-memory kill. Repeated restarts mean a loop.

The alerts go to the destinations the owner set with doctl ([After the app exists](deployment.md#after-the-app-exists)). DigitalOcean documents that an alert with no destinations emails the team's default address; this is unchecked here, so the owner sets destinations. Each email must belong to a DigitalOcean team member with access to the app. `doctl apps list-alerts <app-id> --format ID,Spec.Rule,ComponentName,Emails,SlackWebhooks` shows each alert's destinations. That shows the setting, not delivery: the first real alert confirms delivery, and until one arrives treat delivery as unconfirmed. Run it again after any spec update: whether an update keeps the destinations is unchecked. The alerts do not cover stopped scheduled work: Sentry reports it. Keep the alert on the `worker-heartbeat` cron monitor and the one for new issues, and check the Operations page after each deploy.

Database alerts are DigitalOcean Insights alert rules, not part of the app spec, so they are not in the repository. They were created on 2026-12-08. Each rule sends to one email notification channel, `open-maintainers-email`, which holds the same maintainer address as the app alerts. The address is set only in DigitalOcean, never in the repository.

| Rule | Cluster | Metric |
| --- | --- | --- |
| `open-production-pg CPU above 80%` | `open-production-pg` | `do.databases.cpu_utilization` |
| `open-production-pg memory above 80%` | `open-production-pg` | `do.databases.memory_utilization` |
| `open-production-pg disk above 80%` | `open-production-pg` | `do.databases.disk_utilization` |
| `open-production-valkey memory above 80%` | `open-production-valkey` | `do.databases.memory_utilization` |

Every rule has the same settings: a metric threshold, critical at 80, operator `GREATER_THAN`, an evaluation window of 5 minutes (like the app alerts), re-alert every 1 hour, notify on critical, the `open-maintainers-email` channel, and status active. The metric values are percent (0 to 100). Each rule is scoped to its cluster by the resource URN `do:dbaas:<cluster-id>`.

- CPU or memory high on `open-production-pg`: check Insights for a busy component (step 2) and slow requests in Sentry. The pool queues requests when every connection is busy.
- Disk high on `open-production-pg`: the database is filling up. Add storage to the cluster in the console before it fills. See [A data store is filling up](#a-data-store-is-filling-up).
- Memory high on `open-production-valkey`: Valkey holds the cache and the Celery queues. Check the Operations page's queue lengths (step 4): a stopped worker lets the queues grow. See [A data store is filling up](#a-data-store-is-filling-up).

A cluster created again (after a restore into a new cluster, for example) has a new id, so the rules scoped to the old cluster's URN do not cover it. Recreate the rules for it with the settings above, using the new cluster's id from `doctl databases list` in the URN, and bind each to the existing `open-maintainers-email` channel (create the channel again only if it was deleted). Do it in the console (Monitoring, Insights alert rules) or through DigitalOcean's API (the Insights alert rules and notification channels under `/v2/insights`). doctl 1.146.0, checked on 2026-12-08, has no command for Insights alert rules; a newer doctl may add one (`doctl --help`). Do not use `doctl monitoring alert`: it makes the older, deprecated alert policies, not Insights alert rules. Delete the rules for a cluster that no longer exists. As with the app alerts, the first real alert confirms delivery.

### Log retention

App Platform keeps a component's runtime logs only until the next deployment. A deploy, a rollback, or a spec or environment variable change that redeploys starts a new one, and the earlier logs are gone. Build and deploy logs, on the Activity tab, are kept 90 days (DigitalOcean's retention). Logs hold no personal data either way (ADR 0009, step 2).

Until the pilot opens, `SENTRY_ENABLE_LOGS` is off and no copy of the runtime logs exists. For an incident, the evidence beyond the current deployment's logs is then the audit log (staff admin) and Sentry's issues (step 3).

Once it is on, Sentry keeps a copy of the app's log lines for 30 days, the limit in ADR 0009. Plan on searching only the last 7 days, and export what you need for longer before then ([ADR 0183](adr/0183-application-logs-go-to-sentry-from-the-pilot.md)).

### Turn on Sentry logs

Do this once, when the pilot opens (#956, [ADR 0183](adr/0183-application-logs-go-to-sentry-from-the-pilot.md)). Sentry then gets a copy of the log lines of `web`, `worker`, and `beat`. The `migrate` job and `manage.py` commands run in a console send theirs too.

Before you turn it on:

1. The release with #956 is deployed. Earlier releases send logs without a request ID, and with less scrubbing. So before a later rollback past it, read [Roll back a deploy](#roll-back-a-deploy).
2. In Sentry's organization settings, the Data Processing Addendum is accepted, the pay-as-you-go budget is zero, and the members list names only the people who should read the logs.
3. The published Privacy Policy says that logs go to Sentry.
4. In the App Platform console, the last deployment is Active and none is in progress. The image digest in the live app's spec is the one in the summary of the last successful Deploy run: a change in the console deploys the spec as it is. If the two differ, a deploy failed: stop, roll back or fix forward first ([Roll back a deploy](#roll-back-a-deploy)), and start this list again.
5. It is not the backup window ([Releases and deploys](deployment.md#releases-and-deploys)).
6. Frontend `main` is fit to ship: the change also rebuilds the PWA from its head.
7. Save any runtime logs that you still need. The change starts a deployment, and the logs from before it are gone.

To turn it on:

1. In the App Platform console, open `open-backend-production`, Settings, and the app-level environment variables. Add `SENTRY_ENABLE_LOGS`, or change it if it is there, with the value `true` and the scope Run Time. Change nothing else, and save. Never apply `.do/production.yaml` for this: it has no secret values.
2. When the deployment is live, make a request that fails, and copy its `x-request-id`:

```bash
curl -sS -o /dev/null -D - https://api.openpb.org/api/v1/no-such-path
```

3. In Sentry, open Explore, Logs, and search for `request_id:<the id>`. Within about a minute there is one warning, "Not Found: /api/v1/no-such-path".
4. Search for `task_name:config.heartbeat`. The worker logs one "succeeded" line every 5 minutes.
5. Search for the text `Sending due task`. Those lines come from beat.
6. After the next deployment, search for the same request ID again. The line is still there. If that deployment is more than 7 days away, make a new request just before it and search for that one.
7. Open a pull request that adds the variable to `.do/production.yaml`. The same pull request changes `default` to `spec` in its row of the table in `docs/environment-variables.md`, adds it to `LITERALS` in `config/tests/test_app_spec.py`, and updates the sentences that say the logs are off until the pilot opens (README, this runbook, `docs/adr/README.md`, and `.claude/rules/settings.md`).

After a week, open Stats & Usage in Sentry and look at Logs. Multiply the week's volume by 4.3 and compare it with the 5 GB a month that are included. The estimate before real traffic is about 0.4 GB a month. Past the included amount, Sentry drops logs. If the month would be over about 4 GB, turn the logs off and find out which lines are so many.

To turn it off, first save the runtime logs you still need: this starts a deployment too, and the earlier logs are gone. Then set `SENTRY_ENABLE_LOGS` to `false` in the console. If the digests of step 4 above differ, do not use the console: roll back or fix forward first, then set it there. If it cannot wait, set it through "A spec change" in `docs/deployment.md` instead, with the digest from the last successful Deploy run's summary. Skip its "roll back first": this change also takes production back to that release. What was already sent stays in Sentry until its 30 days end. If it stays off for good, undo the changes of step 7 in a pull request, and say in the same places that the logs are off.

If a log holds something private, save the runtime logs first: they are evidence, and turning the logs off deletes them. Then turn the logs off and follow [incident response](security/incident-response.md).

Sentry's copy is not complete. It does not hold:

- App Platform's own messages (deploys, failed health checks, restarts), and build and deploy logs;
- output from before Sentry starts, such as a settings error that stops startup, and the lines of gunicorn's master process, such as "Worker failed to boot";
- Celery's startup banner, and other output that is not a log record;
- the `stack` field;
- lines about a host outside `DJANGO_ALLOWED_HOSTS`, and lines from `urllib3`, `boto3`, `botocore`, and `s3transfer`;
- lines from the last seconds before a process was killed, lines over the quota, and lines from a time when Sentry could not be reached.

For those, use the runtime logs and the Activity tab (step 2).

### Data store access

Who may reach the Postgres and Valkey clusters, TLS, the three database users (`open`, `open_app`, and the backup user `open_backup`) and their grants, two-factor authentication on the DigitalOcean team, and the secret scan are in [Data store access](runbooks/data-store-access.md), with a check for each. Repeat those checks after any change to a cluster or the app.

### Backups and restore

Managed backups (seven days, point-in-time recovery) and the daily encrypted off-platform copy on a Droplet in the backup's own DigitalOcean team (ADR 0089; not on yet, it starts before the pilot opens, or when the first real player signs up if that comes first), how to restore either into a new cluster, the checks a restore must pass (`manage.py check_restore`), and the drill are in [Restore](runbooks/restore.md). Never restore over the live database.

When the backup's cron monitor (the check on Healthchecks.io) alerts, the off-platform backup failed or did not run. Open SSH to the backup Droplet from your address only (its cloud firewall has no inbound rule otherwise), and read `journalctl -u open-backup.service`: the job's lines name the step that failed, never a value. `systemctl list-timers open-backup.timer` shows whether the timer is on. The usual causes are a changed password or CA certificate for `open_backup`, a trusted source that lost the Droplet's address, a settings file the wrapper refuses (missing, or readable by group or others), a missing `open-backup:current` image, a leftover `open-backup` container that holds the name (`docker ps -a --filter name=open-backup`; remove it with `docker rm -f open-backup`; the service also removes one before each run), `permission denied` for a table `open` did not create, or a refused upload (a bucket key that changed).

### Roll back a deploy

What a failed Deploy run means depends on where it failed ([Releases and deploys](deployment.md#releases-and-deploys)):

- The deployment ended `ERROR` (a failed `migrate`) or `CANCELED`: the previous version keeps serving, but the live spec names the failed image, so any later deployment would ship it without approval. Roll back with Deploy from the previous tag, or fix forward, before anything else redeploys.
- The deployment ended `SUPERSEDED`: a newer deployment took over. Check the Activity tab for what is live.
- The readiness check failed, or the wait timed out: the new version may be live. Check the Activity tab and the runtime logs, and roll back if needed.

To roll back, run Deploy by hand from the earlier tag. It runs that tag's own workflow and rebuilds the PWA from the current frontend `main`. A release waiting for approval holds the deploy group and the rollback would wait behind it: reject it first. Migrations are not undone. Roll back only to a release that reads `DATABASE_POOLED` (the first tag with #103, or later). An older release ignores it, so once the live spec has no app-level `DIRECT_DATABASE_URL`, web, worker, and beat would run unpooled through the transaction pool, with no startup error. If a rollback past it cannot be avoided, first put `DIRECT_DATABASE_URL` back at app level, which hands the owner's credentials to web, worker, and beat again (ADR 0087), and remove it from app level again after rolling forward.

A rollback to a release before #956 (ADR 0183), v0.3.0 included, sends logs to Sentry with less scrubbing while `SENTRY_ENABLE_LOGS` is on. So set it to `false` first, and turn it on again after rolling forward ([Turn on Sentry logs](#turn-on-sentry-logs)). Changing it starts its own deployment, of the image that the live spec names. After a failed deploy, that can be the failed image. Then set it through "A spec change" in `docs/deployment.md` instead, with the digest from the last successful Deploy run's summary. Skip its "roll back first": a rollback keeps the variables. When that deployment is live, run Deploy from the earlier tag as usual.

A rollback to a release before #674 (ADR 0064) breaks Organizer verification requests until a release with #674 runs again. The old release still expects a column that migration `clubs.0017` dropped, so every query that loads or adds a request fails:

- An Organizer's admins cannot send, read, check, or update a request. Moderators cannot open one, ask a question about it, or verify the Organizer.
- The data export of an Account that submitted a request fails to build. OPEN tries it again about hourly, so it is built after rolling forward, unless 24 hours have passed since the player asked. Then the player asks again.
- The daily close of unanswered requests fails for each one due, and tries again on its next daily run.

Roll forward to recover, rather than reverse the migration. A reversal sets the dropped attestation to false on every request, so the old release refuses to verify an Organizer on any request sent before it.

A release before #678 (ADR 0068) does not know the `results_only` Scope Set. After a rollback to one, until a release with #678 runs again:

- An application approved with it gets no client credentials token, and the ones it has reach nothing. Log in with OPEN does not depend on the Scope Set, so players' tokens keep working.
- The owner's list of partner applications fails while one of them holds or asked for that set.
- Do not approve an application that holds it, or run the "Set Scope Set of selected" admin action on one. The old release reads the set it holds as empty. One moderator could give it every scope it asked for, without the review a wider set needs, or an approval could keep a direct submission approval that should have ended. Either would stay after rolling forward.

Rolling forward fixes the first two.

A rollback to a release before #86 (ADR 0136) has more effects, until a release with #86 runs again:

- No webhook event is sent. The events wait in the database, and are sent after rolling forward unless they are 72 hours old by then.
- The old release does not know the record of each try (`webhooks.WebhookDelivery`), so the database refuses its delete of an event or an endpoint that has one. The daily `sweep-webhook-events` task, a partner's delete of an endpoint, and the Account deletion of a player with such a rating event fail with an `IntegrityError`.
- An Account deletion that fails this way changes nothing: it is one transaction, and the Account stays as it was. Note each one (Sentry, or the web logs, with the request ID), and have it tried again once the new release runs: by the player, or by staff from the Account admin. Do not delete rows by hand.
- Beat keeps the schedule entry `send-due-webhook-events` in the database, so the old worker logs an unregistered task each minute. That is harmless.

For webhooks, a rollback to a release with #86 but before #87 (ADR 0137) is safe. Endpoints that OPEN turned off stay off, and a partner can still turn one on. But the old release does not know `failing_since` and `disabled_by_open`, so nothing clears them while it runs: not a success, not a new URL, and not turning an endpoint on. After rolling forward:

- An endpoint that works again can still count as failing, until its next success. If it also lost 5 events on 3 different days since then, its next failed try turns it off.
- An endpoint that OPEN had turned off, and the partner turned on during the rollback, can be turned off again at once by its next failed try, with another email, unless a success comes first. The partner can turn it on again, and that clears both.
- If the partner turned such an endpoint on and then off again during the rollback, it shows as turned off by OPEN until it is turned on again.

A rollback to a release before #884 (ADR 0173) has these effects, until a release with #884 runs again:

- The old release does not know Club memberships (`players.ClubMembership`), so the database refuses its delete of a row that has one. The Account deletion of a player whom nothing else protects, and the delete of a Club, fail with an `IntegrityError`. Nothing is deleted, so each can be tried again after rolling forward. Note each one, as for #86 above. Do not delete rows by hand.
- The Account deletion of a player whom a match keeps succeeds, but leaves the player's memberships behind.
- A home club that changes does not change the memberships, and a player aged 13 to 17 can show their home club again.

Rolling forward fixes the failures, but not the rows. Then run `manage.py repair_club_members --dry-run`, and `manage.py repair_club_members`. It removes the memberships of deleted players and hides the Clubs of players aged 13 to 17. It keeps every other membership, because players may have joined those Clubs on purpose. A player can leave an earlier home club themselves, and joins the new one when they save their home club again.

A rollback to a release before #900 (ADR 0174) also reads the feature switches again, until a release with #900 runs again:

- Match predictions, score simulations, rating cards, and rating change emails go off, because their variables were never set. No stored rating or setting is lost.
- Its daily rating email run forgets the rating notices that wait. The players who had one get no email about those changes.
- Pictures stay on only while the app still has `PROFILE_PICTURES_ENABLED=true`.
- On v0.3.0, which is before #885, the daily sweep at 04:50 UTC deletes every Club picture that is more than a day old, because that release does not know them (ADR 0172). They cannot be restored: their Clubs' admins upload them again. Roll forward before 04:50 UTC to keep them.
- v0.3.0 is before #884 too, so the effects above apply, and `repair_club_members` runs after rolling forward.

A rollback to a release before #863 (ADR 0170), v0.3.0 included, shows wrong ratings once a match has counted under parameter set `v2`. Fix forward with a new tag instead if you can. That release sends a stored rating as it is, also one below 2.0. It also has engine 1.1.0 and parameter set `v1`, whose ratings are in other units, so its ratings need their own recompute. The `v2` rows stay in the rating history for good, and that release sends them as they are stored. So do the `v1` rows that the recompute adds. Its `rating.updated` webhooks can have a `v2` `old_rating` beside a `v1` `rating`, because that release does not check the set. Such a release also stores `1.0.0rc1`, a spec version that was never published, with every rating and replay it writes, for good (ADR 0181). After rolling forward, run the recompute again. [The engine document](engine.md#the-release-with-parameter-set-v2) has the steps and what else you see.

A rollback to a release before #717 (ADR 0149) breaks each player's own profile until a release with #717 runs again. The old release still expects a column that the players migration `0032_remove_public_card` dropped, so every query that loads a player's privacy settings fails: the player's own profile and its changes, sign-up, other players' profiles and search, a data export (tried again about hourly), and an Account deletion (nothing is deleted, so it can be tried again). Roll forward to recover, rather than reverse the migration.

A rollback to a release before #746 (ADR 0150), v0.2.0 included, also breaks ratings until a release with #746 runs again. The ratings migration `0010_remove_imported_reliability` dropped a column that the old release still reads, so every query that loads a rating or its history fails: a player's ratings and rating history, rankings, and `recompute_ratings` and the replays (they write nothing). `GET /api/v1/status/ratings` still answers 200, so it does not show the problem. v0.2.0 is also before #717, so rolling back to it breaks the profiles above at the same time. Do not roll back to it: fix forward with a new tag.

The same errors show for a short time while the first release with these two migrations deploys. `migrate` runs before the new version goes live, so the old one serves on the new schema until then.

### The first release without the feature switches (#900)

Match predictions, score simulations, rating cards, rating change emails, pictures, Club pictures, and Club members are on as soon as this release is live (ADR 0174). No variable holds them back. This is the one list of what it needs.

Before the release:

1. The backend change that asks players for the new Privacy Policy and Terms versions (#880) is merged just before the tag, so it is in this release. The change that publishes both pages (openpickleball/frontend#986, whose policy has Club members, Club pictures, a Club's ranking, and a Club's matches) is ready to merge once step 3 is settled, but waits until the release is live. Its policy says that match predictions, score estimates, and the rating change email are on, which is true from the release. Of the features above, only rating cards are still worded as conditional ("once there are partner apps"), because OPEN has no partner apps yet. Step 3 has the passages that must change first.
2. Players were told what `club_visibility` now covers (ADR 0173), with time to change it, and that a Club ranks its members by rating (ADR 0175). They were told that `ranking_visibility`, `club_visibility`, or `search_visibility` each takes them out of a Club's ranking. They were told that a Club lists the matches played there, with every player's name: those sent to OPEN with that Club's name on them, and those of the events the Club's page shows, also when an organizer entered them or uploaded a results file (ADR 0177). They were told that `club_visibility` set to only the player takes the whole match out, also at a Club they never joined (ADR 0176). The member lists, the rankings, and the match lists show as soon as the release is live.
3. The Privacy Policy published with the release says that a Club ranks its members, with the names and ratings it shows and the settings that take a player out. It also says which matches a Club lists, who sees them, that `club_visibility` takes a player's matches out, and that a match with a player under 18 is never listed. The drafted version 32 (openpickleball/frontend#986) has both. But it says that a Club lists only the matches sent with its name on them, and that these lists stay empty until there are partner apps. Neither is true since #905, so put in all the replacement wording that openpickleball/frontend#778 has for #905 before openpickleball/frontend#986 is merged.
4. The live app has all five picture storage variables: `PROFILE_PICTURES_BUCKET`, `PROFILE_PICTURES_ENDPOINT_URL`, `PROFILE_PICTURES_REGION`, `PROFILE_PICTURES_ACCESS_KEY_ID`, and `PROFILE_PICTURES_SECRET_ACCESS_KEY`. With none of them the app starts, but every upload answers 503. With only some of them it does not start, and the deploy fails, except that a missing region alone is not noticed.
5. The deploy does not run around 23:20 UTC. The earlier release's worker can still be running then, and its daily rating email run forgets the rating notices that the new release stored in those minutes.

The app's own screens can come later. Nothing breaks without them.

After it is live:

1. Run `manage.py repair_club_members --dry-run`, then `manage.py repair_club_members`. For some minutes of the deploy the earlier release ran on the new database. It could delete an Account and leave its memberships, and let a player aged 13 to 17 show their home club. Until this command runs, that player's profile shows the home club to other signed-in players, so run it first. The player is in no member list or Club ranking meanwhile, because players that age are never in player search. They are in no Club's match list either, because that list reads their age. A home club changed in those minutes is not repaired: the player keeps the earlier Club, can leave it, and joins the new one when they save their home club again.
2. Run the recompute for parameter set `v2`, also when no match has counted: follow [The release with parameter set `v2`](engine.md#the-release-with-parameter-set-v2). When ratings are stored, match predictions and score simulations answer 503 until it is done.
3. Merge openpickleball/frontend#986 right away, which publishes the Privacy Policy and the Terms. Once openpb.org shows both new pages, run the "Agreement versions" workflow on `main`.
4. Check one picture, one match prediction, and the next rating email run (23:20 UTC).
5. Leave the variable `PROFILE_PICTURES_ENABLED` in the live app until nobody would roll back to v0.3.0. That release reads it, and turns pictures off without it. Until then, keep it when you change the live spec (docs/deployment.md, "Releases and deploys"), although `.do/production.yaml` no longer has it. Once nobody would roll back, delete it from the live spec. Never apply the repository's file itself. The other six were never set.

To undo it, see "Roll back a deploy" above.

### A bulk void stopped partway

A moderator's bulk void runs in the background (ADR 0125). The match's admin page lists its run under "Bulk void runs". Its parts take about a minute each and queue the next one, and the `sweep-bulk-void-runs` beat entry queues again any run with no progress for 15 minutes, so a run that stopped (a worker restart, a time limit, a broker error) finishes on its own within about 15 minutes. The matches it voided stay voided, and the run keeps its progress and counts.

The Matches tab of the Operations page warns when a run is unfinished after an hour. First look whether the counts of the run still move on the match's admin page. If they do, let it finish: a very large run takes long. A run can also wait for another run of the same scope, or for long replays on the worker. If they do not move and nothing else is running, the run keeps failing. It then usually also logs an error, reaches Sentry as `BulkVoidFailed`, and shows as a failed run of `run_bulk_void` on the Tasks tab. A part that was killed, or that could not be queued, raises no `BulkVoidFailed`.

Revoking a Partner Application stores such a run too, for its trial matches still waiting for confirmation (ADR 0128). It shows as "application revoked" on the admin page of each match the application sent, and "left alone" counts the trial matches it reached and did not void, such as confirmed ones. It stops at the last match that was pending or disputed at the revocation, so later confirmed ones are not counted. A confirmed one on hold counts if its hold ends. Until it has finished, no player can confirm one of the matches it will void.

A member of an Event's organizer can void a whole results file, which stores such a run too (ADR 0154). It shows as "upload voided by its organizer". A refused match there is one the member may not void: during the organizer's trial that is every confirmed or disputed match, so a high number is not a fault. The players get their void notice only when the run finishes.

A run that still shows "queued or running" after that, and whose counts do not move, may keep failing. Look in the worker's runtime logs for "Bulk void run N failed" or "Bulk void run N could not be queued", with the run's number and the error class, and check that the worker and beat are running and the worker reads the `default` queue. Once the cause is fixed, the next sweep finishes the run. To queue it at once, run this from a console on the `worker` component, with the run's number for `N`:

`python manage.py shell -c "from apps.matches.tasks import run_bulk_void; run_bulk_void.delay(N)"`

### Unusual submissions opened a review

OPEN sends moderators an email, "Review needed", when a review opens (ADR 0184). A check every 15 minutes opens a review when the matches of a verified organizer, or the matches a partner application sent with no Event, get 3 unusual submission flags in the review window. A review of an organizer also opens when somebody becomes an admin of it in the app, by accepting an invite or by a promotion. A change that staff make in the admin opens none. If the organizer's matches get 3 flags while a review for an added admin is open, the same review stays open and OPEN sends a second email, which names both causes. Nothing has changed for the organizer, the application, or their matches, and OPEN has not told them. Do not tell them about the review before you know who you are talking to.

Each moderator who may act on the review gets the email. A member of the organizer does not, and for an application neither its owner nor a member of the organizer that owns it does. For an application, go on with [An app review is open](#an-app-review-is-open), and use the table below. For an organizer, follow these steps.

**Who can do what.** A moderator can open the review, remove the verification, and void matches. Only a superuser, or staff with those permissions, can open Events, Audit events, and Users. If you cannot, ask one to do those steps with you.

1. In the admin, open Organizer rereviews, filter by open, and open the review. "Trigger" says why it opened, and "Flag count" says whether flags are a cause too. "An admin member was added" with a flag count means both: do every step below.
2. Click the organizer's code to open its page. "Moderator review" shows the open reports, the disputes, and the signal flags of the last 90 days. "Signal flags" there also counts the flags of a new organizer's first matches, which open no review, so it can be higher than the number in the email. Look at it even when the review has no flag count: there may be one or two flags that did not reach 3.
3. Find the matches. The number in the address of the organizer's page is its row number. Open Events and add `?organizer__id__exact=` and that number to the address. For each event, take the number in the address of its page, open Matches, and add `?event__id__exact=` and that number. Look at every event that has recent matches, not only the newest: an old event that gets new matches is a sign of a takeover. Without access to Events, ask a superuser for the codes of its events: a match's page shows the code of its event, but not whose event it is.
4. Open some of the matches and compare them with this table.

| Look at | A large tournament | An account that someone took over |
| --- | --- | --- |
| The event, and its page on the organizer's own site | It was announced, and its dates fit the matches | Nobody has heard of it, or it is an old event that gets new matches |
| "Played on" and "Created at" (in UTC) on the match's page | The results came during the event or just after it | Many matches from different dates came at once, or at an hour that is odd for the organizer |
| "Teams" in several matches | Many different players, each in a few matches | The same few players win again and again |
| "Scores" | Varied | The same score many times, or nearly all one-sided |
| Disputes and open reports on the organizer's page | Few | Several since the matches came |
| Who sent the matches: "Actor user" of the match's first event in Audit events (which event: see below the table) | It is who always sends them | It is another member, or one who never did it before |
| Audit events of that Account: "Password change", "MFA change", "Organizer member added" | Nothing new | A change shortly before the matches came |

   To see who sent a match, take the number in the address of its page, and look at "Organizer trial" and "Application trial" on that page. Open Audit events, filter by the action below, and search for the number. This needs the permission to view audit events, which the Moderator group does not have. The search also finds longer numbers that contain it, so look for the row whose target is exactly that number.

   - **Neither is ticked:** filter by "Match confirmed", and take the oldest.
   - **One is ticked:** filter by "Trial match recorded". Do not use "Match confirmed" for such a match: it names somebody else, the player who confirmed it or the moderator who released it. This depends on the match, not on whether the organizer is on trial now.
   - **"Corrects" names another match, whatever is ticked:** this match is a correction. See below.

   The "Actor user" of that event sent the match, whether by a results file or one at a time. For an application, open the event: "Actor application" names it.

   **Corrections.** "Submitted by" on a correction usually still means the sender of the first match, not who corrected it, so never act on it. Open the match that "Corrects" names, and search Audit events for that match's number with the action "Manual match edit". If there is none, use "Void dispute outcome". The actor of that event made the correction.

   A flag only says that a number is high: more than 100 matches in one upload, more than 200 from one sender in a day, more than 30 for one player in a day, or the same scores sent twice. A large event does all of these. One sign from the right column proves nothing. If you are not sure, ask the organizer's admins about the event through a contact you already trust, such as the phone number on their own site. Do not use an address that changed lately.

5. **When an admin was added** (the "Trigger" says so, with or without a flag count): a superuser sees the members on the organizer's page, and who invited the new admin under "Organizer member invited" in Audit events. Check with an admin you already know that they meant to add this person. If nobody did, treat it as a takeover. If they did, look at "Signal flags" on the organizer's page once more before you clear the review (step 6). Clearing discards the flags so far, also those that did not reach 3, so check their matches first (steps 3 and 4).

**If the matches are real:**

6. Go back to the list of Organizer rereviews, select the review, type a reason, and run "Clear selected re-reviews". The same flags do not open it again. New flags do, and send another email, so for an event that is still sending results, wait until it is over.

**If someone took over an account,** work in this order. Stop new matches first, then close the way in, then repair.

1. **Remove the verification.** In Organizers, select the organizer, type a reason, and run "Remove verification from selected". From then on nobody can record matches for its events, and an application that acts for it cannot either. It also closes the review and the organizer's open reports, and its admins get an email that the verification was removed. The matches that already count stay. A member of the organizer cannot do this.
2. **Close the account.** First find who sent the matches, or made the corrections, as the text below the table in step 4 above says. Go by that event, never by "Submitted by" on a correction. If it is an Account, a superuser opens it in Users and does both of these, in this order:
   1. Turn off "Active", and save. That refuses every session, the password, and every passkey at once. It ends nothing: turning "Active" on again would bring the old sessions and the old password back.
   2. Open the Account again, click "Reset password" by its password ("Set password" for an Account that has none, because its owner signed up with Google or Facebook), and set a new random password that you do not keep. That ends every session, in the browser and in the apps, for good.

   Leave "Active" off. That page removes no passkey, no authenticator app, and no connected Google or Facebook account, so these would work again once "Active" is on. Step 4 takes care of them.

   If it is an application, suspend that application instead, because its secret may have leaked: in the list of Partner applications, select it, type a reason, and run "Suspend selected (ends their tokens)".
3. **Void the matches in bulk.** This works after the verification is removed, and any moderator may do it. Find the earliest wrong match, by "Created at", that the account sent itself after it was taken over. Never start from a match that its owner sent before that: the void would take every good match since then, and a void cannot be undone. Never select a correction ("Corrects" names another match): the void would take the matches of the first match's sender. In Matches, search for its OPEN Code, select it, type a reason, and run one of these:
   - "Void every match in the selected match's upload batch", for one results file. Do it once for each file.
   - "Void every match its submitter recorded on or after the selected match's day (UTC)", for everything this sender recorded since then. It starts at the day the selected match was recorded, not the day it was played, so a later match would leave the earlier ones. It takes the sender's matches for other organizers and their own self-reported ones too, so check the number on the next page.

   The page shows how many matches it will void. Confirm it. The void runs in the background, and "Bulk void runs" on the match's page shows the result. It leaves out a match that you played in: another moderator voids that one. Ratings are calculated again by themselves. See also [A bulk void stopped partway](#a-bulk-void-stopped-partway).

   **Corrections of other senders' matches stay.** Neither action voids them, and a moderator has no action for a single match. To list them, a superuser opens Audit events and adds `?action__exact=match.edit&actor_user__id__exact=` and the number in the address of the Account's page in Users. "After" on each event names the correction. What can be done:
   - A player in the match can dispute it in the app, with no deadline, but only once for each match. It then stops counting at once. If nobody settles the dispute, OPEN voids the match after 30 days.
   - The organizer can void or correct it only when it is verified again, its new trial is over, and its event ended at most 30 days ago. The trial alone usually takes longer than that, so do not count on it.

   So write the list down, and ask the organizer's admins, once you know who they are, to tell those players.
4. **Give the account back to its owner.** Check who they are on a call where you see and know the person, or face to face. Check that the Account's address is still theirs, and that nobody else can read that mailbox. Then, for an Account that is not staff:
   1. Have the owner open the app's page for a forgotten password, and their mailbox. OPEN sends no reset email while "Active" is off.
   2. The superuser turns "Active" on. The owner asks for the reset email at once, opens its link, and sets a new password. Stay on the call until it is done. If it does not work within a few minutes, turn "Active" off again.
   3. The reset ends every session, and removes every passkey and every connected Google or Facebook account. It does not remove an authenticator app. The owner signs in, checks their two-factor methods and the apps they linked, and removes what is not theirs. If the sign-in asks for a code that the owner does not have, turn "Active" off again: someone else added an authenticator app, and the admin has no way to remove it.

   **A short moment remains.** Between turning "Active" on and the end of the reset, someone who added a passkey or connected a Google or Facebook account can sign in with it. Their old sessions and the old password do not work. The reset ends a session they start in that moment. Afterwards, look in Audit events for changes by this Account in those minutes.

   For staff, a reset removes no passkey. Leave "Active" off and follow [A staff member lost their two-factor method](#a-staff-member-lost-their-two-factor-method), which removes the passkeys and the authenticator app from the console. Turn "Active" on only after that.
5. **Check the members of the organizer.** A superuser removes, on the organizer's page, every member that the admins do not know. Look too at the applications the organizer granted.
6. **Write it down.** Follow [incident response](security/incident-response.md), also for who to tell. The organizer can ask for verification again when this is done. It then starts a new trial, and only flags after the new verification count.

**If you expected an email and got none:** look at the lists in the admin, which show the open reviews as they are now. They leave out a review that you are tied to, also for a superuser. The review queues on the Activity tab of the Operations page count every open review, but as it was at the start of the hour. Then look for the cause:

- The review opened less than 15 minutes ago, or was closed before the check.
- You are a member of the organizer, own the application, or are a member of the organizer that owns it, so OPEN leaves you out.
- Flags came while the review was open. Only the first 3 flags on a review for an added admin send a second email. No others do.
- Your Account is not staff, lacks a permission, has no two-factor method that opens the admin, or has a login address that is not verified. When this is so for every moderator, the worker logs "Open reviews with no moderator who can be emailed" once a day, which is a Sentry issue. OPEN sends the emails at the next check after you correct it.
- Moderators were already told 10 times on this UTC day, or 5 times of a review with no flags, which only an added admin opened. The worker logs "Open reviews waiting for a later day", and OPEN sends the emails after midnight UTC. So many reviews at once are a sign of their own: work through the list now.
- The emails could not be queued. The worker logs "Could not queue the emails of", and the next check tries again.
- The provider refused the email, for example because its limit is used up. OPEN does not send it again. See [Email limit alerts](#email-limit-alerts) and [Emails are late](#emails-are-late).
- The task does not run. See [A scheduled job is late or failing](#a-scheduled-job-is-late-or-failing), for `open-unusual-reviews`.

### Someone says a club is theirs

Anyone can create a club with any name, so a club's real owner may find that somebody else made it. Follow [Hand a club over to its real owner](runbooks/club-handover.md): it says what proof to ask for, what to write to each side, and how to change the admins. Until you have read it, do not tell the person who the club's admins are, and do not say whether anybody reported the club.

### An app review is open

A check that runs every 15 minutes opened it because the matches a partner application sent with no Event got many unusual submission flags (ADR 0128). Moderators got an email about it: see [Unusual submissions opened a review](#unusual-submissions-opened-a-review). Nothing has changed for the application or its matches.

1. In the admin, open Application reviews, filter by open, and open the review. A moderator who owns the application, or is a member of its organizer, does not see the review: another moderator takes it.
2. On the review's page, open "Direct matches": it lists the matches the application sent with no Event. The flags themselves are not shown. Look for a large number of matches recorded in one day or one batch (each match's page shows both), and for players with many matches on one date. A large league day can be real.
3. If the matches look right, go back to the list, select the review, type a reason, and run "Clear selected app reviews". The same flags do not open it again.
4. If they do not, go to the list of Partner applications, select the application, type a reason, and run one of these: "Suspend selected (ends their tokens)" while you find out more (the review stays open), "Withdraw direct submission", or "Revoke selected for good (ends their tokens)". The last two close the review. Revoking also voids its trial matches still waiting for confirmation; matches that already counted stay until a moderator voids them in bulk.

### Email budget warnings

The Delivery tab of the Operations page shows a warning from the same number of emails as the log line below. Its "Email budget" part has the count of the day, taken once an hour.

The web process or the worker, whichever queued the email, logs "Email budget: N of M daily sends used." once a day when the day's emails (counted per UTC day) reach `EMAIL_BUDGET_WARNING_PERCENT` of `EMAIL_DAILY_BUDGET`, and "Email budget reached" when they reach the budget (ADR 0127). Account and security emails still send. Each of the two lines also sends a Sentry event: see [Email limit alerts](#email-limit-alerts). Once the digest share is used, "Email digests deferred: N accounts waiting" (from the worker) means match notice digests wait for the next UTC day, and "Rating change emails deferred: N accounts waiting" the same for the daily rating change emails (ADR 0145); nothing is lost. If the provider plan allows more, add `EMAIL_DAILY_BUDGET` and `EMAIL_MONTHLY_BUDGET` to the app-level `envs` of `.do/production.yaml` (`scope: RUN_TIME`), change their Production column in the table in `docs/environment-variables.md` to `spec`, and release; otherwise wait for the next UTC day. "Could not reserve a digest send" means Valkey could not be read: digests and rating change emails wait until it is back.

### Email limit alerts

The email provider's plan limits the emails of a day and of a month. OPEN sends a Sentry event when a limit is near, when it is reached, and when the provider refuses an email for it (#955). The event's tag `limit_alert` says which:

| `limit_alert` | What it means | What to do |
| --- | --- | --- |
| `daily-warning` | The emails of this UTC day reached `EMAIL_BUDGET_WARNING_PERCENT` (default 80) of `EMAIL_DAILY_BUDGET`. Every email still goes out, except match notice digests and rating change emails once their share is used. | Look at the Delivery tab for what is being sent. If it is normal use, think about a larger plan. |
| `daily-reached` | The day reached `EMAIL_DAILY_BUDGET`. Match notice digests and rating change emails wait for the next day. OPEN still tries every other email, but the provider may refuse it. | Raise the plan today if account emails matter more than the cost. Otherwise wait for midnight UTC. |
| `monthly-warning` | The emails of the month reached the same percent of `EMAIL_MONTHLY_BUDGET`. | Compare the number with the day of the month. If it will not last, raise the plan. |
| `monthly-reached` | The month reached `EMAIL_MONTHLY_BUDGET`. No email waits for this limit. The provider may refuse every email from now on, sign-up and password reset emails too. | Raise the plan. |
| `refused-daily` | The provider refused an email because its daily limit is used up. | Players are losing emails now. Raise the plan, or wait until the limit resets. |
| `refused-monthly` | The provider refused an email because its monthly limit is used up. | Players are losing emails now. Raise the plan. |

- **A refused email is soon lost.** OPEN tries it 5 more times over about 15 minutes and then deletes it. The worker logs `not sent` and `Deleted.` as a warning for each one. A player can ask for a new verification or password reset email later.
- **After you raise the plan,** set `EMAIL_DAILY_BUDGET` and `EMAIL_MONTHLY_BUDGET` to what it allows, as in [Email budget warnings](#email-budget-warnings). The month then alerts again at the new limit. The day alerts again from the next UTC day.
- **The numbers** are in the event's `mail_limit` context. `source` says who counted: `provider` is the provider's own number for the month, and `open` is OPEN's count. For the month, OPEN's count leaves out received emails, emails sent outside OPEN, and what was sent before the release that added it or before Valkey was cleared. It also misses emails sent while the counters are paused, which is for 30 seconds after a slow or failed write to Valkey. Each email of OPEN has one recipient, so the count is right about recipients. Look at the provider's dashboard for the real number. The provider does not document when its month starts again or the form of its number. So OPEN uses the UTC calendar month, and `source` in the first real `monthly-warning` or `monthly-reached` event shows whether the number is readable. A daily event always says `open`, and a refused event holds only the limit.
- **An alert comes at most once** for each limit and each day or month, and at most once a day for a refusal. When Valkey does not answer, OPEN sends none, so after an outage of Valkey an alert may be missing. An alert can also be missing when a worker process stops before it sends it, or, for the day's two, when only Valkey's answer is lost. OPEN does not send an alert again when Sentry could not be reached. If somebody clears Valkey, an alert can come a second time.
- **While Valkey does not answer, refused emails make no Sentry event at all.** The line of each lost email is only a warning. After an outage, search the worker's log for `not sent`.
- **The provider's month may start on another day than the 1st.** Its number can then still be high on the 1st, and use up the alerts of the new UTC month. When the number crosses a limit later in that month, no alert goes out. If an alert comes in the first days of a month, look at the provider's dashboard again later in the month.

Sentry needs one alert rule for these: when a new issue is created, and the event has the tag `limit_alert` (is set), send a notification. Each day or month makes a new issue, and so does a new monthly budget, so the rule notifies again each time. A rule that already notifies for every new issue covers them too. Resolve the issue once you have dealt with it. Nothing resolves it by itself.

### A partner says webhook events do not arrive

OPEN keeps each try to send an event for 30 days (ADR 0136). Look at them in the admin under "Webhook deliveries" (ADR 0137): search for the endpoint's OPEN Code or an event ID, which the partner can give you, or filter by application. A try's own page says whether the endpoint is on, resting, off, or turned off by OPEN. A moderator can see this page, and nobody can change it. An event shown as "Dropped" was deleted before a try, because the application could no longer have it or the endpoint was off. The worker logs one line per try: `Webhook event <row id> try <n>: <outcome> (<status code or kind of error>).` The outcome is `delivered`, `retry`, or `failed`. No line names the partner or its URL.

The admin shows an endpoint only through its tries. For one with none, or for since when it fails, read its state in a Django shell (`manage.py shell`) on the app's console. This shows no URL, secret, or body:

```python
from apps.webhooks.models import WebhookEndpoint

endpoint = WebhookEndpoint.objects.get(public_code="W-XXXX-XXXX")
print(endpoint.disabled_at, endpoint.is_off_by_open, endpoint.failing_since)
print(endpoint.failures_in_a_row, endpoint.resting_until)
```

- No tries at all: the endpoint rests after failures (`resting_until` is in the future), or the worker is busy or the application used its 30 seconds of the minute, and the event goes later. If nothing comes for longer, check that the worker runs (step 4). Otherwise the endpoint is off, did not ask for the event, or the application may not have it (`docs/partners/webhooks.md`, "Which events you get").
- `timeout`, `connection`, `tls`, `dns`, or a 5xx: the partner's server. OPEN tries again for about a day and lets the endpoint rest meanwhile.
- `refused`: the URL now leads to an address that is not public. The partner changes the URL or its DNS.
- 408, 425, or 429: the partner's server asked to wait. OPEN tries again, like after a 5xx.
- A 3xx or any other 4xx: the partner's server refused the event, and OPEN does not send it again.
- `interrupted`: the worker was killed during the try. A few after a deploy are normal. Many mean the worker restarts again and again (step 2).
- The endpoint was turned off by OPEN: it took nothing for 72 hours and lost at least 5 events, on 3 different days. The worker logged `Webhook event <row id> try <n>: OPEN turned its endpoint off.`, an Audit Event `webhook.disable` says how many events were lost and since when, and the owner got an email. The partner fixes its server and turns the endpoint on through the API (`docs/partners/webhooks.md`, "When OPEN turns an endpoint off"). Staff cannot do it for them.

### Many webhook endpoints were turned off at once

Then the cause is probably OPEN's: its worker could not reach the internet for three days or more. Fix that first. Each partner got an email and turns its own endpoint on through the API. Staff cannot do it for them.

### Webhook events arrive late

The Delivery tab of the Operations page shows how many events wait, how long ago the oldest due one was due, and how fast the receivers answer, for all partners together. Slow answers, server errors, tries without an answer, or endpoints that fail or rest point at a partner: the events of a resting endpoint stay due. A backlog that grows with none of these points at the worker, and so does a time without a try that grows. The chart with the "Late" line is what the public status judges: the longest time without a try at an endpoint with a due event. Any try at that endpoint and the end of its rest start it again. So it can be short while a backlog grows. For a backlog look at the events waiting and the oldest due one.

One worker sends every event, beside all other tasks. The endpoints of one application share 30 seconds of each minute (ADR 0136), so one slow partner cannot hold the worker. Two or more slow applications together still can. Then every event waits its turn: a retry goes in turns, the application tried longest ago first, and the first try of a new event goes when its own message reaches the front of the queue. Nothing is lost before the 72 hour limit. To see who is slow, sum `duration_ms` of the last hour's `WebhookDelivery` rows by `endpoint__application`.

### Emails are late

The public email status (`/api/v1/status/email`) is `delayed`: a queued email has waited longer than `OPEN_EMAIL_DELAY_THRESHOLD_SECONDS` (default 30 minutes) and was neither sent nor given up. Most often the worker stopped, or a long task holds it.

1. On the Tasks tab of the Operations page, look at the last worker heartbeat and the `email` queue. A late heartbeat or a queue that grows points at the worker: see step 2 for the `worker` and `beat` components.
2. Search the worker logs and Sentry for `kept for the sweep`. It means that a send failed with an error on OPEN's side. The line names the email's row, its template, and the error's class. Fix the cause. The email stays queued.
3. A lost queue message leaves nothing in the logs. `sweep_queued_emails` runs every 15 minutes and queues an email again when it is over an hour old and had no try in the last hour. It needs beat and the worker.
4. "Given up" on the Delivery tab counts the emails that OPEN gave up. A line `not sent` and `Deleted.` means that the email provider refused the email, or still failed after five retries. OPEN gave that email up, so it does not make the status late, but the player never got it. Check the provider's status page and its dashboard. If the line is a warning and not an error, the provider's daily or monthly limit is used up: see [Email limit alerts](#email-limit-alerts).
5. If the emails cannot go out soon, note that `sweep_queued_emails` deletes a queued email after three days.

The daily email budget does not make this status late. An email that waits for the budget is not queued yet: see [Email budget warnings](#email-budget-warnings).

### Ratings are late

The public rating status (`/api/v1/status/ratings`) is `delayed`: the oldest change that is not in the ratings has waited longer than `OPEN_RATING_DELAY_THRESHOLD_SECONDS` (default 1 hour). The change is a counted match, or a request for a replay. Nothing is lost, because the ratings always come from the ledger.

1. On the Tasks tab of the Operations page, look at the last worker heartbeat and the `ratings` queue. A late heartbeat or a queue that grows points at the worker: see step 2 for the `worker` and `beat` components.
2. Find out if a long replay is running: "Running now" on the Tasks tab shows it, and for how long. The one worker process does one task at a time, so everything else waits for it. "Task runs" shows how the runs of `replay_ratings` and `update_ratings_for_match` ended. The Ratings tab shows only finished replays, with how long each took, how many requests wait, and, for staff who may view matches, why each day's replays ran. A replay is stopped after 25 minutes, or killed after 30.
3. Search the worker logs and Sentry for `Replay task failed` and `Live update task failed`. Each line names the error's class. After a failed live update, OPEN asks for a replay that includes the match. After a failed replay the request stays, and `replay_ratings` runs again every 15 minutes, so an error that comes back each time needs a fix.
4. If the status became late right after a release that changed the engine's parameters (a new parameter fingerprint), OPEN has no engine snapshot for them yet, so every counted match waits. Run `manage.py recompute_ratings`, first with `--dry-run` ([engine.md](engine.md)). A new engine version with the same parameters does not cause this.
5. Search the worker logs for `Hard time limit` and `WorkerLostError`: a task was killed, by its time limit or for lack of memory, and leaves no `failed` line of step 3. A killed replay runs again within 15 minutes. A killed live update asks for no replay, so its match waits for the next one. (If the whole `worker` component was killed or restarted instead, the broker gives the task out again after about an hour.) `manage.py recompute_ratings` rates it now ([engine.md](engine.md) says how and where to run it). Use `--dry-run` first.

### A community chart is wrong or unsafe

The community charts (`GET /api/v1/insights/community`, ADR 0153) come from two stored releases: the ratings by age and by division (`ratings_by_age`, `ratings_by_division`) are made once a month, and the other charts once a week. A third release has the two prediction charts, `live_predictions` and `upset_rate`. They are in the answer of `GET /api/v1/insights/predictions` instead (ADR 0164), where a withdrawn chart is null. They are made at most once a week, and only after at least 20 more matches. Withdraw a chart when its numbers are wrong, or when it shows something that ADR 0153 says must stay hidden. A chart that is only out of date is not wrong. Withdrawing the ratings by age or by division also ends every player's group standing by that detail (`GET /api/v1/me/insights/group-standing`, ADR 0168) until the chart comes back.

1. Note the chart's `released_on` in the answer. It decides when the chart comes back (step 4), and it is gone once the chart is withdrawn.
2. From a console on the `worker` component, run the command with the chart's name from the answer, such as `matches_by_month` (a chart of ratings, such as `rating_spread`, covers both singles and doubles):

   `python manage.py withdraw_community_chart matches_by_month`

   It deletes the chart's stored values. "No release has that chart." means there is nothing to withdraw.
3. Check that the chart is gone from the answer. If the log says "Could not clear a cached scope", the old answer can stay for up to 5 minutes, then it expires.
4. Fix the cause and deploy the fix before the next release, or the same chart comes back with it. When that is depends on the `released_on` from step 1:
   - A weekly chart from this week (from Monday, in UTC): next Monday at 05:05 UTC.
   - A monthly chart from this month (in UTC): the first of next month at 05:20 UTC.
   - A chart from before this week, or this month for a monthly one, because the run has not come yet or failed: the next daily run, at 05:05 UTC, or 05:20 UTC for a monthly one.
   - A prediction chart: as a weekly chart, but not before 20 new matches of both charts were recorded after the `released_on` day and replayed. A correction, or a match sent again for the same players and day, is not new. That can take weeks. There is no way to bring it back sooner.

   If the fix is not ready, withdraw the chart again after that release.

The other charts stay, and a week or a month that has a release gets no second one. A chart that shows a hidden group is a security bug: also follow [incident response](security/incident-response.md).

If the weekly charts are more than a week old, or the monthly ones are still from last month after 05:20 UTC on the first, look in the worker's runtime logs for "Community release task failed", with the error class. The task's name in the same log tells the weekly run from the monthly one. One chart that fails stops the whole release, so every chart of that release keeps its old date. The weekly run also makes the prediction charts, after the weekly release. It tries both, so one can have its new date while the other failed, and the task fails when either does. The log has one line for each error. An old date on the prediction charts alone is normal. The worker then logs "Too few new matches to release these charts again." each day. The last release stays until a run succeeds, and the tasks run again every day, at 05:05 UTC for the weekly charts and 05:20 UTC for the monthly ones.

### A staff member lost their two-factor method

A password reset never removes the TOTP or the passkeys of a staff member or a superuser (ADR 0158), so that someone with only their mailbox cannot open the admin. Most need nothing from you:

- With a second passkey: they sign in with it and remove the lost one in the app.
- With an authenticator app: while `ADMIN_REQUIRE_PASSKEY` is off, they sign in with a code and remove the lost passkey in the app.
- With a recovery code and the password: while `ADMIN_REQUIRE_PASSKEY` is off, they sign in with both and set up a new method in the app.
- With a security key that has no PIN: they set a PIN on the key. While `ADMIN_REQUIRE_PASSKEY` is off, they can also use a code.

While `ADMIN_REQUIRE_PASSKEY` is on, a code from an authenticator app or a recovery code still signs in to the app, but it does not open the admin. It can neither add another passkey nor remove the lost one. Only another passkey does that. Someone who has a passkey on the Account but cannot use any of them needs the steps below. Someone who lost only the authenticator app signs in with a passkey and replaces it in the app.

Someone who lost the method and the recovery codes is locked out. So is someone whose only passkey is lost while `ADMIN_REQUIRE_PASSKEY` is on. A person with console access then removes the lost method. This leaves the Account protected by its password alone until a new method is set up, so an attacker would ask for the same thing.

1. Check who is asking, on a call where you see and know the person, or face to face. Never act on an email or a message alone. If you are not sure, or the device was stolen rather than lost, first have a superuser turn off `is_active` on the Account.
2. Stay on the call, so they can set up the new method at once.
3. In a console on the `web` component, run `python manage.py shell` and type these lines one at a time, giving the staff member's address at the prompt. Use `"totp"` instead for an authenticator app. Write a reason that names nobody: it is stored in the audit log.

```python
from django.contrib.auth import get_user_model
from apps.accounts.passkeys import remove_lost_method
account = get_user_model().objects.get_by_natural_key(input("address: "))
remove_lost_method(account.pk, "webauthn", "Lost phone, checked on a video call")
```

It removes every passkey (or the authenticator app), and the recovery codes when no method is left, and ends every session of the Account. The person gets an email that says OPEN staff removed it, unless `is_active` is off or their address is not verified. If it was the last method, the other admins of the person's organizers and clubs get a security notice. An error means that nothing changed, and says why.

4. Have the person sign in to the app with their password (and a code, if they still have an authenticator app), set up a new method, and save the new recovery codes. While `ADMIN_REQUIRE_PASSKEY` is on, the new method must be a passkey, or the admin stays closed to them. If they lost the password too, they reset it by email first. If you turned off `is_active`, turn it on just before this step.
5. Check in the audit log that the Account has the `mfa.change` events you expect: `removed` with no actor and your reason, then `added` by the Account a moment later. If someone else added a method first, turn off `is_active` at once and follow [incident response](security/incident-response.md).

Two passkeys on different devices avoid all of this. So does a passkey and an authenticator app, but only while `ADMIN_REQUIRE_PASSKEY` is off. Before `ADMIN_WEBAUTHN_ORIGIN` is cleared, turn `ADMIN_REQUIRE_PASSKEY` off, or the deploy fails, and make sure that a superuser has an authenticator app: the admin then takes only codes.

Anyone with access to the hosting account can use the console, so they can reset any staff Account. Protect that access at least as well as the admin: a passkey or a security key, and recovery codes that are not only on the device that holds the passkey.

### Require a passkey for staff in the admin

With `ADMIN_REQUIRE_PASSKEY` on, the admin takes only a passkey (ADR 0158, #979). A code can be typed into a fake page, and a passkey cannot. It is off until somebody turns it on. Turning it on locks out every staff member who has no passkey, so check first.

Before you turn it on:

1. The release with this setting is deployed, and `ADMIN_WEBAUTHN_ORIGIN` is set in production.
2. Each staff member has added a passkey in the OPEN app, and has opened the production admin with it. Two passkeys on different devices are best, so a lost one locks nobody out.
3. "Staff without a passkey" on the Security tab of the Operations page is 0. Only a superuser sees it.
4. In a console on the `web` component, run `python manage.py check_staff_passkeys`. It changes nothing. It lists the active staff and superusers with the number of passkeys each has, and ends with an error when one of them has none or never used one. Do not go on until it ends without an error. A use that it counts may have been in the app, or a touch without a PIN from before the person was staff, which the admin refuses. So opening the production admin with the passkey (step 2) is the real check: ask each person.
5. Right before you turn it on, each staff member opens the passkey list in the OPEN app, removes any passkey they do not recognize, and compares the number with the command's line for them. Somebody with a phished password and code could have added one while a code was enough, and it stays trusted afterwards. If there was one, follow [incident response](security/incident-response.md). After any removal, do step 4 again: the passkey that is left may never have been used.

Before you make somebody staff, at any time, ask them to look through their own passkey list in the same way: their passkeys open the admin from then on. The command does not list them yet, so there is no number to compare.

The command names an Account only by a number. It is the number in the address of the Account's page in the admin: `<ADMIN_URL>accounts/user/<number>/change/`.

To turn it on:

1. Open the admin with a passkey, and keep that page open until the end.
2. Set `ADMIN_REQUIRE_PASSKEY=true` in the live app's variables, as in "A spec change" in `docs/deployment.md` ([Releases and deploys](deployment.md#releases-and-deploys)). This starts a deploy.
3. In a private window, open the admin's login page and enter your email and password. The page must then ask for the passkey, and never for a code. Use the passkey. The admin must open. If it does not, turn the setting off as described below.
4. Run the command again. It must say `ADMIN_REQUIRE_PASSKEY: on`.
5. Open a pull request that adds the variable to `.do/production.yaml`. The same pull request changes `default` to `spec` in its row of the table in `docs/environment-variables.md`, and adds it to `LITERALS` in `config/tests/test_app_spec.py`. The tests fail without both. The Deploy workflow does not read `.do/production.yaml`, but the two should agree, so the next person who compares them is not misled.

To turn it off, for example when nobody can open the admin, the quickest way is the App Platform console. It needs only access to the hosting account. The way in `docs/deployment.md` also needs `doctl`, a checkout, and the image digest from the last successful Deploy run's summary.

1. Compare the image digest in the live app's spec with the one in the summary of the last successful Deploy run. A change in the console deploys the spec as it is, so it must not name a release that failed or that nobody approved. If the two are the same, go on. If not, use "A spec change" in `docs/deployment.md` instead of step 2, with the digest from that summary and the corrected variable together. Skip its "roll back first": a rollback keeps the variables.
2. Edit the app's environment variables: set `ADMIN_REQUIRE_PASSKEY` to `false`, or remove it. If the app does not start because `ADMIN_WEBAUTHN_ORIGIN` was changed, correct that one too. Change nothing else. Saving starts a deployment.
3. When the deployment is live, a code opens the admin again for staff with an authenticator app.
4. If the variable is in `.do/production.yaml`, take it out again in a pull request, with its row in `docs/environment-variables.md` and `LITERALS`.

Staff whose only method is a lost passkey still need [the steps above](#a-staff-member-lost-their-two-factor-method).

Do not clear `ADMIN_WEBAUTHN_ORIGIN` while it is on. The app refuses to start without it, so the deploy fails in the `migrate` job and the release before it keeps serving. To repair that, follow the steps for turning it off, or put the origin back the same way.

### A scheduled job is late or failing

The Sentry issue "The scheduled job ... is late", or "is failing", comes from the `check-scheduled-jobs` task (#142, ADR 0169). It runs every 15 minutes and looks at every beat entry. The message names the entry in `CELERY_BEAT_SCHEDULE` (`config/settings.py`) and the time of its last success.

- "is failing": runs failed since then. The message says how many.
- "is late": no run has ended since then. Beat did not send it, its message expired before the worker was free, or the entry is turned off in the admin's periodic tasks. Entries that someone turns off are reported too.
- "since OPEN began to watch it": no success is known since that time. The entry is new, or the cache was cleared.

A job is reported when no run has succeeded for over an hour after one was due. So a rating replay that holds the worker for its 30 minutes raises no alert, even while it drops the runs of `send-due-webhook-events`.

The Tasks tab of the staff Operations page shows the same for every entry (step 4). It shows a failed run at once, as a warning. The alert waits until the job is overdue, because the next run may succeed. While beat is stopped, the page shows more and more entries as late, and no alert is sent for them.

1. For a failing job, find the task's own error in Sentry's issues or the worker's log (search for the entry's task name). Fix that cause.
2. For a late job, check the worker and beat (steps 2 and 4 above), then the entry in the admin's periodic tasks.
3. If the job should not wait for its next run, a superuser can select its entry in the admin's periodic tasks and use "Run selected tasks". If that run succeeds, it counts as a success of the job. The admin says that the task ran as soon as it is queued, so check the worker's log.
4. Resolve the issue in Sentry once a run has succeeded. Nothing resolves it by itself.

One stoppage adds one event a day to its issue. A later stoppage opens its own. When many jobs share one cause, such as a database that is down, each opens an issue. After the worker was down for over an hour in the early morning (UTC), each daily job whose run was missed is reported about an hour after the worker is back: run those by hand, or wait for the next day's run.

"The scheduled job ... could not be checked" means that the check itself failed for that entry. "The scheduled jobs could not be checked" means that the cache did not answer.

The check cannot report a stopped worker or beat, or its own entry turned off. The `worker-heartbeat` cron monitor covers the first two.

### A release is not complete

The Release tab of the staff Operations page (step 4) says "Migrations not applied", or that the web and the worker run different releases, or that the worker has not reported its release (#817).

For migrations that are not applied:

A failed `migrate` job is not the cause. It stops the deploy, so the old web still serves, and the old code counts 0. A count above 0 means that the code that serves now runs on a database without its migrations.

1. Load the page again. The count is kept for up to an hour, and a refresh shows the old one with its time.
2. Look at the last deployment on the app's Activity tab in App Platform. If it has no `migrate` job, the live spec lost the job: put it back (`.do/production.yaml`) and deploy again.
3. If the job ran and passed, it migrated another database than the one `web` uses. Compare the database that `DIRECT_DATABASE_URL` names on the job with the one that `DATABASE_URL` names on `web`. Correct the wrong one and deploy again.
4. If an older database was restored, deploy again. The deploy runs `migrate` on it.
5. Never run `migrate` from the `web` component. It has no rights to change tables.

For different releases, or a worker that has not reported:

1. Wait 5 minutes after a deploy. The worker reports with the task that takes the samples, every 5 minutes. A long task, such as a rating replay, delays it by up to 30 minutes. After a deploy that was abandoned, the warning clears itself within about 20 minutes: a process that still runs replaces another release's report once that is 15 minutes old.
2. Look at the last worker heartbeat on the Tasks tab. A late one means that the worker or beat is down: see step 2.
3. If the heartbeat is recent, compare the deployment of the `worker` component with the one of `web` on the Activity tab. Deploy the release again if the worker still has the old image.
4. If both have the same image, search the worker's log for "The release of the worker was not stored". It names the kind of error.

A release appears on every history chart of the Operations page as a line, at the time when the first web process reported it. It can take a little over an hour to appear on "Task runs by how they ended", on the charts of the Services tab, on the charts of the Requests tab for sign-in, server errors by area, 429 answers, and restarts, and on the chart of the Ratings tab for the wait for a live update. It takes a few minutes on "How busy the worker is" and the other charts of the Requests tab, until the next day in the 13-month range, and up to about 25 hours on "Audit Events by group", "Matches the engine refused in a live update", and most charts of the Matches tab. A rollback is a release too.

### An outside service is failing

The Services tab of the staff Operations page (#820) counts the calls that failed since the last one that worked. One or two are a warning, and three are a problem. The password check and the status checks are never more than a warning, because nobody outside OPEN notices them. One success makes the tile OK again. A service that OPEN rarely calls can stay on "Warning" for hours after one failure.

| Last result | What it means |
| --- | --- |
| Refused by the service | It answered, and said no (4xx). The key is wrong or has expired, or the request was bad. For email it can be one address that Resend refuses. Look here first, not at the status page |
| Rate limited | OPEN sent too many requests |
| Server error | It answered with an error (5xx), or with something OPEN cannot read |
| No answer in time | OPEN stopped waiting |
| Could not connect | The name was not found, the connection failed, or its certificate is wrong |

1. Open the service's own status page from its tile. If it reports an incident, wait: OPEN goes back to normal by itself.
2. If all services fail at once, the cause is OPEN's own network. Look at App Platform (step 2).
3. If only one service fails and its status page is fine, look at the settings of that service, above all at its key, and at the logs below.

- **Email (Resend):** search the worker's log for "Queued email". See [Emails are late](#emails-are-late).
- **Pictures (DigitalOcean Spaces):** search the web and worker logs for "A picture storage call failed" and "Could not sweep a stored picture". The line has the class of the error. The `PROFILE_PICTURES_*` settings hold the bucket and its key. If the bucket does not exist, only uploads and the daily sweep's listing count as failed: reading or deleting a picture there looks like a picture that is missing. A read or a delete that works sets the tile back to OK, so it can say OK while every upload fails. Look at "Pictures: calls by result" too. The deletes that tidy up after a failed upload are not counted.
- **Breached password check (Have I Been Pwned):** the tile says only "Working", "Failing", or "No calls in the past 7 days". The time of a call is not shown, because that is when somebody set a password. OPEN accepts new passwords without the check meanwhile. The web log says "The breached password check is unavailable" with the class of the error.
- **Push notifications:** all push services count as one, and the page does not say which one fails, because that describes players' devices. Look at their status pages: [Firebase](https://status.firebase.google.com/), [Mozilla](https://status.services.mozilla.com/), [Apple](https://developer.apple.com/system-status/), and [Microsoft](https://status.cloud.microsoft/). The worker's log has "Push to subscription" with the status code. A few subscriptions that are refused can turn the tile, as a few refused addresses can for email. If every push is refused, check `VAPID_PRIVATE_KEY` and `VAPID_SUBJECT`.
- **Status checks (GitHub):** see [The status page checks stopped](#the-status-page-checks-stopped).

"A service call was not counted" in a log is an error in OPEN's own code. The call itself went as usual. A gap in all charts of the tab means that OPEN could not count, not that a service was down.

### Sign-in failures or refused requests spike

The Security tab of the staff Operations page (#816) warns for 3 hours when OPEN refused at least 30 of one kind in one hour, and more than 3 times what is usual at that hour of the day. While nothing is known to be usual, any hour of 30 or more warns: in the first 10 days, and after a gap that leaves an hour of the day with fewer than 10 counted days. It warns only. These refusals mean that OPEN's checks and limits work. The question is why there are more of them.

| Count | What it means | What is normal |
| --- | --- | --- |
| Failed sign-ins | A wrong password, an address without an Account, or a refused passkey, at sign-in and when a player confirms the password again | Some in every hour with many sign-ins |
| Failed two-factor codes | A wrong code or passkey in the second step of a sign-in, or when somebody signed in confirms a code or a passkey again, as staff do in the admin | Few |
| Requests over a limit | A client sent more than OPEN allows | Few. One partner app or one shared network can cause many |
| Refused partner tokens | An app used a token or a secret that is wrong, expired, or without the scope | Few. An expired token in each hour is normal for some apps |
| Failed token exchanges | A caller with the MCP server's secret sent a player's token that does not work, or a request that is not valid. A token that only expired does not count | Few |
| Token exchanges without the server's secret | Somebody called `/oauth/exchange/` without the MCP server's secret, or with a wrong one. Any stranger can do that | Few, or the steady noise of scanners |
| Refused API tokens of AI assistants | Somebody called one of the reads of AI assistants with a bearer token that is not a live API token. Any stranger can do that. A token that ended counts too, and so does an assistant that sends its own token | Few. OPEN's MCP server gets a new token for each request |
| Refused outbound requests | OPEN was given a URL that it must not call, mostly for a webhook endpoint, or it did not find the host name | None or very few. A receiver that is gone counts again at each retry |
| Refused admin visits | Somebody signed in without the right to it opened an admin page | None or very few |

1. Look at the release lines on the charts. If the counts rise with a release, the release is the likely cause: a wrong form, a lost scope, or a new limit. See [Roll back a deploy](#roll-back-a-deploy).
2. Look at "Refusals by reason", which shows where it happens.
   - "Sign-in" and "Sign-in after too many failures" together with many failed sign-ins: somebody is trying passwords. The limits slow this down.
   - "Token or revoke request with a wrong client ID or secret" or "Access token unknown, expired, or malformed": often one app after it rotated its secret. The page shows only the old secrets that still work. To see whether one has just ended, open the Audit Events in the admin and look at those with the action `oauth_app.secret_rotate`: `overlap_ends_at` after the change is when the old secret was due to stop, and empty means that it stopped at once. It stopped sooner if a later `oauth_app.secret_revoke` ended it, which ended the app's tokens too, or if the app rotated again before that time.
   - "Partner requests": one app sends too much.
   - "Tokens of one AI assistant": all players of that assistant together reached its limit, so none of them can sign in or refresh until it ends. Raise `OAUTH_ASSISTANT_THROTTLE_PER_MINUTE` or `OAUTH_ASSISTANT_THROTTLE_PER_DAY` if the assistant simply has more players. If not, find out why. A moderator can suspend it, which disconnects all its players.
   - "Token requests of one player's AI assistant": one player's assistant asks too often. Nobody else is affected.
   - "Token exchanges for one player": the assistants of one player use the MCP server too often. Nobody else is affected.
   - "Reads of one player's AI assistants" or "Player search of one player's AI assistants": the same, one step later, when the server reads OPEN for that player. The player's own requests in the app have limits of their own, so the app still works for them.
   - "Token exchange without the MCP server's secret": see [The MCP server's exchange fails](#the-mcp-servers-exchange-fails).
   - "The host name was not found": OPEN's name lookup is failing, or the receiver of a webhook is gone. See step 3.
   - "The address is not public": somebody tries to make OPEN call an internal address. OPEN refused it.
   - "Staff without two-factor" as a reason: a staff member has no method that opens the admin. The admin gives nobody staff access without one, so the method was removed later, or the access came from a console. While `ADMIN_REQUIRE_PASSKEY` is on there is a third cause: the person got staff access with only an authenticator app, before it was turned on. The count "Staff without two-factor" on the same tab does not include those people. "Staff without a passkey" does.
     - They sign in to the OPEN app and set up an authenticator app or a passkey. While `ADMIN_WEBAUTHN_ORIGIN` is empty, only an authenticator app opens the admin. While `ADMIN_REQUIRE_PASSKEY` is on, only a passkey does.
     - If nobody knows why the method is gone, look at the Audit Events with the action `mfa.change`.
3. If most refused outbound requests say "The host name was not found", a failing name lookup is likelier than an attack. Each retry of a webhook event counts again, so a few events can make many. Look at the tries in the admin under "Webhook deliveries" (see [A partner says webhook events do not arrive](#a-partner-says-webhook-events-do-not-arrive)). When only some endpoints fail with `dns`, their receivers are gone or their DNS is wrong, and the partner fixes that. When the Services tab shows that OPEN cannot connect to other services either, the name lookup of App Platform is failing: check [DigitalOcean's status](https://status.digitalocean.com).
4. Many failed two-factor codes are the most serious sign: whoever sends them is past the first step. They have a password that works or a Google or Facebook sign-in, or they use a session that is already signed in.
5. If no release, no known app, and no failed name lookup explains it, or if a refusal seems to have been passed, treat it as a security incident: follow [incident response](security/incident-response.md).

The counts do not say who it was, on purpose (ADR 0165). Do not try to work it out from this page.

A gap means that OPEN has no count of that hour: the API or Valkey was down for the whole hour, or the worker or beat stopped for more than about 5 hours. The worker stores each hour after it ended, so when the worker or beat has stopped, the newest hours are missing too. When the API or Valkey was down for a part of the hour, or the cache was cleared in it, the count is there but too low. "A refusal was not counted" in the web or worker log is an error in OPEN's own code. The refusal itself worked as usual. The charts show the usual range once that hour of the day was counted on 10 days. The hours that the status judges are not in it. A spike at the same hour every day becomes usual after 2 or 3 days, and the warning then stops. The chart still shows it, so look there too.

If Valkey's certificate ends in less than 14 days, open a ticket with DigitalOcean. It runs the cluster, so OPEN cannot renew the certificate itself. Nobody has checked when DigitalOcean renews it. OPEN cannot connect to Valkey once it has ended.

### The MCP server's exchange fails

Only OPEN's own MCP server may call `/oauth/exchange/` (#945, ADR 0189). Three errors can come from it. Each means at least 30 in one hour, and, except for the second, more than 3 times what is usual at that hour of the day. There is one error for each hour, and each holds counts only. One never hides the other.

**"The MCP server's exchange fails far more often than usual."** The caller had the server's secret, and sent players' tokens that do not work (`invalid_subject_token`). Look for the cause in this order:

1. Did you suspend an assistant, or withdraw an approval, just before? Then these are its players' tokens, and they stop by themselves.
2. Is somebody sending junk to the MCP server? It asks OPEN about each token it gets. Look at the server's own log and request counts: many refused requests from a few addresses at the same time mean junk. Its own limits should stop that. No player is affected.
3. Does the MCP server's log show far fewer exchanges than OPEN counted? Then somebody else has the secret and tries tokens with it. Revoke it: see below.

**"The MCP server's exchange gets requests that OPEN does not know."** This is the most serious one: the caller had the server's secret, and junk cannot cause it. Roll back the MCP server's last release. If it had none, somebody else has the secret: revoke it.

**"Calls to the MCP server's exchange without its secret are far more frequent than usual."** Any stranger can cause this one. Check if an assistant still works:

- It does not: the MCP server has an old or a wrong secret. Change it, see below.
- It does: a stranger is calling. The limit by IP address holds them, and there is nothing to do.

**Change the secret.** In a console on production, run `python manage.py mcp_server_secret rotate`. It shows the new secret once. Put it in the MCP server's settings within an hour, when the old one stops. `python manage.py mcp_server_secret status` shows the times. Never paste the secret into an issue, a chat, or a log.

Do not run `rotate` again within that hour, unless the server already has the newest secret. At most two secrets work at a time, so a second rotation ends the oldest at once, and that may be the one the server still uses. The command says when this happened. Then give the server the newest secret at once.

**Somebody else has the secret.** Alone, it opens no player's data. Do all of this:

1. Run `python manage.py mcp_server_secret revoke`. It ends every secret and every token made with them at once, and no assistant works after it.
2. Suspend each approved AI assistant: in the list of Partner applications in the admin, select them, type a reason, and run "Suspend selected (ends their tokens)". This ends the tokens that the players' assistants hold. `revoke` alone does not.
3. Follow [incident response](security/incident-response.md), which says when and how to tell players.
4. When the cause is fixed, run `rotate`, give the server the new secret, and unsuspend the assistants. Each player then has to connect theirs again.

### The status page checks stopped

The Sentry issue "The status page checks look stopped", or "may have stopped", comes from the `check-status-page-runs` task (#544, ADR 0112). It runs every 15 minutes, only while `STATUS_CHECKS_ALERT_ENABLED` is on. The Release tab of the staff Operations page links here too (see below). The issue means one of three things:

- There was no successful check of the public status page for over an hour, so the page may show old results.
- OPEN could not read GitHub's public API for over an hour, so it does not know.
- One read failed when the last successful check OPEN knew of was already over 60 minutes old. For example, GitHub started a check nearly 50 minutes late, and then OPEN's next read failed. The page may be fine.

The end of the message says how the last read went. `ok` means the first of the three. `no successful run in the answer` usually means the newest runs all failed. Anything else, such as `status 403` (GitHub's request limit) or a timeout, means OPEN could not read it that time. "May have stopped" means OPEN has read no successful check at all since the time it names. That time is its own first failed read, not the time of a check.

1. Open the [Uptime CI runs](https://github.com/openpickleball/status/actions/workflows/uptime.yml). If a run succeeded in the last few minutes, the page is fine. Look at [GitHub's own status](https://www.githubstatus.com), and wait for the next run of the task.
2. If the runs stopped, start the timer by hand: see ["The check timer"](https://github.com/openpickleball/status/blob/main/docs/operations.md#the-check-timer) in the status repository's `docs/operations.md`.
3. If runs start but fail, read the newest run's log. Only a run that succeeds counts.
4. Resolve the issue in Sentry once a new check has succeeded. One stoppage can open two issues (see below): resolve both.

Each run of the task that names the same last check adds an event to the same issue, and a later stoppage opens its own. One stoppage can open two issues when OPEN could not read GitHub for part of it: the first names the last check OPEN knew of (or says "may have stopped" when it knew of none), and the second, once a read works, names the real last check. The task runs on OPEN's worker, so it cannot alert while OPEN's worker or beat is down. The App Platform alerts and Sentry Crons cover that.

The Release tab warns when the last successful check that OPEN knows of is over 90 minutes old, or when OPEN knows of none. It reads the time that the task keeps, for 2 hours after the task's last run. So it also warns when OPEN's own task did not run, and then Sentry has no issue from it. If Sentry has an issue, follow the steps above. If not:

1. Look at when `check-status-page-runs` last succeeded, on the Tasks tab. If that is over 15 minutes ago, see to the worker and beat (step 2 of the checks at the top).
2. If the alert was just switched on, the cache was just cleared, or the worker or beat has just come back, wait 15 minutes for the next run.
3. If the task runs and the warning stays, search the worker's log for "Status page alert: the runs could not be read". It gives the reason. The Sentry issue follows after about an hour.

### The web server is slow, failing, or full

The Requests tab of the staff Operations page links here when many requests end in a server error, when the web processes are busy at least 80% of the time (a problem from 90%), when a request ran over the time limit, or when the web counted nothing. It judges about the past 15 minutes. The sign-in area has its own limit, because its number of requests is not shown (ADR 0165, OD32).

**Server errors.**

1. Look at "Server errors by area" and at "Most server errors" on the tab: they name the area and the operation. In the second one, "other" is an address outside the API, such as the admin. It leaves out the sign-in area, so for an error there go to step 2.
2. Open the newest issues in Sentry (step 3), or search the web's log for the errors and their request IDs (step 2).
3. If they began at a release line in the charts, deploy the release before it: see docs/deployment.md, "Releases and deploys".
4. If Postgres or Valkey is down, start with [Common causes](#common-causes).

**The web processes are full.** Each process handles one request at a time. When all are busy, the next request waits, and players see a slow app. "Most requests at once" shows how many were in use, and of how many.

1. Look at "Most requests over a second". One operation that leads the list points at a slow query. The p50 and p95 charts show it by area only. Look for the operation in Sentry, look at the locks and the connections on the Data stores tab, and look at the CPU of the cluster in the DigitalOcean console.
2. Look at the charts "Requests per minute by result, without sign-in" and "429 answers by area, without sign-in". Many more requests than usual, with many 429 answers, are one client that asks too much. Its requests are limited already.
3. If the traffic is real and stays, raise `WEB_CONCURRENCY` when the memory allows it, or choose a larger size for the `web` component.

**Requests over the time limit.** gunicorn stops a process whose request runs for more than 30 seconds, and starts a new one. The player gets an error.

1. Search the web's log for "WORKER TIMEOUT" at that time. The line "Error handling request" just after it names the address and holds the traceback, which shows where the request was stuck.
2. Look at the longest open transaction and the locks on the Data stores tab. A request that waits for a lock ends this way.

**Restarts.** A restart without a timeout is a process that ended by itself, most likely for lack of memory. Look at the memory of the `web` component (step 2). The start of a deploy is not counted as a restart.

**The web counted nothing.** If the page opens, the web works, but its counts do not reach Valkey.

1. Search the web's log for "The counters were not written" and "The counters were slow". Valkey failed or was slow: see [Common causes](#common-causes).
2. "The requests were not counted" is an error in OPEN's own code. The requests themselves were answered as usual.
3. Without any of these lines, restart the `web` component in the App Platform console. Until then nothing else is wrong: counting a request never holds up its answer.

### A data store is filling up

The Data stores tab of the staff Operations page links here when the disk of Postgres, the connections to it, or the memory of Valkey is at 80% (a warning) or 90% (a problem) of its limit, or when a transaction of OPEN's own has been open for over an hour. The DigitalOcean alerts for the disk and the memory start at 80% too.

**The disk of Postgres.** A full disk stops every write, so act on the warning.

1. Look at the disk in the cluster's Insights in the DigitalOcean console. It holds more than the database, so it can be much fuller than the tab says. If it is, the rest is the write-ahead log and other files of Postgres: ask DigitalOcean's support about them.
2. On the tab, look at the growth and at the largest tables. A table that grows much faster than the matches and players do points at a cleanup task that stopped: check "Scheduled tasks" on the Tasks tab.
3. Add storage to the cluster in the console. Then set `OPERATIONS_POSTGRES_DISK_GIB` to the new size in the app's live settings and in `.do/production.yaml`.

Never delete rows by hand to make room. The match ledger and the audit log are append-only.

**The connections to Postgres.** The app connects through the pool, which holds a fixed number of connections.

1. Look at "Connections by state". Many "of another database user" are a person or a job that connects directly, such as a restore or a backup. End what is not needed.
2. Many "idle in a transaction" with a long open transaction point at a stuck process. See the next part.

**A transaction that stays open.** While it is open, Postgres cannot clean up the rows that changed since, and a migration may have to wait for it. The warning is about the web, the worker, beat, or a console that somebody opened on one of them. The migrate job, a backup, or a person who connects to the cluster directly is another database user, and OPEN cannot see their transactions.

1. Look at "Running now" on the Tasks tab. No task may run for an hour.
2. Ask whether somebody has a console open in App Platform, and close it.
3. If the worker or the web is stuck, restart that component in the App Platform console. That ends its transactions.

**The memory of Valkey.** It holds the cache, the Celery queues, and the counters. When it is full, Valkey removes keys or refuses writes, and a refused write means that tasks are not queued.

1. Look at "Queues" on the Tasks tab. A stopped worker lets them grow: see [Common causes](#common-causes).
2. Look at the chart of removed keys. "evicted" above zero means that Valkey made room by removing keys that were still in use.
3. If the queues are short, choose a larger plan for the cluster in the console. Then change `OPERATIONS_VALKEY_MEMORY_GIB` as above.

### Common causes

- Readiness fails on `database`: the managed Postgres cluster or its pool (`open-pool`) is down or full. Check the cluster in the DigitalOcean console.
- Readiness fails on `database` with `QueryCanceled` in the log: the check's query ran past its 2 second bound (ADR 0088), so Postgres is up but slow. Check the cluster's CPU, connections, and long-running queries.
- The app does not start, and the log names `DATABASE_URL`, `DIRECT_DATABASE_URL`, or `REDIS_URL` with "does not require TLS", "does not use TLS", or "has no password": the URL lost its `sslmode=require`, its `rediss://`, or its password (ADR 0087). Check the variable in the App Platform console; the bound values meet the rules. `DIRECT_DATABASE_URL` is set on the `migrate` job only, so its errors appear in that job's log and fail the deploy.
- The app does not start, and the log names `DATABASE_URL` or `DIRECT_DATABASE_URL` with "sets host" (or `hostaddr`, `service`) or "query option whose name is not a plain lowercase option name": the URL's query reroutes the connection or has a padded option name (ADR 0087). Remove it from the query.
- The `migrate` job fails, and the log says `DATABASE_POOLED` is on but `DIRECT_DATABASE_URL` is empty: the job lost its `DIRECT_DATABASE_URL`, so it would have migrated through the pool (#103). Set it on the `migrate` job as `${pg.DATABASE_URL}` (docs/deployment.md, "App Platform"), then deploy again. In a web console, which has no `DIRECT_DATABASE_URL`, the read-only `migrate --check` and `migrate --plan` are refused the same way: add `--database default`.
- The app does not start, and the log says `DATABASE_POOLED` is false but `DIRECT_DATABASE_URL` is set: the two contradict each other (ADR 0038). Set `DATABASE_POOLED` to `true` or leave it empty.
- The app does not start, and the log says to unset `PGHOSTADDR`, `PGSERVICE`, or `PGSERVICEFILE`: one of libpq's variables is set, which could reroute the connection (ADR 0087). Remove it from the environment.
- Requests fail with `permission denied for table`: most likely the grants file has not been run (or not since the first migrate), it was run by a role other than the database's owner `open` (it now refuses that), or a table was created by a role other than `open`, so `open`'s default privileges did not cover it. See [Data store access](runbooks/data-store-access.md), section 3.
- Readiness fails on `cache`: the managed Valkey cluster is down. The broker is the same Valkey, so tasks stop too. Sign-in, `/oauth/`, and nearly every API operation answer 503 with code `unavailable` and `Retry-After: 30`, because OPEN cannot count their limits, and never skips one. A Google or Facebook callback goes back to the web app with `error=unknown`. The runtime log has "The cache did not answer" with the error's type: `ConnectionError` means that Valkey refuses connections, `TimeoutError` that it hangs, and `AuthenticationError` that the password in `REDIS_URL` is wrong, such as after a rotation. Waiting does not fix a wrong password: correct `REDIS_URL` and deploy. Another type names its own cause, such as `BusyLoadingError` while Valkey loads its data after a restart. A hung Valkey holds each request for 2 seconds, and with two web workers the whole API becomes slow. When readiness keeps failing, App Platform stops sending traffic to `web`, and clients can get its own error page instead. The answers are normal again as soon as Valkey is back: nothing needs a restart. After a hang, a sign-in or a password reset can still get a 429 for up to 10 seconds: Valkey then runs the commands that were waiting, and one of them takes allauth's lock. If the answers are a 500 and not a 503, Valkey answers with an error, such as when it is full (see [A data store is filling up](#a-data-store-is-filling-up)).
- The heartbeat is late but the web is fine: the `worker` or `beat` component stopped or is restarting. Check its Insights and runtime logs.
- Many tasks wait in a queue, or emails and webhook events are both late, while the heartbeat is recent and the worker reads the queue: the one worker process is busy with a long task or a backlog. "Running now" on the Tasks tab shows the task and for how long it has run, and "Task runs" shows which tasks run most and longest. The Queues table on the Tasks tab reads the queues live, so watch there if the number shrinks. The Tasks waiting chart has a gap while a long task runs, because the same worker takes its samples. After a stopped worker is back, the chart shows the backlog only if it lasts until the next sample. If the number shrinks, wait. If it still grows after 30 minutes, the longest a replay may run, look in "Task runs" for a task that runs again and again, and at the worker's logs, CPU, and memory (step 2).
- Many scheduled tasks are late at once on the Tasks tab, and the worker answers: beat is stopped, or beat or the worker came back a moment ago. The page still shows them as late until the next run of `check-scheduled-jobs`, up to 15 minutes later. If no worker answers, the worker is stopped.
- Runs that never finished, on the Tasks tab: the worker's process was killed. One at the time of a deploy is normal. When the same task never finishes again and again, look at the worker's memory (step 2) and at the task's time limit.
- Tasks wait in a queue with "no worker": the worker runs without that queue in its `-Q` list, or is not running.
