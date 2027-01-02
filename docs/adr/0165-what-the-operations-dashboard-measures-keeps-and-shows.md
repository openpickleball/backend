# 0165. What the operations dashboard measures, keeps, and shows

- Status: Accepted. #804 built the store, the registry, the two tasks, and the read function. #805 built the chart components. #806 built the overview, the tabs, and the refresh. #807 built the counters of the worker and the Tasks tab. #817 built the release markers and the Release tab. #820 built the Services tab. #809 built the Data stores tab. #816 built the Security tab. #808 built the counters of the web and the Requests tab. #814 built the Activity tab. #812 built the Ratings tab. #815 built the Totals tab. #813 built the Matches tab. #811 built the Delivery tab. The other panels follow in their own issues
- Date: 2026-12-26
- Amends: [ADR 0066](0066-staff-operations-page.md) (the Operations page also shows stored history, and counts of records need a permission), [ADR 0049](0049-flag-unusual-submissions.md) (#813: staff with `matches.view_match` also see the unusual submission flags as daily totals of OPEN by rule)
- Amended: 2026-12-27, by the owner's decision on #805 (Chart.js draws the line, area, and bar charts; see OD28 and Alternatives considered), and by the owner's decision on #806 (HTMX updates the pages; see OD33)
- Amended by: [ADR 0169](0169-open-reports-its-own-late-scheduled-jobs.md) (OD20: no entry but `worker-heartbeat` has a Sentry cron monitor, and OPEN reports late or failing jobs itself)
- Amended by: issue #933, 2026-12-30 (OD18: the cache's own timeouts are 2 seconds, not 5, which is still too long for a counter, see [ADR 0030](0030-api-throttling.md))

This answers issue #803, the first step of epic #802.

Amended in place on 2026-12-29, by the owner's decision on #711: the pilot reset is withdrawn ([ADR 0152](0152-pilot-reset-recreates-the-database.md)), so the history is kept, not erased.

The dashboard measures services, never people. It needs no change to the Privacy Policy or the Terms, no new service, and no added hosting cost.

## What the owner chose

The owner made these four choices on 2026-12-26.

| Question | Choice | What was not chosen |
| --- | --- | --- |
| 1. May OPEN count requests, tasks, and records as totals, while the Privacy Policy says it adds "no tracking or analytics of its own"? | Yes, inside the rules below. A total says how a service is doing, not what a person did | Dropping the Requests, Activity, and Security tabs |
| 2. How long is history kept, and where? | In OPEN's own database: 30 days in detail, then one row a day for 13 months. At most about 515 MB of the 10 GiB disk (an estimate; measured after building, about 760 MB at the limit and 11 MB with the first series, see Consequences) | Keeping less saves little disk and loses the comparison with last year. Keeping it outside the database adds a company or loses it on a cache clear |
| 3. What may moderators see? | Service health, like all staff, as today. A count of records shows only to staff who may already open those records in the admin. With few players, a quiet hour with one email hints that somebody signed up or signed in, but never who | Showing everything to all staff tells moderators things their role does not need. Hiding service health means only the owner can tell that something is down |
| 4. Who sees the Security tab (failed sign-ins, refused requests)? | Superusers only | A permission of its own, for one trusted person who is not a superuser. It can be added later |

## Context

The Operations page (#141, ADR 0066) shows current values and keeps none, so it cannot show a trend. Charts need stored history, and history needs rules on what is kept, for how long, and who sees it.

What limits the design, checked in the code on 2026-12-26:

- **One worker runs one task at a time** (`--concurrency 1`). A full replay, or reading a results file, may take up to 30 minutes (`time_limit=1800`). Nothing else runs on the worker meanwhile.
- **Every component has 0.5 GB of memory.** The database has 1 GiB of memory and starts at 10 GiB of disk. Valkey has 1 GiB and holds the cache and the task queues.
- **Valkey can lose data.** A cache clear empties it, queued tasks included. When it is full it drops keys that have an expiry (`volatile-lru`).
- **The Content Security Policy** (ADR 0040) allows no inline script, no inline style, and no other host.
- **Moderators hold** the permissions to view matches, players, Organizers, their reports and verification work, partner applications and their reviews, picture reports, and webhook deliveries. They do not hold `audit.view_auditevent` or `accounts.view_user`.

## Decision

Each rule has a number, so code and tests can name it (`test_od3_...`). A number is never reused. "Metric" means one named measurement. "Series" means one metric with one of its labels, such as the length of the `email` queue.

### What may be measured

**OD1. A sample is a number.** It holds a metric name, at most one label, a time, and a number. There is no text field.

**OD2. Names and labels come from code.** Each metric lists its allowed labels in a registry. The list may be built from code when OPEN starts, such as queue names, task names, the API's `operation_id` values, or OPEN's own table names. It is never built from a request, a row, or an answer from another service. A name or label that is not on the list is refused, or counted as `other` where the metric says so.

**OD3. Nothing that identifies anyone or any record.** Never a name, email address, OPEN Code, row id, IP address, location, user agent, path as requested, typed text, host name, or partner application, nor a hash of any of them. This covers samples, cache keys and values, logs, and pages.

**OD4. Nothing that follows a person.** A counter takes a metric, a label, and a number, and nothing else. So it cannot count different people, only events. No metric reads `last_login`, a session, or a device.

**OD5. Requests are counted by area, not by screen.** The areas are app API, partner API, sign-in, public, admin, and other. The `operation_id` is used only for server errors and slow requests. Ordinary requests for each operation are not counted, because that would show which screens players open. The sign-in area has its own limits (OD32), and is never split into sign-ins, sign-ups, or resets. Sign-in refusals are on the Security tab only, where they may be split by the name of the limit or check that refused them.

**OD6. No breakdown of players.** No count is split by age, gender division, place, club, or rating, and none is about players under 18. Counts by singles or doubles are allowed.

**OD7. Audit Events are read by action and time only.** Every `AuditAction` belongs to one fixed group or is on a short list that is left out, of group totals too. Left out are `player.underage_remove`, which counts children, `session.end`, which is about sessions, and `account.delete` and `social.signup`, which would show daily what OD8 shows weekly.

*Amended 2026-12-30 (#814):* `organizer.name_remove` is left out too, as the fifth. Only an Account deletion and the removal of an under-13 player write it, so its count would be one of those. An action that is written only during something left out is left out as well.

*Amended 2026-12-30 (#815):* `account.delete` and `player.underage_remove` are counted together, as one number for each week that nothing splits. Both delete an Account. With `account.delete` alone, the Accounts of last week, plus the new ones, minus the deletions, minus the Accounts of now would leave exactly the removals of children. In one number nobody can tell them apart. The page says only that deletions also hold Accounts that a moderator removed. Both actions stay out of every daily count and every group.

**OD8. Coarser times for counts of records.** Service metrics may be sampled every 5 minutes. A count of matches, uploads, deliveries, reviews, or refusals on the Security tab is hourly at the finest. Audit Events and totals of rated players, Organizers, Clubs, Events, and partner applications are daily. Totals of Accounts and Players, new Accounts, and Account deletions are weekly, because the difference between two daily totals shows the day somebody joined or left.

*Amended 2026-12-30 (#815):* a total on the Totals tab that an Account deletion moves, up or down, is weekly. This is about that tab only. A deletion also closes or deletes reports and writes other Audit Events, so it can move the numbers of the review queues and the counts of Audit Events. OD7 and the hourly and daily limits above govern those. On the Totals tab, the totals of partner applications are weekly, not daily, because a deletion closes the open production requests of the owner's apps. Linked apps, profile pictures, and pictures waiting to be deleted are weekly because a deletion moves them too. The one exception is the number of data exports that wait and the age of the oldest, which stay hourly. They are there to show a stuck build, which a weekly number would show days too late. A deletion moves them only while the Account's own build still waits, and only people with `accounts.view_user` see them.

**OD9. Ratings.** Only counts, times, sizes, versions, and config fingerprints, taken from stored rows or the engine's own output. Versions and fingerprints are read from the rows that hold them, never copied into a sample. No player's rating and no spread of ratings. The tab says that these are demonstration ratings.

**OD10. When in doubt, leave it out.** A panel that cannot be built inside these rules is not built, and its issue says so.

**OD32. All staff see no count that is mostly sign-ups or sign-ins.** They see only whether that work goes well. The count itself is shown daily at the finest and needs `accounts.view_user`. Today this covers:

- **The sign-in area (#808).** All staff see its server errors, and p50 and p95 by the hour. They do not see how many requests it had, or the counts behind p50 and p95. The total of all requests leaves this area out and says so, or it could be worked out.
- **Email (#811).** All staff see one total of emails sent, failed, and retried. The split by group is limited, because the account group is mostly sign-up and sign-in email.
- **The breached-password check (#820).** Its tile shows only working, failing, or no calls in the past 7 days. It shows no time of the last success, because that is when somebody last set a password.
- **Database tables (#809).** Each table shows its size. Rows waiting for cleanup are one total for the database, because each sign-in leaves one in the accounts table.

Totals that mix many kinds of work, such as all emails, stay open to all staff. The Privacy section says what they can still hint at.

### Where it is stored

**OD11. In OPEN's Postgres,** in two tables, samples and daily rows. Backups already cover them. They have no foreign key to any other table.

**OD12. Releases need a third, small table.** A commit or a version is text, so OD1 does not fit it. A marker holds a kind from a fixed list, a time, and a value that must look like a commit hash or a version number. The issue that shows releases (#817) adds it. Other events on a timeline, such as replays, are read from the rows that already record them.

### How long it is kept

**OD13. Samples for 30 days, daily rows and markers for 397 days,** which covers any 13 months. A daily task turns each finished UTC day into daily rows, then deletes old samples. It never deletes a day it has not turned into daily rows, and it catches up on days it missed.

**OD14. A limit on the number of series:** 200 every 5 minutes, 1,000 every hour, and 1,400 in the daily rows. A test fails when the registry goes over. Raising a limit needs a new estimate in the pull request.

The issue guessed about 100 series. The panels as written need more: roughly 140 every 5 minutes, and up to about 850 every hour. The two rankings of about 160 API operations are 320 of those, and most of their rows are never stored (OD21). Sizes were measured on Postgres 18 with made-up rows, indexes included:

| Kept | Rows | Disk |
| --- | --- | --- |
| 100 series, every 5 minutes, 30 days | 864,000 | 143 MB |
| The limit: 200 every 5 minutes and 1,000 every hour, 30 days | 2,448,000 | 405 MB |
| The limit: 1,400 daily rows, 397 days | 555,800 | 109 MB |

At the limit that is about 515 MB, 5% of the smallest disk. The tables as built take about 760 MB at the limit, and about 11 MB with the first series (see "Size as built" under Consequences). On a development computer, reading a week of 5-minute samples for 24 series, or 13 months of daily rows for over 100, took under 20 ms.

### How a sample is taken

**OD15. One task, every 5 minutes,** on the `default` queue. Its message expires before the next one is sent, so runs never pile up. A run takes the hourly and daily metrics that are due too. The whole run has a time limit of 90 seconds, because everything else waits for it. Each database check keeps ADR 0066's 2 second limit.

**OD16. One sample for each series and time.** Times are rounded down to the 5 minutes, hour, day, or week. Daily and weekly metrics go straight into the daily rows. A database constraint enforces it, and a second run changes nothing.

**OD17. Each collector stands alone.** One that fails stores nothing, logs its name and the exception class, and does not stop the others.

**OD18. Counting never breaks or holds up the work it counts.** Requests and tasks add to counters in Valkey, one set for each 5 minutes, on a connection of their own. The cache's own timeouts are 5 seconds, which is too long here. A counter waits at most 0.25 seconds. After a failure that process stops counting for 30 seconds. Every error is swallowed and logged by class. The counters expire after 6 hours. (Amended 2026-12-31, #811: the emails of each UTC day by group are kept in Valkey until 3 days after that day, because that number is daily.) (Amended 2026-12-31, #955: the count of the emails of a UTC month, and the claims of its alerts, are kept until 45 days after the month's start. The claim of a day's alert about refused emails is kept until 3 days after the day's start.)

**OD19. The engine snapshot is loaded at most once an hour.** The count and age of unrated matches need it, as on today's page. Each live rating update already loads it on the worker, so this costs about one more update an hour. The page itself never loads it, not even when it opens. Between those runs, the cheap check behind the public rating status (ADR 0069) shows every 5 minutes whether ratings are late. The hourly check has to change when #703 replaces the snapshot.

**OD20. Neither the sampling task nor the daily one has a Sentry cron monitor,** like every entry but `worker-heartbeat` (ADR 0169), which runs every 5 minutes on the same queue. An error in either task still reaches Sentry, and so does a run that is late.

### What a gap means

**OD21. A missing row is a gap, never zero.** A row is missing only when its metric was due: every 5 minutes, hour, day, or week. Zero is stored as zero. A chart breaks its line at a gap. A ranking is the one exception: it stores no zeros, and is never drawn as a line.

**OD22. A long task leaves a gap in some charts only.** While a replay holds the worker, nobody reads the queue lengths, so those have a gap: up to about 30 minutes, or more when long tasks follow each other. Requests and tasks are still counted in Valkey, and the next run stores them at their true times. If the worker is down for more than 6 hours, the oldest of these are lost too.

**OD23. A lost counter is a gap too.** All the counters of one kind of process for one 5 minutes are one key, and that key also says that counting was working. Health checks set that mark for the web, without being counted. For the worker, its main process sets it, because that process keeps running while a long task holds the other one. So quiet times and long tasks have a key. A key that is there with no number for a series means zero. No key means a gap, whether the cache was cleared, Valkey dropped the key, or nothing could reach it. An hour adds up the keys it has, and is a gap only when it has none, so one lost key never hides a failed task. A partial outage makes a count too low, and that is accepted.

**OD24. A partly sampled day says so.** Each daily row stores how many samples it holds. A day with under half of them is marked as incomplete. Rankings store no zeros, so they get no such mark.

**OD25. Old data is a warning.** When the newest sample is over 15 minutes old, every tab says so. That is the limit the worker heartbeat already uses.

### Who sees what

**OD26. Every metric names who may see it:** all staff, one existing admin permission, or superusers. There is no default, so a metric cannot be registered without one. A metric that counts records names the permission that guards those records in the admin. A record with no admin page uses its own view permission. Work OPEN does itself, such as tasks run, emails or webhooks sent, and how many endpoints are resting or failing, is service health. So all staff see how often each task ran, even a task that runs once for each results file or data export. Finding a failing task needs that, and it names nobody. A tab, chart, or overview tile that a staff member may not see is left out, and its address answers 403.

| Area | Who sees it |
| --- | --- |
| Requests, Tasks, Data stores, Hosting, Services, Delivery, Ratings, Release, backups | All staff |
| When each database table was last cleaned up (#809) | `accounts.view_user` |
| Counts of provisional ratings and unrated matches, on the Ratings tab | All staff, as today |
| Matches, uploads, disputes, bulk voids, and the total of counted matches wherever it shows | `matches.view_match` |
| Each review queue | The permission that guards its admin list. A queue of reports is also hidden from a viewer it may hold a report about (see #814 below) |
| Audit Events, their counts by group and by action, and the timeline entries read from them | `audit.view_auditevent`. The other rows of this table do not apply to these counts, whatever an action is about, such as a data export: who holds this permission can read every event in the admin |
| Totals of Accounts, new Accounts, deletions, data exports, and the counts OD32 names | `accounts.view_user` |
| Totals of Players, rated players, settled ratings, and profile pictures, on any tab. Pictures waiting to be deleted are in it, those of Clubs too | `players.view_player` |
| Totals of Organizers, Clubs, Events, partner applications, webhook endpoints, and the endpoints that are on or that OPEN turned off (#811) | The view permission of that record. Linked apps count as partner applications |
| Security | Superusers |

This changes today's page in one way. All staff now see its moderation counts. After this, staff without the matching permission do not. The Moderator group holds every one of them.

**OD27. The admin's rules stay** (ADR 0045, ADR 0158): active staff with two-factor (only a passkey while `ADMIN_REQUIRE_PASSKEY` is on), 404 for a signed-in Account that is not staff, GET and HEAD only, and `no-store`. The time limit on an admin session runs from the last two-factor step, so refreshing the page does not extend it. A refresh must also not move the session's "last seen" time, which today moves at most once an hour. Looking at the dashboard writes no Audit Event.

### Charts

**OD28. Chart.js draws the line, area, and bar charts** (amended 2026-12-27, #805). Django templates draw the rest: status tiles, meters, the heatmap, and the event timeline, as HTML or SVG with colors from a static stylesheet.

- **One pinned file, from OPEN's own static files,** with its version, license, and checksum recorded. It loads on the Operations pages only, never from another host.
- **The Content Security Policy does not change** (ADR 0040). Each chart's data is in a JSON block in the page, and one static script of ours reads it. There is no inline script or style.
- **Every chart has a text summary and a table view from the server.** Chart.js draws on a canvas, which a screen reader cannot read. Without JavaScript the charts do not draw, but the summaries, tables, tiles, and meters still work.

**OD29. Fewer points on longer ranges.** A line shows 24 hours in 5-minute steps, 7 days in hours, 30 days in 4-hour steps, and 13 months in days. Each metric says how its samples combine: added up, average, last, or highest. Queue lengths and ages use the highest, so a short spike does not disappear.

**OD30. Response times are stored as counts in fixed ranges,** not as p50 and p95, because percentiles cannot be combined later. The page works p50 and p95 out from the ranges and says "about".

### Page updates

**OD33. HTMX updates the Operations pages** (added 2026-12-27, #806). The server sends HTML made by Django templates. HTMX puts a new tab or time range in the page, and asks for the page again every 60 seconds.

- **One pinned file, from OPEN's own static files,** with its version, license, and checksum recorded. It loads on the Operations pages only.
- **The Content Security Policy does not change** (ADR 0040). HTMX's own inline styles and its use of eval are turned off, so no `hx-on` attribute and no trigger filter is used.
- **The browser keeps no copy of a page.** HTMX's history cache is off, so Back loads the page from the server. HTMX still keeps the current address for the browser tab.
- **Every tab and time range has its own address** and works as a plain link without JavaScript.
- **A part of a page follows the same rules as the whole page** (OD26, OD27). A refresh after the admin session has ended gets 403, never a redirect to the login page: the browser would follow it, and that request would move the session's "last seen" time.
- **A refresh repeats no expensive check.** The worker inspection runs on a page load only. A refresh shows the last result, kept in the cache for an hour, with its time.

### Outside services

**OD31. Opening the page asks no outside service.** Only the worker does, through `apps/outbound_http`, and only for the panels below. No request sends anything about a player, an Organizer, or a partner.

| Panel | Asks | What is sent |
| --- | --- | --- |
| Hosting (#810) | DigitalOcean, which already runs OPEN | A read-only metrics token, OPEN's own app or cluster id, the component name, and a time range |
| Release (#817) | The web app's own site, for a small public version file | Nothing beyond the request |
| Release (#817), the status check time | Nobody. It reads what the alert of #544 already stored from GitHub | Nothing |
| Security (#816), certificate dates | Nobody. They are shown only where OPEN can already read them | Nothing |
| Services (#820) | Nobody. It records the result and time of calls OPEN already makes | Nothing |
| Backups (#821) | Nobody for now. Listing backups needs a wider token, which the owner has not agreed to | Nothing |

The owner agreed to the metrics token on 2026-12-24 (#810). Which DigitalOcean API it uses is settled there and added to this record. With no token, the tab shows links.

## Privacy

Checked against **version 31** of the published [Privacy Policy](https://openpb.org/privacy/), effective January 30, 2027, read on 2026-12-26. It says:

- "OPEN adds no tracking or analytics of its own."
- "We collect only what we need to record your matches and run OPEN."
- "OPEN uses no tracking or advertising cookies, and adds no analytics of its own."
- "OPEN's server logs and error reports are kept for 30 days. We keep personal data, such as your name or email address, out of them."

No change is needed, for these reasons:

- **Nothing new is collected about anyone.** Totals of records come from rows OPEN already holds and the policy already describes. The new counters hold no person, so there is nothing to look up, export, or delete.
- **It is not tracking.** OD4 and OD5 rule out following anyone or measuring what people use.
- **Keeping totals for 13 months does not stretch the 30 days for logs.** A sample is not a log line, and holds no personal data.
- **No new company receives data.** OD31 sends nothing about people.
- **The published pages do not change.** No number here becomes public (ADR 0112).

Two places need care while OPEN has few players:

- **Weekly totals.** A weekly total of one new Account or one deletion can point at a person for staff who know who joined. So totals of Accounts, new Accounts, and deletions are weekly and need `accounts.view_user`, and those staff can already see when each Account joined. Moderators may see the weekly total of Players, and can already open the list of players.
- **Mixed totals and task runs.** One email sent in a quiet hour is probably a sign-up, a password reset, or a new sign-in. A run of the export task means somebody asked for their data. All staff can see that it happened, but not who it was. Hiding this would mean hiding whether email and tasks work. It fades as OPEN grows, and is part of choice 3.
- **How busy the web is (#808).** The share of time in use and the most requests at once cover every area, the sign-in area too. Next to the number of the other requests, staff could make a rough guess at how much of the time went to sign-ins. It is not a count: one slow request weighs as much as many fast ones, and health checks are in it. It stays, because a page that left some requests out could not show that the server is full.

## Left out on purpose

| Left out | Why |
| --- | --- |
| Active, returning, or lost players | It needs a record of who came back. That is tracking |
| Sign-up funnels, screens opened, time spent, requests for each operation | They measure what people do in the app. That is analytics |
| Any view of one player | The dashboard is about services. Staff who need one player's details use the player's admin page, under its own rules |
| Sign-in history, sessions, devices | They describe people's habits. Refused sign-ins are counted as totals, for superusers |
| Players by age, gender division, place, or rating, and anything about players under 18 | A small count can point at one person. Community stats have their own rules (ADR 0153) |
| Partner applications, endpoints, or moderators by name | It would be a report on a partner or a person |
| Email opens and clicks, bounces and complaints | Opens and clicks are tracking. Bounces arrive with an address, and need their own privacy review |
| Browser makers in push results | They describe the player's device |

## Consequences

- #804 builds OD1, OD2, and OD11 to OD25, except OD12 (#817), OD18 and OD23 (the counters, with the first panel that counts, #807 or #808), and OD19 (#812). Of OD25 it builds only the time of the last sample (`last_sample_at`): the warning comes with the tabs (#806). Each panel's issue follows the rest. #805 builds OD28. #806 builds OD26, OD27, OD29, OD33, the warning of OD25, and the overview. #818 tests OD3 across every panel.
- **What #804 built** is in `apps/operations`: the registry, the tables `operations.Sample` and `operations.DailySample`, and `read_series` for the four ranges of OD29. The first metrics are the length of each queue, the emails waiting, the age of the oldest one, and the age of the worker heartbeat. The `take-operations-samples` entry runs at minute 3 of every 5, which no other timed task but the one that runs each minute uses, so the queue lengths do not count what was just sent. The `webhooks` queue is the exception: its task runs each minute, so it often reads 1. The `roll-up-operations-samples` entry runs daily at 00:27 UTC. Until it has run for a finished day, the 13-month range works out that day from its samples in the same way, so a late or missed run leaves no false gap.
- **Size as built,** measured on Postgres 18 with made-up rows, indexes included. The first 7 series take 11 MB for 30 days, and under 1 MB for 13 months of daily rows. At the limit of OD14, with names and labels of about 35 characters together, the samples take 602 MB and the daily rows 157 MB. That is about 760 MB, or 7% of the smallest disk, more than the estimate of 515 MB above. Shorter names take less.
- **What #806 built** is in `apps/operations` (`dashboard.py`, `tabs.py`, `thresholds.py`) and described in `docs/operations-dashboard.md`: an overview and the tabs Tasks, Data stores, Delivery, Ratings, Matches, and Activity. A tab is made of parts, each with who may see it, and has no permission of its own. The other tabs come with their issues.
- **What #807 built** is described in `docs/operations-dashboard.md` ("The Tasks tab"): the counters of OD18 and OD23 for the worker, and the sections of the Tasks tab. The worker's child process counts the runs. Its main process marks each 5 minutes as counted, measures how busy the worker is, and counts the runs that never finished, apart from the failures: its own when Celery reports them, and those of another worker that is gone. An end that was not written does not make a run count as lost, with one exception: neither a new child process nor a later run took its place, and the worker was killed before the run's time limit plus 2 minutes. The same rules decide what the page calls late and what the alert reports (ADR 0169).
- **OD18 as built.** In a child process, one helper thread writes, and the task waits for it at most 0.25 seconds in all. The main process forks the children, and a fork beside a thread can hang, so it writes without the helper: there the 0.25 seconds are the limit of each step on the socket, not of the whole write. A write that takes over 0.1 seconds counts, and then stops counting for 30 seconds as a failure does, but keeps its connection. Otherwise a slow Valkey would delay every task. Besides the 5-minute counts there are four small keys: the runs that go on, the signs of life of the workers, the last start of each scheduled entry, and the last run of each task that never finished. They are kept for 7 days, and the last starts for 30.
- **Size of #807.** One series every 5 minutes, and 280 every hour: 4 for the ends of all runs, and 6 rankings of 46 names. That makes 8 every 5 minutes, 280 every hour, and 288 daily, all under OD14. If every one had a row each time, that would be about 210,000 samples (52 MB) and 112,000 daily rows (32 MB). Rankings store no zeros, so about a fifth of the samples and a third of the daily rows are expected. In Valkey, one 5 minutes takes 1 to 3 KB, so 6 hours take under 250 KB.
- **What #820 built** is described in `docs/operations-dashboard.md` ("The Services tab"): the results and times of the calls to Resend, DigitalOcean Spaces, the push services, and GitHub, a tile for each of them and for the breached password check, and two more statuses, "Off" and "No recent calls". The breached password check stores only the day of its last call and its failures since the last success (OD32). The state of the services is one key in Valkey, kept for 30 days. The password check has a key of its own, which expires 30 days after the day of its last call, so its time to live does not show when the call was. An hour without a call is zero when the worker's key shows that OPEN was counting. So an hour in which only the web failed to count reads as zero, not as a gap. The tab is the first part that counts in the web. Under gunicorn a write takes about 0.1 ms, and at most 0.25 seconds once in 30 seconds for each process while Valkey hangs.
- **Size of #820.** 68 series every hour: 6 results and 11 ranges for each of 4 services. That makes 8 every 5 minutes, 348 every hour, and 356 daily, all under OD14. They store zeros, so a full history is about 49,000 samples (12 MB) and 27,000 daily rows (8 MB).
- **What #818 built** is `apps/operations/tests/test_dashboard_privacy.py`. It runs every collector and opens every tab with marked, made-up personal data, and looks for it in the samples, the cache, the logs, and the pages (OD3). It checks who gets each tab (OD26). Its reviewed lists are in `reviewed_dashboard.py` beside it: every metric, and every fact and section for all staff, each with a reason. It found one count against OD6: the provisional ratings were split into men's, women's, and mixed doubles. They are now counted in singles and in doubles only.
- **What #817 built** is described in `docs/operations-dashboard.md` ("The Release tab"): the table `operations.ReleaseMarker` of OD12, the Release tab, and a line at each release on every history chart. A version has two or three numbers, because four could be an IP address (OD3). The web reports its release from the readiness check, once it passes, and the worker from the sampling task. Each process compares again every 4 minutes, and replaces another release's marker only when that is 15 minutes old. The newest marker of each kind stays past the 397 days of OD13, because the next report is compared with it. Of the settings, the tab shows a fixed list, as on or off, or as set or not set, never a value. The first Release row of OD31, the web app's version file, is not built, because no issue covers it. So the tab asks no other host.
- **What #809 built** is described in `docs/operations-dashboard.md` ("The Data stores tab"): the health of Postgres and Valkey, read over the connections that OPEN already has, with no new grant and no new database user. The names of tables come from OPEN's models (OD2), and the names of their indexes from Postgres. The tab shows index names, and no sample holds one. When a table was last cleaned up is shown only with `accounts.view_user`: Postgres cleans up the accounts table after a number of sign-ins, so the time says something about them (OD32). For the same reason the total of rows waiting for cleanup is shown live and not sampled. Rates come from the difference between two samples in a row, and are a gap when that is not known (OD21).
- **Size of #809.** 19 series every 5 minutes and 1 every hour. With those of #804, #807, and #820 that makes 27 every 5 minutes, 349 every hour, and 376 daily, all under OD14. The new ones add about 165,000 samples (about 41 MB) and 7,900 daily rows (about 2 MB), worked out from the sizes measured for #807.
- **What #816 built** is described in `docs/operations-dashboard.md` ("The Security tab"): counts of what OPEN refused, by the hour and by a fixed reason, the staff Accounts with and without two-factor, and without a passkey (#979), and when a replaced partner secret and Valkey's certificate end. Only superusers see it. The refusals differ from the other counters in two ways. They are written after the answer was sent, because a write before it could show in the time of an answer whether an address has an Account. And they use one key for each hour, not for each 5 minutes (OD18), because nothing finer is kept (OD8). That key expires 6 hours after its hour, at a time that no write moves. The readiness check marks the key (OD23), also when it answers 503.
- **What #816 leaves out.** Of the certificates, only Valkey's is shown: OPEN reads it from its own connection. psycopg does not give the one of Postgres, and OPEN would have to call the public sites to read theirs, which OD31 rules out. App Platform has an alert for its domains. The 30-day and 13-month ranges show no usual range, because a step there adds up hours that differ.
- **Size of #816.** 69 series every hour: 6 totals, and 4 rankings with 63 reasons together. With those of the tabs before it, that makes 27 every 5 minutes, 418 every hour, and 445 daily, all under OD14. The totals store zeros, so a full history is about 4,300 samples (1 MB) and 2,400 daily rows (1 MB). If every reason were counted in every hour, the rankings would add about 45,000 samples (11 MB) and 25,000 daily rows (7 MB). Most are expected to have no row at most hours.
- **What #808 built** is described in `docs/operations-dashboard.md` ("The Requests tab"): each request counted by area, result, and range of response time, the operations that fail or are slow, the codes of refused partner requests, and how full the web processes are. The names of operations and codes are a list in the code (OD2), and a test compares it with the API. Nothing of the sign-in area is counted by operation, and its 429 answers and slow requests are not counted at all, also not under "other" (OD32). The codes of a refused token and the errors of OAuth are not counted either, also not under "other", because all staff see this tab and only superusers may see how often OPEN refuses one (OD26, #816). An answer of the token or the revoke address counts a code only when it has one of its own, such as `throttled`.
- **OD18 and OD23 as built for the web.** For these counts a request writes nothing to Valkey. It adds to a count in memory, and one thread in each web process writes the count every 10 seconds, so for this a slow or stopped Valkey holds up no request. A request that calls an outside service still writes that call itself (#820), and may first wait for the thread's write, so it waits at most about 0.35 seconds. A request that OPEN refused writes that after its answer (#816): nobody waits for the answer, but the process takes its next request up to about 0.35 seconds later, and "busy" does not show that time. A process that is killed outright loses up to 10 seconds of counts. The same thread looks at the process once a second, and that look is the mark that counting worked, not the health check, which marks only the refusals of #816 in their own key: a process that is stuck in one request still says so. How busy the web is comes from the same looks, so requests that are over between two looks can be missed.
- **OD32, p50 and p95 of the sign-in area.** All staff see the upper end of the range that each falls in ("at most"). A value worked out inside a range would change with the number of requests in it. The counts themselves need `accounts.view_user`. An hour without any request in the area is an empty place in the line, so all staff can see that there was none.
- **Size of #808.** 62 series every 5 minutes, and 422 every hour, of which 398 are in 4 rankings that store no zeros. With those before, #816 included, that makes 89 every 5 minutes, 840 every hour, and 929 daily, all under OD14. The new ones add about 550,000 samples (about 125 MB, at 225 bytes for each row as measured), and at most 192,000 daily rows (about 56 MB), of which few are expected for the rankings. In Valkey, one 5 minutes took 1.6 KB in a local test and takes 12 KB with every field, so 6 hours take under 900 KB.
- **What #814 built** is described in `docs/operations-dashboard.md` ("The Activity tab"): the eight review queues over time, each with the permission of its admin list, the Audit Events by group and by action, and a list of the system's own events. The queues and the Audit Events come from stored samples only. The releases, engine versions, and replays in the list are read from their own rows when the page opens. The live counts of three queues that it read before are gone. One chart may now hold lines with different permissions, and a person gets only theirs (OD26). An Audit Event is counted one hour after its UTC day ended, once, with every day of the last 397 that has no count yet. So the first run fills the history. Bulk voids and webhook endpoints that OPEN turned off show as a day and a number, because their time comes from the audit log (OD8). The list covers whole UTC days for that reason.
- **Reports about the viewer (#814).** The admin lists of reports leave out those about the viewer, with no exception for superusers. A number would tell a Moderator that somebody reported them, and about when. So a member of any Organizer gets no number of the Organizer reports, an admin of any Club none of the two Club queues, and a player with a profile picture none of the Picture reports: not in the row, the charts, or the status. The page reads only the viewer's own ties, never whether a report exists, and hides all four queues when it cannot read them. The row says why, so a Moderator who needs the number asks another one. App reviews and Re-reviews follow ADR 0128, which accepts that staff may guess from the number that one is open, and verification requests are counted in the same way. One case remains: somebody who removes their own picture sees the queue again while a report about that picture may still be open.
- **Size of #814.** 17 series every hour: 2 for each of 8 queues, and the overdue questions. 138 every day: 2 for each queue, 7 groups, and 115 actions. With those before, #808 included, that makes 89 every 5 minutes, 857 every hour, and 1,084 daily, all under OD14. A full history is about 12,000 samples (3 MB) and 16,000 daily rows (5 MB) without the actions. If every action happened on every day, they would add 46,000 daily rows (13 MB). Most have no row on most days.
- **What #812 built** is described in `docs/operations-dashboard.md` ("The Ratings tab"): how long matches wait for a live update, the unrated matches, the size of the engine snapshot, the provisional and settled ratings, the replays, and a comparison with the points of #703. Only the hourly sample loads the snapshot (OD19). It sets a key in the cache before the load, so a load that fails is not repeated in that hour, and without the cache there is none. `RatingReplay` now stores why each replay ran, because the requests are deleted once it did. Replays from before have no reason. No stored row says when a match began to count, so the worker measures the wait from a time in the message. The matches that the engine refused are counted once for each UTC day that is over.
- **Two numbers of #812 that all staff see would tell a guarded total (OD8, OD26).** While matches wait and nothing is rated under the loaded parameters, or a stored rating is still under other ones, the unrated matches are all or nearly all counted matches. Then no number is stored, only the age of the oldest one, until a replay under the new parameters. The size of the snapshot grows by about a kilobyte for each match between new players, so it is stored rounded up to 100 KB. The panel for #703 counts late ratings only while the worker heartbeat is recent and the loaded parameters have a snapshot.
- **Size of #812.** 1 series every 5 minutes, 15 every hour, 6 daily, and 1 weekly. With those before, #814 included, that makes 90 every 5 minutes, 872 every hour, and 1,107 daily, all under OD14. The new ones add about 19,000 samples (about 4 MB, at 225 bytes for each row as measured) and about 8,800 daily rows (under 3 MB). In Valkey, each 5 minutes gets at most 11 more fields.
- **What #815 built** is described in `docs/operations-dashboard.md` ("The Totals tab"): the totals of Accounts, Organizers by verification state, Clubs, Events, partner applications by review state, linked apps, webhook endpoints, and profile pictures, the new Accounts and the Account deletions of each week, and the data exports that wait. How their builds went comes from the counts of #807, and is stored once. A total of this tab that a deletion moves is weekly, with the one exception that OD8 names. No count is about players under 18, and none can be worked out (OD6, and OD7 as amended). The totals of Players and of rated players in singles and in doubles use the samples of #812, so nothing is stored twice. Rated players are the provisional and the settled ratings together. All staff may see the provisional ones alone, but the sum needs `players.view_player`. A deletion does not move it, because a Player with a rating has matches and stays.
- **Size of #815.** 2 series every hour, 7 every day, and 11 every week. With those before, #812 included, that makes 90 every 5 minutes, 874 every hour, and 1,127 in the daily rows, all under OD14. A full history is about 1,400 samples and 4,200 daily rows, together under 2 MB. With 50,000 Accounts, 50,000 linked apps, and 200,000 Audit Events the slowest count took 11 ms on a development computer.
- **What #813 built** is described in `docs/operations-dashboard.md` ("The Matches tab"): the matches recorded and counted by source and format, how long players take to confirm, what is disputed or held, the unusual flags, the results files, and the bulk voids. Everything comes from samples, and the live count of disputed or held matches is gone. The time to confirm comes from the confirmations, not from the Audit Events, because OD7 reads only their action and time. How matches ended comes from the counts of #814, so it needs `audit.view_auditevent`, and that permission now opens the tab too (OD26). The rows in the report of a results file are counted in the database, so no report leaves it (OD3). A bulk void that is unfinished after an hour is a warning. It may keep failing, which the Tasks tab and Sentry usually show too, or be very large or waiting. The unusual flags are totals of OPEN by rule. A member of an Organizer, or somebody tied to an application, who is also staff can guess from a quiet day that their own matches were flagged. This is accepted: the rules are public, the number names nobody, and app reviews and Re-reviews are treated the same (ADR 0128).
- **Size of #813.** 12 series every hour and 58 every day. With those before, #815 included, that makes 90 every 5 minutes, 887 every hour, and 1,198 in the daily rows, all under OD14. One of them is the refusal reason `invalid_target`, which came after the count for #815. A full history is at most about 8,600 samples (2 MB) and 28,000 daily rows (8 MB).
- **An Account deletion moves none of the numbers of #813,** because the Ledger, the flags, the results files, and the bulk voids stay. So they may be daily and hourly (OD8). `test_matches_and_deletions.py` checks each of them.
- **Time of #813,** measured on Postgres 18 with 50,000 made-up matches, 100,000 confirmations, 5,000 flags, and 200 results files of 100 rows. The slowest query, the counted matches, takes 0.4 seconds, and every other one under 0.05 seconds. The first run fills 397 days of every number for whole UTC days in 24 seconds. The counted matches are read once a day for that moment, so they have no history from before the deploy. Before, the query of the counted matches took over 3 seconds, most of it in the JIT compiler of Postgres, so its check would have failed at that size. So `db_check()` now turns that compiler off for every check.
- **What #811 built** is described in `docs/operations-dashboard.md` ("The Delivery tab"): what became of emails and pushes, the email budget of the day, the webhook tries by result with their response times, the events that wait or were lost, and the endpoints that rest, fail, or were turned off by OPEN. The send tasks count emails and pushes (OD18), after the database says what became of each, so a counter that fails sends nothing twice. The webhook numbers come from the rows of the tries, which OPEN keeps for 30 days anyway. Every number about pushes and webhooks, and what became of emails, is hourly at the finest (OD8), and the page counts none of these live. The emails that wait and the age of the oldest one stay as they were before #811: a live number, and a sample every 5 minutes. Each is one total of all emails, and says neither of what kind nor for whom. The emails by group are daily and need `accounts.view_user` (OD32). Their key in Valkey is one for each day, with a fixed end, so it does not show when the last sign-up email went. The number of endpoints that are on and the number that OPEN turned off need `webhooks.view_webhookendpoint` (OD26). The first, with the open numbers, would tell the total that #815 guards. The second would show by day what the Activity tab reads from the Audit Events. All staff see how many rest or fail.
- **The match events are not shown apart.** The tab never splits webhook events by type, because the number of match events would show matches to staff without `matches.view_match`.
- **OD23 for the emails and pushes.** The email sweep marks the counts of the 5 minutes and of the day, every 15 minutes. The mark of the worker does not count here: it was there before OPEN counted emails, so the hours before that release would read as zero and not as a gap.
- **Two times about webhook events that are due.** The one with the "Late" line is the longest time without a try at the event's endpoint and without a rest of it, which the public status judges. Any try there starts it again, so it stays short while a backlog grows at a busy endpoint. The other one is the time since the oldest due event was due.
- **Size of #811.** 49 series every hour and 14 every day. With those before, #813 included, that makes 90 every 5 minutes, 936 every hour, and 1,261 in the daily rows, all under OD14.
- **Time of #811,** measured on Postgres 18 with 1,000,000 made-up tries and 500,000 events over 30 days, at 20 endpoints. The tries of an hour take 8 ms, the lost events 29 ms, the two times of the due events, by one query, at most 22 ms with 5,000 events due, and the others 1 ms. So no index was added.
- **An Account deletion moves no stored number of #811.** It deletes the player's rating events and their tries, and an email that waits. So the events that wait, the two times of the due ones, the emails that wait, and the age of the oldest email can fall. For the events this is accepted for the same reason as for the review queues of #814: the number is hourly, and it says neither who nor why. For the emails the reason is another: it is one total of all emails, which falls with every send too, and it was shown so before. An hour that ended is read once, before or after the deletion, and stays as it was stored. `test_delivery_and_deletions.py` names each number that moves.
- An hourly, daily, or weekly metric whose collector fails is tried again 5 minutes later, until it stores a row. A metric over counters is tried only while its step began in the last 6 hours. The emails by group are the exception: each kept day without a row is tried, and Valkey holds a day until 3 days after it ended.
- The issues for some panels ask for more than these rules allow. #808 shows all staff only server errors, p50, and p95 for the sign-in area (OD32). #809 shows rows waiting for cleanup as one total (OD32). #811 splits emails by group daily, and only for staff who may view Accounts (OD32). #812 reads unrated matches hourly (OD19). #814 loses five Audit Event actions (OD7). #815 shows totals of Accounts and Players by week, not by day (OD8). #820 shows less for the breached-password check (OD32).
- Charts have holes after a long replay. A second worker would close them and costs $5 a month. It is not needed for this.
- The history from before the pilot opens is kept: the pilot reset that would have erased it is withdrawn (#711, ADR 0152).
- The dashboard is down when OPEN is down. The status page, App Platform alerts, and Sentry stay the first alarm.
- Every new metric costs a line in the registry, a permission, and a reviewed entry in #818's list. That is on purpose.

## Alternatives considered

- **Keep samples in Valkey only.** No table to manage, but a cache clear would erase 13 months, and the samples would compete for memory with the task queues.
- **Send metrics to Sentry.** OPEN already uses it for errors, but the charts would live outside the admin, staff would need a Sentry account, and another company would hold the numbers. #142 may still use it for alerts.
- **A hosted Grafana, or a time-series database.** A new vendor or a new server, for about 1,000 series that Postgres holds easily.
- **Keep every sample for 13 months.** About 13 times the rows, for detail nobody reads a year later.
- **One row for each time, with every value in JSON.** Smaller, but the database could then not enforce one value for each series, and any text could get in.
- **Take samples outside the worker,** in beat or a web process. Beat would run database queries it is not built for, and two web processes would sample twice. The gaps are honest: they show that the worker was busy.
- **Draw every chart ourselves as SVG on the server.** This was the first decision in OD28, because libraries that draw in the browser "often set inline styles, which the policy refuses", and each adds a dependency to watch. The first reason does not hold for every library. On 2026-12-27, a line chart in Chart.js 4.6.4 drew in Chrome under OPEN's exact policy with no violation. Our own SVG would show charts without JavaScript and follow the admin's theme through CSS alone. But OPEN would have to write and maintain axes, tick labels, stacking, narrow layouts, and hover values, which are not specific to OPEN. One more dependency is the smaller cost.
- **Our own script for tabs, ranges, and the refresh, without HTMX.** It saves one dependency, but OPEN would have to write and maintain what HTMX does well: swaps, addresses in the history, requests that replace each other, and focus. A small script of ours is still needed for the refresh, because replacing the panel would close open tables and hover values.
- **Other chart libraries.** uPlot 1.6.32 also passed that test and is smaller, but leaves more for us to build, such as stacked bars. ECharts 6.1.0 broke the policy with its tooltip open. Plotly's HTML output has an inline script, and pygal's SVG has an inline style element. The policy refuses both.
- **A Django admin chart package.** `django-admincharts` and `django-admin-list-charts` add a chart to a model's list page, and the Operations page is not one. `django-admin-charts` is set up in the admin itself, while OPEN's metrics and their permissions are fixed in code (OD26).
