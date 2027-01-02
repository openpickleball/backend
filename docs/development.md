# Development

How to run, test, and serve the backend on your own machine, after the [quick start](../README.md#quick-start). Every setting is in [Environment variables](environment-variables.md), and production is in [Deployment](deployment.md).

## Settings

Settings come from environment variables. For local development, copy `.env.example` to `.env`; values already set in your shell win over the file. To run Django's system checks, which need no database:

```bash
uv run python manage.py check
```

Without a `.env` or the variables in your environment, every command that loads settings stops with an error. Django's commands name the missing variable; mypy does not (see below). `DJANGO_DEBUG` is off unless set to a true value, and with it off `DJANGO_SECRET_KEY` is required. `FRONTEND_URL` is required too: it is the web app's origin, which links in account emails open, and it must be https when `DJANGO_DEBUG` is off. If your `.env` predates it, copy the line from `.env.example`. A `.env` from before passkeys has no `WEBAUTHN_RP_ID`, so it falls back to `openpb.org` and `manage.py check` warns `accounts.W001` for a localhost `FRONTEND_URL`: copy `WEBAUTHN_RP_ID=localhost` from `.env.example`. A fresh copy of `.env.example` passes the check with no warning.

`FIELD_ENCRYPTION_KEYS` holds the keys that encrypt a Player's first and last name, birth year and month, and gender division, every MFA secret (ADR 0046), each player data export file (ADR 0051), each push subscription's endpoint and keys (ADR 0075), and each webhook endpoint's URL and signing secrets (ADR 0134): Fernet keys, comma separated, newest first. With `DJANGO_DEBUG` off it is required. With it on it may be empty, but then reading or writing a Player fails, and so does building a data export, so set one for local work. Generate a key with `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Never commit a key, and never reuse a local key in production. Losing every key loses the encrypted data, so keep production's keys backed up apart from the database. To rotate, put the new key first, keep the old one after it, run `uv run python manage.py reencrypt_fields`, then remove the old key.

Docker Compose also reads `.env` and treats a `$` in a value as a variable reference. If your secret key contains `$`, wrap it in single quotes: `DJANGO_SECRET_KEY='...'`.

## Local services

Migrations and tests need the Postgres that `DATABASE_URL` points to. When `DIRECT_DATABASE_URL` is set (see [Connection pool](deployment.md#connection-pool)), `migrate` uses the database it points to. `compose.yaml` runs Postgres and Valkey for local development, and the values in `.env.example` point at them. Docker must be running.

`--wait` returns once both services are healthy. The services listen on `127.0.0.1` only: Postgres on port 5432 and Valkey on 6379. Stop any other Postgres, Redis, or Valkey on those ports first. `docker compose down` stops them and keeps the data; `docker compose down -v` also deletes it. To run the app in a container on http://127.0.0.1:8000 instead of with `runserver` on the host, use `docker compose --profile web up -d --wait`. It uses the same port as `runserver`, so stop one before starting the other. The same profile also starts a Celery worker and beat. Beat waits until the migrations are applied, so run `uv run python manage.py migrate` first.

## Tests

`uv run pytest` reports coverage and fails if it drops below the floor set in `pyproject.toml`. That floor counts all of `apps` and `config`, so when you run only some tests (one file, or `-k`), add `--no-cov`. Add `-n auto` to run the tests in parallel, one worker per CPU. Each worker creates its own test database. CI also splits the tests into six shards: add `--shard 1/6 --no-cov` to run only the first.

These times are rough, measured on 2026-12-29, and they grow as tests are added. On a 24-core machine, the quick check in [Quick start](../README.md#quick-start) (139 tests) took 14 seconds when little else was running, and 46 and 65 seconds when the machine was busy with other tests. Five runs of the full suite with `-n auto` (24 workers, about 24,000 tests) took about 20 to 29 minutes, with other work running on the machine. In CI, over 12 successful runs, each of the six shard jobs took about 8 to 16 minutes, including setup, such as installing dependencies. They run at the same time, so all six were done 13 to 16 minutes after the first one started. The full suite in one process was not timed.

## Lint, types, and git hooks

Formatting, lint, and type checks use ruff and mypy (strict, with django-stubs). Install the git hooks once, then run every check by hand when you like:

```bash
uv run pre-commit install
uv run ruff check . && uv run ruff format --check .
uv run mypy .
uv run pre-commit run --all-files
```

mypy loads the Django settings, so it needs `.env` (or the variables) like `check` does. Without them mypy fails with "Error constructing plugin instance", and the message does not name the missing variable. The mypy hook checks the whole project, so an untracked `.py` file with type errors also blocks a commit. The ruff and mypy hooks run through `uv run --locked`: after changing dependencies in `pyproject.toml`, run `uv lock` before you commit.

CI runs lint, types, and tests on every pull request. The `test-checks` job runs `manage.py check` and the missing-migrations check (`makemigrations --check --dry-run`), and fails when the committed OpenAPI document `openapi/openapi.json` is out of date (`export_openapi_schema --check`). After changing the API, regenerate it with `uv run python manage.py export_openapi_schema` and commit it. The API contract workflow fails a pull request that breaks the partner contract unless it carries the `breaking-change-approved` label (ADR 0121; see [API schema](../CONTRIBUTING.md#api-schema)). The audit workflow checks the locked dependencies for known vulnerabilities on every pull request and weekly; see [Supply chain checks](../CONTRIBUTING.md#supply-chain-checks).

## Background tasks

Background tasks run in Celery workers, with Valkey as the broker at the same `REDIS_URL` as the cache. To run a worker and the periodic task scheduler on the host:

```bash
uv run celery -A config worker -Q ratings,email,webhooks,default -l info
uv run celery -A config beat -l info
```

Run only one beat process. Tests run tasks eagerly, so they need no worker and no broker.

The web process, the worker, and beat write every log record to stdout as one JSON object per line, with a request ID or the task's name, id, and queue, and never emails, tokens, request bodies, or the private admin path (written `/[admin]`). For exceptions, the formatter never writes an exception's text from the record's exception info, a message that quotes an exception as an argument, or is the record's own exception or its text, gets the class name instead, and Celery's task lines name the exception's class only; any other text a library puts in a message is only scrubbed (ADR 0076). Only OPEN's own code, Celery, and Django log at INFO; every other library logs warnings and errors only. Levels are fixed in settings, so Celery's `-l` flag has no effect. Every response carries the request's ID in its `X-Request-ID` header. Beat sends the `config.heartbeat` task every 5 minutes, and the staff Operations page shows when a worker last ran it. When something breaks in production, see the [runbook](runbook.md).

## Email

Requests never send email, the data export's link email and the Organizer invite email included. Each message is stored in the email outbox and sent by a Celery task on the `email` queue after the transaction commits (ADR 0016), so run a worker to see it. With `DJANGO_DEBUG` on and `EMAIL_BACKEND` empty, the worker prints every message to its console. With `DJANGO_DEBUG` off, `EMAIL_BACKEND` and `DEFAULT_FROM_EMAIL` are required, and backends that print or keep messages are refused.

Production sends through Resend with django-anymail: set `EMAIL_BACKEND=anymail.backends.resend.EmailBackend` and `RESEND_API_KEY`. The sending domain, its DNS records (SPF, DKIM, DMARC), and the DMARC rollout are in `docs/email.md`. To switch to Amazon SES, run `uv add "django-anymail[amazon-ses]"`, set `EMAIL_BACKEND=anymail.backends.amazon_ses.EmailBackend`, and set `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_DEFAULT_REGION` in the environment. No code changes. The SES backend uses boto3, which ignores `ANYMAIL_REQUESTS_TIMEOUT`: without more, a slow SES request reaches the send task's 60-second soft time limit, and the sweep retries it about an hour later instead of a backoff retry. For backoff retries, you can optionally add `ANYMAIL["AMAZON_SES_CLIENT_PARAMS"] = {"config": Config(connect_timeout=5, read_timeout=20, retries={"max_attempts": 1})}` in settings, with `Config` from `botocore.config`.

## Frontend development

The web app's development server (SvelteKit on Vite) runs at `http://localhost:5173`, which is `FRONTEND_URL` in `.env.example`, so links in account emails open there. It proxies `/api` and `/_allauth` to `http://127.0.0.1:8000`, where `runserver` listens, with `changeOrigin: false`. Django then sees the browser's own `Host` (`localhost:5173`) and `Origin` (`http://localhost:5173`), so the app is same-origin: the session and CSRF cookies are set for the page's host, and allauth's cookie-based `browser` client works with no CORS.

- `CSRF_TRUSTED_ORIGINS` stays empty. Django's CSRF check compares the `Origin` header with the request's own host, and through the proxy they match, so no entry is needed (`apps/accounts/tests/test_dev_proxy_csrf.py`). `DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1` already allows `localhost:5173`, since Django compares hosts without the port.
- `CORS_ALLOWED_ORIGINS` stays empty too. It is only for a page on another origin that sends no cookies, such as one using allauth's token-based `app` client (`/_allauth/app/v1/`, `X-Session-Token`). CORS never sends credentials (`CORS_ALLOW_CREDENTIALS` is off), so the cookie-based `browser` client cannot work cross-origin.
- `WEBAUTHN_RP_ID=localhost` lets passkeys work from `http://localhost:5173`.

To sign in at once, seed the database (see [Seed a development database](#seed-a-development-database)) and use one of the dev logins it prints.

## CORS

A browser page on another origin can read API responses only if its origin is listed in `CORS_ALLOWED_ORIGINS`, comma-separated, as exact origins such as `https://app.example.org` or `http://localhost:3000`. It is empty by default, so no other origin is allowed. Only `/api/` and `/_allauth/` paths send CORS headers, and the rating card's font files, which any origin may load (ADR 0140). CORS limits what browsers let a page read; it is not access control, and it does not limit other clients.

## Serving like production

To serve the app the way production does, with `DJANGO_DEBUG` off, collect the static files first and then start gunicorn. gunicorn reads `gunicorn.conf.py`, which takes `PORT` (default 8000) and `WEB_CONCURRENCY` (default 2 workers) from the process environment, not from `.env`. With `DJANGO_DEBUG` off, settings redirect plain http to https, so a local request needs the `X-Forwarded-Proto: https` header that the hosting proxy would set, and `DJANGO_ALLOWED_HOSTS` must name the host you request (for example `127.0.0.1`). The two health checks answer a plain http request with any host (see [App Platform](deployment.md#app-platform)). `FRONTEND_URL` must be https, for example `https://app.example.org`, `ADMIN_URL` must name the admin's private path, for example `staff-x7k2/` (never `admin/`, the local default), `FIELD_ENCRYPTION_KEYS` must hold at least one key (see [Settings](#settings)), `VAPID_PRIVATE_KEY` and `VAPID_SUBJECT` must be set (see `.env.example`), `EMAIL_BACKEND` must name a backend that sends (Resend's also needs `RESEND_API_KEY`), and `DEFAULT_FROM_EMAIL` must be set (see [Email](#email)). `DATABASE_URL` and `REDIS_URL` may stay plain (no TLS, no password) only while their host is `localhost` or a loopback IP, as in `.env.example`; any other host needs TLS and a password (ADR 0087). So the compose `web` profile, whose hosts are `db` and `cache`, does not start with `DJANGO_DEBUG` off: run it with DEBUG on.

```bash
uv run python manage.py collectstatic --noinput
uv run gunicorn
```

With `DJANGO_DEBUG` off, the admin and the API docs pages (`/api/v1/docs` and `/_allauth/openapi.html`) return an error until `collectstatic` has run. This also applies to `runserver` with `DJANGO_DEBUG` off. The compose `web` profile needs `DJANGO_DEBUG` on (see above and ADR 0087).

The admin lets in only a staff Account with two-factor authentication by an authenticator app (TOTP, ADR 0043) or, when `ADMIN_WEBAUTHN_ORIGIN` is set, by a passkey (ADR 0158), one made with `createsuperuser` included. While `ADMIN_REQUIRE_PASSKEY` is on, it takes only a passkey, and the last sentences of this paragraph say what changes. Set it up first through the account endpoints: sign in, verify the address, reauthenticate (`auth/reauthenticate`), then add TOTP at `/_allauth/{client}/v1/account/authenticators/totp`, or a passkey in the web app. Until then the admin shows only a page asking for it, and the API answers its requests with 403 `mfa_required`. An Account made with `createsuperuser` or in the admin has accepted no agreement, so after that the API answers 403 `agreements_required` until it accepts the current versions (`POST /api/v1/accounts/me/agreements`, ADR 0082). The admin is not affected. The admin's login page (at `ADMIN_URL`, `admin/` locally) asks for the password and then a code from the authenticator app; it signs in through allauth's browser endpoints. With `ADMIN_WEBAUTHN_ORIGIN` set to the admin's own origin (locally `http://localhost:8000`, with `WEBAUTHN_RP_ID=localhost`), it also takes a passkey, alone or after the password. Players add passkeys in the web app, never on this page. A staff member's passkey always needs its PIN, fingerprint, or face check, so a security key must have a PIN. A password reset keeps a staff member's passkeys; someone locked out follows the [runbook](runbook.md). A session opens the admin for `ADMIN_SESSION_SECONDS` (default an hour) after its latest code or passkey, and a change needs one from the last `ADMIN_REAUTHENTICATION_SECONDS` (default five minutes): otherwise the login page asks for a new one. With `ADMIN_REQUIRE_PASSKEY` on, the login page never asks for a code, a code opens nothing there and confirms no change, and staff who have a passkey need it to add or remove one. Run `uv run python manage.py check_staff_passkeys` before you turn it on: it lists, by Account id, the staff and how many passkeys each has, and fails when somebody would be locked out (`docs/runbook.md`, "Require a passkey for staff in the admin").

With `DJANGO_DEBUG` off, the session and CSRF cookies are named `__Host-sessionid` and `__Host-csrftoken` (with it on, `sessionid` and `csrftoken`), so a web app that reads the CSRF token must use the name for its mode. Every response but a rating card's carries a Content Security Policy that allows scripts, styles, and requests from the same origin only (ADR 0040). It is enforced with `DJANGO_DEBUG` off and report-only with it on; set `CSP_REPORT_ONLY` to `true` or `false` to choose. The rating card has its own policy, always enforced, which allows no script and lets only the sites of the app it was made for frame it (ADR 0149); the first version, which shows no rating, any site may frame. A request that declares a body over 2.5 MiB gets a 413 before it is read, except a CSV results upload or its preview, which has its own limit.

## Test data

Use only made-up data. Do not put real player names, contact details, or match histories in this repository, including in test fixtures and screenshots. To build test records, prefer the factory_boy factories, such as `UserFactory` in `apps/accounts/tests/factories.py`, which fill in made-up Faker data on example domains.

### Seed a development database

To fill a local database with made-up records, run the seed command with `DJANGO_DEBUG` on:

```bash
uv run python manage.py migrate
uv run python manage.py seed_dev_data --players 20
```

It adds two Clubs, two verified Organizers with one Event each, the Players you ask for (`--players`, default 20, at least 4), and twice as many confirmed singles and doubles Matches. Every name comes from Faker, and every email is on a reserved example domain. Each run adds a new set of records alongside the old ones. It also deletes the operations history (ADR 0165) and replaces it with 13 months of made-up numbers, with gaps and spikes. The command refuses to run with `DJANGO_DEBUG` off, and it needs the development dependencies that `uv sync` installs.

Every seeded Player's Account has a verified login address and the dev password `open-dev-password`, so it can sign in at once (#195). At the end the command prints the first five logins, each with its Player's OPEN Code:

```
Dev logins (password: open-dev-password):
  player7.bobbyparker@example.com     P-DG9V-R5KP
  player8.ashleycannon@example.com    P-1N97-WN52
```

The dev password is published here on purpose and is set only on records this command makes. Never use it anywhere else.

To see the Insights screens in each state, run one level on an empty database (`docker compose down -v`, `docker compose up -d --wait`, then `migrate`) in place of `--players` (#727):

```bash
DJANGO_DEBUG=true uv run python manage.py seed_dev_data --insights full --seed 1
```

- `empty`: Clubs, verified Organizers, Events, and a few Players, with no matches and no ratings.
- `sparse`: about 24 Players, each in at most four counted matches, so no rating is established and most charts stay under their minimums.
- `full`: 196 Players and about 2,050 counted tournament matches over the past year, so every launch chart's minimum is passed: established singles and doubles ratings for well over 50 players, in at least four rating groups after ADR 0153 merges its bands, stored percentiles, at least 30 ranked adults in each gender division and in each of five regions and four age groups, and dev logins with close games in both formats. The live predictions and the upset rate show too. The chart by time of day is not built, and no seeded match has a start time.

Sparse and full also add players aged 13 to 17, adults who made their ranking and stats private, one player who deleted their Account, and pending, disputed, voided, and held matches, some with the first dev login. Ratings come from one full replay at the end, not from a worker. `--seed N` makes a run repeat: two runs with one seed on empty databases on the same day make the same players, matches, and ratings, apart from OPEN Codes. Without `--insights`, `--seed` also sets the ratings from one full replay at the end, in place of the worker's live updates. `--players` does not go with `--insights`.

The audit log is append-only, so `flush` cannot empty a seeded database. To start over, run `docker compose down -v`, then `docker compose up -d --wait` and `migrate`.
