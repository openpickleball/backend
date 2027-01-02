# 0088. A bound on the readiness query, and App Platform alerts

- Status: Accepted
- Date: 2026-12-03
- Amended by: issue #66, 2026-12-08 (the owner settled log retention by amending ADR 0009: runtime logs are kept at most 30 days and not forwarded, which [ADR 0183](0183-application-logs-go-to-sentry-from-the-pilot.md) changes for Sentry from the pilot; and added DigitalOcean Insights alert rules for the database clusters, listed in the runbook's Alerts section); issue #604, 2026-12-15 (the public readiness response says only `ok` or `unavailable`, never which check failed; ADR 0112); issue #817, 2026-12-29 (after both checks pass, the web stores its running release if it changed; ADR 0165)
- Amended by: issue #933, 2026-12-30 (the cache check's timeouts are 2 seconds, not 5, see [ADR 0030](0030-api-throttling.md))

This answers the rest of issue #66.

## Context

The readiness check (`GET /api/v1/health/ready`) runs `SELECT 1` on the default database. Settings bound each connect to 5 seconds, but nothing bounded the query (ADR 0042). If Postgres answers slowly, the probe's 8 second timeout does not free the worker: it stays busy until the query returns or gunicorn's worker timeout kills it, and with two workers a few probes can starve real requests.

In production `DATABASE_URL` names a PgBouncer pool in transaction mode (ADR 0038). A session-level `SET statement_timeout` would stay on the server connection and reach other clients' transactions. A cancel request for a client that waits in PgBouncer's queue is dropped. ADR 0076 left the bound open for these reasons.

Production also had no alerts. A failed deploy, a component near its memory limit, or a restart loop showed only to someone who looked.

## Decision

- **The readiness query runs under a statement timeout.** `_check_database` in `config/health.py` opens a transaction (`transaction.atomic()`), runs `SET LOCAL statement_timeout = 2000`, then `SELECT 1`. `SET LOCAL` ends with the transaction, so it holds behind PgBouncer in transaction mode and never reaches another request. The bound is 2 seconds (`READY_DATABASE_TIMEOUT_MS`), the same as the Operations page's database checks (ADR 0066). This bounds the database check's part: connect (5 s) plus query (2 s) stays under the probe's 8 second timeout and gunicorn's 30 second worker timeout. The cache check runs after it with its own 5 second timeouts, so a slow database and a slow cache together can still outlast the probe, as before.
- **The log names the driver's class.** Django wraps a driver error in its own class, so for a database error the log line names the driver's class (`QueryCanceled` for the timeout), never its text. The response says only `{"status": "unavailable"}` and names no check (#604).
- **The known limit.** Postgres enforces `statement_timeout`, so it bounds a query on a live but slow server. It does not bound a wait in PgBouncer's queue for a server connection: the `SET LOCAL` itself waits there. Nor does it bound a server that goes silent while the check holds a server connection: nothing here bounds that (PgBouncer's `query_timeout` is off by default), and gunicorn's 30 second worker timeout ends the request. A local run through PgBouncer in transaction mode (pool size 5) showed both sides: a `pg_sleep(5)` query failed with `QueryCanceled` after 2.0 seconds, and with all five server connections held for 12 seconds by other clients, the check waited 11 seconds and then passed. That queue wait is bounded by the pool's `query_wait_timeout` (PgBouncer's default is 120 seconds). The fallback, decided on the issue, is a lower `query_wait_timeout` on the pool. DigitalOcean's value, and whether it can be changed, are unchecked: that is an owner step (docs/deployment.md, "After the app exists"). No thread timeout and no direct database check.
- **App Platform alerts.** `.do/production.yaml` has app alerts on `DEPLOYMENT_FAILED` and `DOMAIN_FAILED`. DigitalOcean documents that a new app gets failed deploy and failed domain alerts by default. Listing app alerts in the spec is expected to replace those defaults, which is unchecked, so both are listed; listing them is harmless either way, and the app has two custom domains. Each of `web`, `worker`, and `beat` alerts on `CPU_UTILIZATION` and `MEM_UTILIZATION` `GREATER_THAN 80` over `FIVE_MINUTES`, and on `RESTART_COUNT` `GREATER_THAN 0.5` over `FIVE_MINUTES` (at least one restart). The value is 0.5, not 0: DigitalOcean treats 0 as no value, so `doctl apps spec validate` rejects it, and restart counts are whole numbers. Any restart is worth a look at one instance each: a liveness restart or an out-of-memory kill. The `migrate` job has no alerts; a failed migrate fails the deploy, which the app alert covers.
- **No destinations in the spec.** Emails and webhook URLs never go in this public file. DigitalOcean documents that an alert with no destinations emails the team's default address; this is unchecked here. Setting destinations with `doctl apps update-alert-destinations` is a required owner step. DigitalOcean requires each email to belong to a team member with access to the app. `doctl apps list-alerts` shows each alert's destinations; delivery is confirmed only by the first real alert, and until then it is unconfirmed. `config/tests/test_app_spec.py` checks the rules and that the spec names no destination at any depth. The deploy script's `pin` keeps the alerts.
- **Log retention is an owner check.** DigitalOcean's docs say runtime logs are kept only when forwarded to an external provider, while ADR 0009 says logs are kept 30 days. The owner checks what App Platform keeps and either forwards logs or changes ADR 0009 (runbook, "Log retention"). This record changes no code for it.

## Consequences

- A slow Postgres now fails readiness within about 2 seconds after connect, and App Platform stops traffic to the container until it recovers, instead of holding workers.
- A full pool still holds the probe up to `query_wait_timeout`. With PgBouncer's default that is longer than gunicorn's worker timeout, so probes can still hold workers and the liveness check can fail in that case, as ADR 0042 describes.
- Inside an outer transaction (a test, or `ATOMIC_REQUESTS`, which is off), `atomic()` is a savepoint and `SET LOCAL` lasts until the outer transaction ends. The health view's one other piece of database work is the report of the running release (#817), which runs after both checks pass, in its own transaction with its own `SET LOCAL` of 500 ms for each query. It never waits for a lock of another report, and a failure does not change the answer. It has at most four such queries, so on a slow database it can add about 2 seconds to the answer. As for the check itself, nothing here bounds a wait in the pool's queue or on a server that goes silent.
- Until the owner sets destinations, where alerts go is unchecked (DigitalOcean documents the team's default address).
- The Deploy workflow pins the live spec, not `.do/production.yaml`, so once the app exists an alert change in the file reaches production only when a maintainer applies it by hand (docs/deployment.md, "Releases and deploys"). A new component needs its own alerts in the spec, and the test lists the components that must have them.
- `doctl apps spec validate` needs an authenticated doctl, so the alert shape follows DigitalOcean's app spec reference and the owner validates it before applying.

## Alternatives considered

- A session-level `SET statement_timeout`, or one in the connection options: behind a pool in transaction mode it stays on the server connection and applies to other clients.
- A thread or signal timeout around the check: it cannot stop the driver's wait cleanly, and the maintainer ruled it out on the issue.
- Checking the database directly, around the pool: the check would pass while the pool that requests use is full or down.
- Paging on every alert through a webhook in the spec: the URL is a secret and the spec is public.
