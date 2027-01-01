# 0183. Application logs go to Sentry from the pilot

- Status: Accepted
- Date: 2027-01-01
- Amends: [ADR 0009](0009-personal-data.md) (runtime logs may go to one outside provider, Sentry, reviewed here) and [ADR 0076](0076-structured-logs-and-worker-heartbeat.md) (what a Sentry log holds)

This answers issue #956.

## Context

App Platform keeps a component's runtime logs only until the next deployment. A problem that somebody reports after a deploy can then have no logs left. ADR 0009 says that a provider for forwarded logs is reviewed as a processor first. This record is that review.

OPEN already uses Sentry (#65), and `SENTRY_ENABLE_LOGS` already sends log records there. It has been off. Until now a Sentry log was also built apart from the runtime line. It had no request ID or task to search by, and its text could hold an exception's text or the private admin path.

## Decision

- **Sentry is accepted as the processor for runtime logs, from the day the pilot opens.** The existing setting `SENTRY_ENABLE_LOGS` turns it on. It stays off by default, and the maintainer turns it on with the steps in the [runbook](../runbook.md#turn-on-sentry-logs). There is no second setting.
- **App Platform's own logs stay.** Sentry is a copy that outlives a deployment, not a replacement.
- **A Sentry log is made from the same functions as the runtime line.** They are in `config/logging.py`. `SafeRecordFilter` gives Sentry's logs handler a new record with only the message, the context fields, and where and when the record was made. The message's last scrubbing step, `scrub_text`, runs in `before_send_log`, so it runs once. Other handlers still get the first record, unchanged.
- **Startup stops when the filter cannot be added.** Sentry's logs handler is private to its SDK. If an SDK upgrade renames it, the app refuses to start with logs on, and sends nothing unfiltered.
- **A record that cannot be read is sent with a fixed text.** The code that logged it never gets an error.
- **Two library lines lose what a client sent, on stdout too.** gunicorn's line about a request it cannot parse names only the exception's class, with no IP address. Django's line about a refused Referer or Origin loses the query string, up to the first space. A browser encodes a space, so only a hand-made request can have text after one. The rest of that address stays, and is scrubbed like any message.

## What Sentry gets

One log for each log record of `web`, `worker`, and `beat`, at the same levels as the runtime logs. The `migrate` job and `manage.py` commands that a person runs in a console send theirs too. Each log has:

- the scrubbed message, the level, the time, and the logger's name;
- the file, line, and function that logged it, and the process and thread;
- the container's host name, the release, the environment, and the versions of Python and the SDK;
- a trace ID and a span ID, which are random;
- when they apply, `request_id`, `task_name`, `task_id`, `queue`, `status_code`, and `exc_type`, the exception's class.

OPEN never sends the runtime line's `stack` field, an `extra` attribute, a message's separate parameters, or a request body. An exception that is logged, or passed to a message, gives its class only. Any other text that a library puts in its own message is only scrubbed (ADR 0076). Celery beat, for example, puts a stack in its message when it cannot send a task.

## The review of Sentry

Checked on 2027-01-01.

- **Where.** Sentry is run by Functional Software, Inc., on Google Cloud. OPEN's organization is in Sentry's US region. Sentry stores logs in the organization's region, and [the region cannot be changed later](https://docs.sentry.io/organization/data-storage-location/). Data is [encrypted in transit and at rest](https://sentry.io/security/).
- **Who can read them.** Members of OPEN's Sentry organization. The plan OPEN is on [includes one user](https://sentry.io/pricing/), so that is the owner only. At Sentry, its designated operations staff.
- **How long.** [30 days on every plan](https://docs.sentry.io/security-legal-pii/security/data-retention-periods/), which is the limit in ADR 0009. Sentry says that its backups of expired data go [within 14 more days](https://sentry.io/security/). Logs hold no personal data, so OPEN reads the limit in ADR 0009 as the time in which a log can be read.
- **How far back a search goes.** The documentation gives this plan a [query window of 7 days](https://docs.sentry.io/product/explore/logs/) for logs. Treat 7 days as what can be searched. Export what is needed for longer before then, as CSV or JSON Lines, up to 10,000 rows at a time.
- **How much.** [5 GB a month](https://docs.sentry.io/pricing/) is included. Past that, Sentry drops logs unless a pay-as-you-go budget is set. OPEN sets none, so logs never cost money.
- **Terms.** Somebody must accept Sentry's [Data Processing Addendum](https://sentry.io/legal/dpa/) in the organization's settings. Its subprocessors are [listed here](https://sentry.io/legal/subprocessors/). The maintainer checks that the addendum is accepted before turning logs on.

**The expected volume.** Beat starts about 3,100 task runs a day from 32 entries. Each makes three lines: beat's send, and the worker's received and succeeded lines. One log is about 1.4 KB, measured on a local run. That is about 0.4 GB a month before real traffic. It is an estimate, and the runbook compares it with the real number after a week of the pilot.

## What Sentry logs do not hold

- App Platform's own messages: deploys, failed health checks, and restarts.
- Build and deploy logs.
- Output from before Sentry starts, such as a settings error that stops startup.
- The lines of gunicorn's master process, which never loads settings: the start, the boot of each worker, and a worker that failed to boot.
- Celery's startup banner, and any other output that is not a log record.
- The `stack` field. The runtime line has it.
- Records of the loggers that OPEN keeps out of Sentry: `django.security.DisallowedHost`, `urllib3`, `boto3`, `botocore`, and `s3transfer`.

So Sentry's copy is not complete evidence. Records from the last seconds before a process is killed, records over the quota, and records sent while Sentry cannot be reached are lost too.

## Consequences

- A person can find a request's log lines by its `X-Request-ID` after a deployment.
- Sentry holds a copy of the logs, so a scrubbing mistake now leaves OPEN's hosting. If something private was sent, it is an incident. What was sent stays until its 30 days end.
- A field added to the runtime line's context is added to the kept attributes in `config/sentry.py` too. A new one must not be able to hold personal data.
- The Privacy Policy has to say that logs go to Sentry before logs are turned on.

## Alternatives considered

- **App Platform's log forwarding to another provider.** It would carry every line, App Platform's included. It adds a company to review and an account to look after.
- **App Platform's logs only.** No new copy, but the evidence goes with each deployment.
- **Scrub only in Sentry's `before_send_log` hook.** The hook does not get the log record. It sees the finished text, where an exception's text can no longer be told apart from the rest. So it only does the last step.
