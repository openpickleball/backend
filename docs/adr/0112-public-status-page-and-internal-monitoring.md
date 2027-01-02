# 0112. A coarse public status page, and detailed monitoring for maintainers only

- Status: Accepted
- Date: 2026-12-06
- Amended by: [ADR 0169](0169-open-reports-its-own-late-scheduled-jobs.md) (one Sentry cron monitor, for a stopped worker or beat; OPEN reports late or failing jobs itself)

This answers issue #139.

Amended in place on 2026-12-06, by the owner's decisions on openpickleball/status#1: Partner docs is left off the page until its site is served, maintainer alerts go by email only through Resend SMTP from `mail.openpb.org`, and the status repository is licensed Apache-2.0.

Amended in place on 2026-12-07, by the owner's decision on #139: the status repository publishes its page with GitHub's own Pages actions (`actions/upload-pages-artifact` and `actions/deploy-pages`), not with a third-party action that pushes a `gh-pages` branch.

Amended in place on 2026-12-15, by #604 and openpickleball/status#12: the readiness check's public body says only `ok` or `unavailable` and names no dependency; the page shows one API component in place of Results API and Ratings API; Partner docs is back on the page; the "not yet launched" label is gone; and the versions in the rating status are not internal detail.

Amended in place on 2026-12-16, by #605: the email and webhook status operations exist, so Email and Webhooks join the components, and ratings read, submission, and general worker signals were considered and not added.

Amended in place on 2026-12-19, by the owner's decision on #544 and openpickleball/status#17: a timer workflow in the status repository starts the checks, because GitHub starts scheduled runs hours late.

Amended in place on 2026-12-21, by #743 and openpickleball/status#18: the pilot hasn't opened. This record said it had, and gave that as the reason the "not yet launched" label is gone. The opening date will be posted on openpickleball/.github#63.

Amended in place on 2026-12-21, by #544: OPEN's worker can alert the maintainers when the checks stop, and the timer's first full day was measured.

## Context

Partners, organizers, and players need one place to see whether OPEN is working. That place must keep working while OPEN is down, so it cannot run on OPEN's App Platform apps or call the backend when someone opens it.

OPEN already has detailed monitoring for maintainers: App Platform insights and alerts (ADR 0088), Sentry issues and a cron monitor (#65), and the staff Operations page (ADR 0066). That detail names databases, queues, versions, and capacity. Published, it would tell an attacker how OPEN runs and where it is weak, and it would not help a player.

## Decision

- **Two views.** A coarse public status page for everyone, and the existing detailed monitoring for maintainers only. Nothing moves from one to the other.
- **What is public.** For each component, only up, degraded, or down. Incidents and maintenance notices, as plain text about the effect on players, organizers, and partners. Response times and uptime percentages, which Upptime shows for every component, are allowed.
- **What stays off the page.** Per-dependency results (database, cache), queue depths, worker heartbeats, the versions of infrastructure and services (such as the database, the cache, or server software), hosts, regions, capacity and resource use, error details, stack traces, and anything about a player. The published rating spec, engine, and config versions are not covered by this rule. The page never names a database, Valkey, a worker, a host, or a region, and never shows a URL other than the public ones it checks. Every URL the page checks is public and returns no internal detail (openpickleball/status#12). The readiness check answers only `{"status": "ok"}` or `{"status": "unavailable"}` (#604). Which check failed goes only to the logs, as the check's name and the exception class. The page reads only its status code.
- **The tool for the public page.** Upptime, in the public repository `openpickleball/status`, at `https://status.openpb.org` (ADR 0061's domain layout, #182). It checks each component from GitHub Actions about every 5 minutes (see "What starts the checks"), stores the results in the repository, and publishes a static page on GitHub Pages. The page is published with GitHub's own Pages actions (`actions/upload-pages-artifact`, then `actions/deploy-pages` through the `github-pages` environment), with GitHub Actions as the Pages source. There is no `gh-pages` branch. Visitors read the stored results and never reach a check. It costs nothing and runs outside DigitalOcean.
- **What starts the checks.** GitHub's own schedule is not enough. From 2026-12-07 to 14:43 UTC on 2026-12-19 it started the check workflow, Uptime CI, 30 times, when about 3,590 runs were due. The gaps between runs were 3 hours at the shortest, 10.2 hours at the median, and 27.7 hours at the longest. Moving the schedules off the top of the hour did not fix it. So a second workflow in the status repository, `uptime-timer.yml`, keeps the time. Each run waits on the 5 minute wait timer of the `uptime-timer` environment, starts Uptime CI, then starts itself again. No runner is held during the wait. It uses the repository's own `GITHUB_TOKEN` with `actions: write` only, so there is no stored token. If the wait timer is missing or shorter than 5 minutes, the run fails and stops, so it never restarts itself without a pause. Only one timer runs at a time. Its own schedule only restarts a broken chain, and Uptime CI keeps its 5-minute schedule as a fallback. To stop the timer, disable its workflow and cancel the waiting run. The steps to set up, start, stop, and measure it are in the status repository's [`docs/operations.md`, "The check timer"](https://github.com/openpickleball/status/blob/main/docs/operations.md#the-check-timer).
- **The components.**

  | Component | Checks | Down when |
  | --- | --- | --- |
  | API (slug `results-api`) | `https://api.openpb.org/api/v1/health/ready` | not 200 |
  | Rating updates | `https://api.openpb.org/api/v1/status/ratings` (ADR 0069) | not 200 |
  | Email | `https://api.openpb.org/api/v1/status/email` (#605) | not 200 |
  | Webhooks | `https://api.openpb.org/api/v1/status/webhooks` (#605) | not 200 |
  | Web app | `https://app.openpb.org` | not a 2xx or 3xx answer |
  | Partner docs | `https://partner.openpb.org` | not a 2xx or 3xx answer |
  | Developer site | `https://dev.openpb.org` | not a 2xx or 3xx answer |

  Rating updates, Email, and Webhooks are each degraded when their `status` is `delayed`. Any component is degraded when its check takes longer than 60 seconds, Upptime's default.

  No two components share one check (openpickleball/status#12). Results API and Ratings API read the same readiness check and always agreed, so they are one API component. It keeps the slug `results-api`, so its history stays. A part of the API can get its own component when it has a check that can fail on its own. Email and Webhooks joined the page on 2026-12-19, once a release with their operations was deployed.

  The email and webhook status (#605) answer 200 with one field, `status`, `ok` or `delayed`, with no sign-in, the per client IP throttle, and `Cache-Control: no-store`. They name no queue, worker, host, or provider, and give no count, age, or error. Email is `delayed` when an email OPEN queued has waited longer than `OPEN_EMAIL_DELAY_THRESHOLD_SECONDS` (1500 to 86400, default 1800). The send task's own retries, a provider's timeouts included, end before the minimum, so an email waits that long only when the worker is stopped or busy with other work, a queue message was lost, or a send failed on OPEN's side (an error or a time limit, kept for the sweep). Webhooks is `delayed` when a pending event has been due for longer than `OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS` (2400 to 86400, default 3600) and OPEN started no try at its endpoint within the last threshold, with the wait counted from the later of the event's due time and the end of the endpoint's rest. A partner's slow or failing receiver is not OPEN's delay, so it does not count: its endpoint is still tried, its events wait for a retry time still to come, or the endpoint rests, for up to an hour when the receiver asks with `Retry-After`. Both are `delayed` only when the wait is strictly longer than the threshold, as in the rating status.

  Three more signals were considered and not added (#605). Ratings read: the reads run in the same web process on the same database the readiness check covers, and they need sign-in or a partner token, so there is no public check that can fail on its own. Submission: the same, and a probe that writes would put made-up matches in the Ledger. General worker: a stopped worker shows as delayed in Rating updates, Email, or Webhooks once work waits on it. A stopped beat shows only when work waits on its recovery runs (an email or a replay whose queue message was lost, or a webhook retry, see Consequences); maintainers see it in Sentry Crons. A worker or beat heartbeat is the internal detail this ADR keeps off the page.

  The rating status returns the rating spec version, the engine version, and the config version. These are not internal detail: they say which published rules made the ratings, and #579 lists them as safe to publish. They name no host, service, or capacity. Upptime can probe only public URLs, so a background component needs its own coarse public endpoint, as ADR 0069 gives rating updates.
- **The tools for maintainers.** App Platform alerts on deploys, domains, CPU, memory, and restarts (ADR 0088). Sentry for errors, late or failing scheduled jobs included (ADR 0169), and for the one cron monitor, which reports a stopped worker or beat (#65). The staff Operations page for ratings, replays, moderation, and queues (ADR 0066). The runbook (`docs/runbook.md`) starts from the status page and narrows down through these.
- **The alert for stopped checks** (#544). If the timer stops, the page keeps showing old results. So a Celery beat entry, `check-status-page-runs`, reads the newest Uptime CI runs from GitHub's public API every 15 minutes, without a token. When no check has succeeded for more than 60 minutes, it logs an error. Sentry groups the errors by the last successful check, so a stoppage usually opens one issue. A failed read is only a warning while the last successful check it knows of is at most 60 minutes old. It only watches: it never starts a check or the timer. It is off unless `STATUS_CHECKS_ALERT_ENABLED` is set, so local development, sandboxes, and self-hosted copies never call GitHub.
- **Incidents.** Upptime opens an issue in `openpickleball/status` when a check fails and closes it when the component recovers. That issue is the public incident. A maintainer posts an incident by hand, for a problem the checks cannot see, as an issue with the `status` label and the component's label, and posts a maintenance notice as an issue with the `maintenance` label. The steps are in that repository's `docs/operations.md`.
- **Who may post incidents.** Only people with write access to `openpickleball/status`: the organization owners and the `maintainers` team (Write role). No other team gets any role there, not even triage, because adding a label is enough to publish an incident. For a security incident, the incident response plan's disclosure decision (`docs/security/incident-response.md`) decides what is posted and when.
- **Alerts.** When a check fails, Upptime's incident issue notifies everyone watching the repository, and Upptime emails the maintainers. The email goes through Resend SMTP from the sending domain `mail.openpb.org` (`docs/email.md`), with a separate send-only Resend key for the status repository, never the backend's key. No alert goes to a chat service. The key and the SMTP settings live only in the status repository's secrets, never in a file.
- **License.** The status repository is licensed Apache-2.0. Upptime's MIT notice is kept in its `LICENSE-MIT`.
- **Pilot.** The pilot hasn't opened. The opening date will be posted on openpickleball/.github#63. Until it opens, the page says OPEN's pilot hasn't opened yet and every rating is a demonstration rating. The wording changes when the pilot opens, to say OPEN is in a pilot, and again when official ratings open (#548). Until official ratings open, it keeps saying every rating is a demonstration rating.

## Consequences

- The page keeps loading while the backend, both App Platform apps, or DigitalOcean are down, because it depends only on GitHub.
- While the timer runs, a down component shows within about 5 minutes plus the time the run takes to start. If the chain breaks, it can take hours, until the timer's schedule or a maintainer starts it again. From 14:50 UTC on 2026-12-20 to 14:50 UTC on 2026-12-21, 256 checks started, 251 of them by the timer and 5 by GitHub's schedule. One every 5 minutes would be 288. The median gap was 5.2 minutes. Ten gaps were over 10 minutes, and five of those over 15: 17.1, 18.2, 21.6, 37.9, and 49.3 minutes. In those five GitHub created a job late, and the timer went on by itself. On 2026-12-20 the owner accepted rare gaps of this kind (#544), after two of 17 and 18 minutes; the two longest came later. The page is not a pager: maintainers still rely on App Platform alerts and Sentry for speed.
- The alert for stopped checks waits 60 minutes, which is longer than the longest gap in the one day measured. A job that GitHub starts over an hour late would alert too. A stopped timer is reported 60 to about 75 minutes after its last check.
- That alert runs on OPEN's worker, so an outage of OPEN stops it too. App Platform alerts and Sentry Crons cover that case. It cannot tell a stopped timer from a GitHub API that does not answer: an outage or a rate limit of over an hour also alerts. One failed read is enough when the last successful check it knows of is already over 60 minutes old, for example when a gap of nearly 50 minutes is followed by a failed read. It keeps that time for 2 hours after its last run, so after a longer pause it starts afresh. If no check is known when reads start to fail, the hour counts from the first failed read, and the alert says that. If a later read then shows that the checks had stopped, that stoppage opens a second Sentry issue. With both GitHub and the cache unreachable, it only logs warnings.
- The timer depends on GitHub's [terms for Actions](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features#actions), which let GitHub restrict heavy use. A restriction would stop the checks.
- The readiness check and the rating, email, and webhook status are probed from GitHub's runners about every 5 minutes. The three status operations are public operations behind the per client IP throttle (ADR 0030), so, as ADR 0069 says, they are relied on only after the client IP header check (docs/deployment.md, "Check the client IP header") passes on production.
- The one API component cannot tell a results outage from a ratings outage. A finer split needs a coarse public signal for each, which is new work.
- Webhooks does not see a stopped beat at an endpoint that keeps getting new events: each new event is tried from its own queue message, so the endpoint has recent tries while its retries wait. It shows once an endpoint with a due retry gets no new event for the whole threshold. Rating updates and Email show a stopped beat only when a replay or an email needs beat's recovery run. Maintainers see a stopped beat in Sentry Crons (`docs/runbook.md`).
- A send that hits the email task's time limit, or a task lost when a worker is killed during a deploy, keeps its email for the sweep, which retries it about an hour after its last try, so Email can read degraded for about an hour while the worker runs. That is a real delay for that email.
- An email that keeps failing with an error on OPEN's side stays queued until the sweep deletes it after three days, so Email stays degraded that long. That is a real delay: the email is not being sent. A worker held by one long task (production runs one worker process) delays rating updates, email, and webhooks too, and each shows once its wait passes its threshold.
- One application's slow endpoint can use up that application's share of the worker, so a second endpoint of the same application can go untried and read as delayed. It needs one application with two endpoints and a receiver slow for the whole threshold, so it is accepted.
- A maintainer cannot tell from the readiness response which dependency failed. The runtime logs name it (`docs/runbook.md`). No authenticated detailed endpoint was added, because nothing reads the detail: App Platform, the page, and the deploy workflow use only the status code.
- A component is listed only once its site is served, so the page never shows a site that does not exist yet as down.
- The status repository holds its own Resend key. It can be rotated or revoked without touching the backend's email.
- The status page and its incident text are public and permanent, so they follow the same rule as the rest of OPEN's public writing: no hostnames, versions of infrastructure or services, error details, or player data. The published rating spec, engine, and config versions may appear.
- The status repository's own workflows commit to its `main` with the repository's token. A branch rule there must let GitHub Actions push, which is a setting the owners keep.
- Only the deploy jobs hold `pages: write` and `id-token: write`, and they publish an uploaded build, so the job that builds the page needs no write access. The organization already allows GitHub-owned actions, so only `upptime/uptime-monitor` needs adding to its allowed list.

## Alternatives considered

- **A status page served by OPEN itself** (a page in the web app, or an endpoint on the backend): it goes down with OPEN, exactly when it is needed.
- **A hosted status page service**: it costs money or adds a vendor's terms, while a free, open source tool running on GitHub does the same job.
- **Publishing the detailed monitoring** (App Platform insights, Sentry, or the Operations page): it names OPEN's infrastructure and its weak points, and a player cannot act on it.
- **Alerts in a chat service**: it adds another vendor and another secret, while email reuses the Resend sending domain OPEN already runs.
- **Upptime's default publisher, `peaceiris/actions-gh-pages`**, which pushes the built page to a `gh-pages` branch: it is one more third-party action on the organization's allowed list, and it needs `contents: write` in the job that builds the page. GitHub's own Pages actions are already allowed and keep write access out of the build.
- **Keeping the page private until launch**: the issue allows it, but incidents are meant to be public GitHub issues that anyone can follow, so the repository is public from the start, and the "not yet launched" label says the page is a preview.
- **A Sentry cron monitor for the stopped checks** (#544): OPEN's alert rule for cron monitors lists its monitors one by one, and Sentry can leave a new monitor disabled, so a new monitor may email nobody. A new error issue does. No entry but `worker-heartbeat` has one now (ADR 0169).
- **Other ways to start the checks** (#544):
  - **A Cloudflare Worker on a cron schedule**: it needs a Worker and a GitHub token that an owner creates and rotates. It is the next choice if the timer does not hold up.
  - **A hosted cron service**, such as cron-job.org: it adds a vendor that holds a GitHub token.
  - **Celery beat**: it stops in the same outage the page should report.
  - **GitHub Support**: the Free plan gets community support only.
  - **Leaving GitHub's schedule alone**: an outage can go unseen for hours.
  - **A job that sleeps between checks**: it holds a runner the whole time.
