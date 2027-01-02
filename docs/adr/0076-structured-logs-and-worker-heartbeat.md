# 0076. Structured logs, request IDs, and a worker heartbeat

- Status: Accepted
- Amended by: [ADR 0088](0088-readiness-query-bound-and-app-platform-alerts.md) (the readiness query is bounded by a 2 second `SET LOCAL statement_timeout`, and the spec has App Platform alerts)
- Amended by: [ADR 0169](0169-open-reports-its-own-late-scheduled-jobs.md) (`worker-heartbeat` is the only beat entry with a Sentry cron monitor)
- Amended by: issue #933, 2026-12-30 (the cache's connect and read timeouts are 2 seconds, not 5, see [ADR 0030](0030-api-throttling.md))
- Amended by: [ADR 0183](0183-application-logs-go-to-sentry-from-the-pilot.md) (#956: a Sentry log holds the same message and context fields as the runtime line)
- Date: 2026-11-29

This answers issue #66.

## Context

App Platform keeps each component's stdout and stderr as runtime logs. Before this, those logs were plain text in several formats: Django's defaults, gunicorn's own lines on stderr, and Celery's worker and beat lines. A line could not be tied to the request or task that wrote it, and a search could not pick out a field. Django also logged personal data: a 404 to `/api/v1/nope/ann@example.com` logged `Not Found: /api/v1/nope/ann@example.com`, and `runserver` logged request lines with their query strings.

Logs must hold no personal data or secrets (hard rule 1, ADR 0009). Sentry already scrubs what it sends (`config/sentry.py`, #65), but the runtime logs had no such step.

Nothing showed whether a worker was still running tasks. The Operations page (#141, ADR 0066) shows which queues a worker consumes at the moment of the page load, but not whether tasks have run lately, and nothing alerts on a stopped worker without a person looking.

## Decision

- **One JSON object per line, on stdout.** `config/logging.py` holds `JsonFormatter` and `StdoutHandler`. The `LOGGING` setting sends every record through them from the root logger. The fields are an allowlist: `time` (UTC, ISO 8601), `level`, `logger`, `message`, and, when present, `request_id`, `task_name`, `task_id`, `queue`, `status_code`, `exc_type`, and `stack`. No `extra` attribute is written: Django passes the request object as one.
- **Scrubbed messages.** The message goes through `config.sentry.scrub_text`, the same patterns Sentry's hooks use, so emails, bearer tokens, `name=value` secrets, and IP addresses are replaced. A message whose arguments do not fit its template is written as the template only, since logging's own error report would print the arguments.
- **Exceptions without their text.** An exception gives its class name (`exc_type`) and its frames (`stack`, each `file:line in function`). Its message, its local variables, and its source lines are never written from the record's exception info: driver errors name hosts, and a validation error can quote input. Stack info is not written. Libraries also format the exception into the message (Celery's task failure, retry, and rejection lines, django_celery_beat, Django's security loggers, oauthlib), so exceptions are replaced before the message is formatted: an argument that is an exception, and a message that is the record's own exception (`logger.exception(exc)`) or its text (`str(exc)`), become the class name, and the `exc` argument of Celery's task lines becomes the class name (or `[Filtered]` when the line carries no exception). The rest of the message stays as written, so a short exception text (`KeyError(1)`) cannot change a path or a task id. Any other text a library puts in a message is only scrubbed. The formatter does not change the record other handlers see. Sentry's logs handler gets a new record with the same safe message and fields ([ADR 0183](0183-application-logs-go-to-sentry-from-the-pilot.md)). Only two filters rewrite the record itself, so every handler gets their result. `QueryStringFilter`, on the `django.server`, `django.security.csrf`, and gunicorn error loggers, drops query strings, and names an exception passed as an argument by its class. `InvalidRequestFilter`, on gunicorn's error logger, cuts the line about a request gunicorn cannot parse to the exception's class (#956).
- **No query strings.** `QueryStringFilter` on `django.server` drops query strings from `runserver`'s request lines, and the same filter on gunicorn's error logger drops them from its "Error handling request" lines. On `django.security.csrf` it drops the query string of a Referer that Django refuses (#956). Django's own 4xx and 5xx lines carry the path only.
- **No admin path.** The private admin path (`ADMIN_URL`, ADR 0045) is written `/[admin]` in every message, matched in any letter case, URL-encoded, and without its first slash as Django's `NoReverseMatch` names it. Error events and traces follow the same rule (`without_admin_path` in `config/sentry.py`, #956). The setting is read only once Django has loaded settings, since gunicorn's master formats its own lines before that.
- **INFO only from trusted loggers.** The root logger is at WARNING. Only `apps`, `config`, `celery`, and `django` log at INFO (`oauthlib` keeps its INFO pin). A library's INFO records can hold anything: fido2 logs passkey credential IDs at INFO (ADR 0056).
- **Django's handlers removed.** The `django` and `django.server` loggers have no handlers of their own, so their records reach the root handler once, as JSON. This also removes Django's admin error email, which would carry request details.
- **Request IDs.** `config/request_id.py` holds `RequestIdMiddleware`, first in `MIDDLEWARE`. It makes a new UUID4 (hex) for every request and never takes one from the client, which could forge or reuse it. The ID is on every record logged while the request is handled and in the `X-Request-ID` response header, so a person can find a request's lines from a response. The context is reset after the response. It returns no response of its own, so the header middlewares that ADR 0040 puts first (and that ADR 0042's probe answers rely on, "since their middlewares come first") now come right after it, and every response, a probe answer included, still carries their headers. Django logs a 4xx or 5xx response that no exception produced only after the middleware chain returns, so the middleware logs it first with Django's `log_response`, which then skips it.
- **Celery uses the same setup.** A `setup_logging` receiver in `config/celery.py` applies `settings.LOGGING`, so Celery sets up no logging of its own, does not replace the root handlers, and does not send stdout to a logger. `task_prerun` and `task_postrun` receivers put the task's name, id, and queue (the delivery's routing key, which is the queue name in OPEN's queue declarations) on every record logged inside the task.
- **gunicorn's own lines.** `gunicorn.conf.py` sets `logger_class` to `config.gunicorn_logging.JsonErrorLogger`, which sends gunicorn's error log (boot, worker starts and exits, errors) through the same formatter to stdout. The access log stays off: its lines carry query strings, and the app logs every 4xx and 5xx response itself. When the client IP check in docs/deployment.md turns it on for a moment, it keeps gunicorn's plain format, which the check reads.
- **No new dependency and no new environment variable.** The formatter uses the standard library. The levels are fixed in settings, so Celery's `-l` flag no longer has an effect.
- **A worker heartbeat.** The beat entry `worker-heartbeat` sends the task `config.heartbeat` every 5 minutes on the `default` queue, with `expire_seconds` 300 so a missed run is dropped. The task stores the current UTC time in the cache under one fixed key for 7 days. It takes no arguments and returns nothing, so a second run is harmless. The Operations page shows "Last worker heartbeat" with its time and age, "late" when it is older than 15 minutes, "none yet" when there is none, and "unavailable" when the cache read fails. It is also a Sentry cron monitor (#65), the only one (ADR 0169), so a stopped worker or beat shows as a failed monitor where Sentry is on.
- **Health checks unchanged.** The readiness and liveness checks in `.do/production.yaml` (#61, ADR 0042) stay as they are, and their responses stay coarse.

## Consequences

- Every log line in the runtime logs parses as JSON and can be searched by field. A request's lines are found by its `X-Request-ID`, and a task's by its `task_id`.
- `scrub_text` can remove more than needed: its email pattern takes a path in front of an address, also when the at sign is URL-encoded, and it replaces every IPv4 address, also as the host of a URL. That is accepted.
- A log line no longer has an exception's message. Finding why an exception happened needs Sentry (where it is on, with its own scrubbing) or reproducing it.
- Celery's worker and beat still print their startup banner to stdout in plain text. It is not a log record and holds no personal data (the broker URL's password is masked). `--quiet` would hide it; the deploy commands are unchanged.
- The heartbeat read on the Operations page uses the cache's own 5 second connect and read timeouts, not the 2 second broker bound of ADR 0066, so a hung Valkey adds up to that wait to a page load.
- The root at WARNING with an INFO allowlist also limits what reaches Sentry logs when `SENTRY_ENABLE_LOGS` is on.
- The heartbeat shares the Valkey database with the cache and the broker. Clearing the cache drops it, and the page shows "none yet" until the next run.
- Alerts on App Platform metrics and on failed deploys are not built here: they wait for the deploy workflow (#63). The public status page is #139.
- The readiness check's database query is still not bounded. Behind PgBouncer in transaction mode, a cancel request for a client waiting in PgBouncer's queue is dropped and a `statement_timeout` never reaches Postgres, so no simple bound exists. It stays open in #66.

## Alternatives considered

- **A JSON logging package.** It would add a dependency for about 50 lines, and it would still need OPEN's allowlist and scrubbing.
- **Pinning single libraries' loggers.** A pin per library (fido2 at WARNING) would leave the next library that logs personal data at INFO open; an allowlist does not.
- **Logging `extra` fields generally.** Simpler to extend, but Django and libraries pass the request and other objects that way. An allowlist cannot leak a field added later.
- **Taking the request ID from a proxy header.** A client could set it and forge or collide with another request's ID. A header the platform sets could be added later as a separate field.
- **A heartbeat in the database.** It would survive a cache clear, but would add a model or a write to the ledger database every 5 minutes for a value only the Operations page reads.
- **`logconfig_dict` in `gunicorn.conf.py`.** gunicorn turns its access log on whenever one is set, and configuring the access logger to stay silent also removes the handler `--access-logfile` adds, which the client IP check needs.
