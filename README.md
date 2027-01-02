# OPEN backend

[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/openpickleball/backend/badge)](https://scorecard.dev/viewer/?uri=github.com/openpickleball/backend)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18906/badge)](https://www.bestpractices.dev/projects/18906)

Backend services and APIs for [OPEN](https://github.com/openpickleball), the Open Pickleball Evaluation Network.

> **Project status:** OPEN is in early development. This repository holds the project scaffold, the account model with sign-up (behind an age screen: players must be 13 or older), login, email verification, password reset, two-factor authentication with TOTP, recovery codes, and passkeys, login rate limits, a breached password check, session lifetimes, a list of a player's sessions, new sign-in emails, a notice to the old address when the login email changes, and an email to the player when the password or a sign-in method changes (django-allauth, headless, at `/_allauth/`), the append-only audit log, the OPEN Code scheme for public identifiers, the Player model with its privacy settings, the Club and Organizer models with organizer verification and players' reports of an Organizer or a Club to moderators, who can rename a Club or take it down, the email outbox that sends account email, dispute and hold notices, and notices of matches an organizer recorded from the Celery `email` queue (Resend through django-anymail), partner OAuth applications (django-oauth-toolkit) with token and revoke endpoints at `/oauth/token/` and `/oauth/revoke_token/`, Log in with OPEN (the authorize endpoint `/oauth/authorize/` with PKCE, the player's consent operations for the web app, `GET /api/v1/me`, `GET /api/v1/me/eligibility`, and `PUT /api/v1/me/platform-link`), the Match, Match Participant, Game, Match Flag, and Match Confirmation models of the match ledger with score validation, duplicate detection, match submission permissions, and the confirmation workflow (confirm, dispute, void, correct, and expire), the rating engine package, pinned to version 1.2.0 from PyPI (see `docs/engine.md`), the rating state, rating history, and replay models that store the engine's ratings with each replay's provenance, the API mount at `/api/v1/`, the Celery background task setup, static file serving and CORS for the API, a gunicorn configuration, the DigitalOcean App Platform spec for production (`.do/production.yaml`), and the local development services so far. The API's operations are the liveness and readiness checks, at `/api/v1/health/live` and `/api/v1/health/ready`, the signed-in Account at `/api/v1/accounts/me` (read it, or delete it and its personal data), a player's own match submission at `/api/v1/matches/`, one match for its players at `/api/v1/matches/{code}`, confirm and dispute at `/api/v1/matches/{code}/confirm` and `/dispute`, an Event organizer's settlement of a dispute at `/api/v1/matches/{code}/resolve-dispute` and `/dispute-correction`, with the open disputes a member can settle at `/api/v1/me/matches/organizer-disputes`, a player's own disputed matches at `/api/v1/me/matches/disputes`, a vouch that a held possible duplicate is not one at `/api/v1/matches/{code}/vouch`, with the holds the signed-in Account may vouch for at `/api/v1/me/matches/holds`, the matches waiting for the signed-in player's confirmation at `/api/v1/me/matches/awaiting-confirmation`, the signed-in player's own matches at `/api/v1/me/matches`, filtered by any mix of states from their side (needs you, waiting, disputed, on hold, confirmed, voided), a player's profile at `/api/v1/players/{code}`, a player's match history at `/api/v1/players/{code}/matches`, player search by display name, or by region and city, at `/api/v1/players/search`, a player's current ratings at `/api/v1/players/{code}/ratings`, peak ratings at `/api/v1/players/{code}/peak-ratings`, rating history at `/api/v1/players/{code}/rating-history` (each live update with its stored change and, where the viewer may see it, its match), and stats per rating format at `/api/v1/players/{code}/stats`, all marked `demonstration: true`, a player's record with each doubles partner at `/api/v1/players/{code}/stats/partners` and against one opponent at `/api/v1/players/{code}/stats/head-to-head/{opponent_code}`, a player's own results against what their rating predicted at `/api/v1/players/{code}/stats/performance` (for that player only), player rankings for the two official ratings, singles and doubles, optionally by region and city, at `/api/v1/rankings` (players can leave them in their privacy settings), the signed-in Account's own Player at `/api/v1/me/player` (create, read, and change it), a copy of the signed-in Account's data at `/api/v1/me/export` (requested after a reauthentication, then emailed as a single-use link) and its download at `/api/v1/me/export/download`, an organizer's Events at `/api/v1/organizer/events` (list, create, change, and delete them), an organizer's CSV results upload at `/api/v1/organizer/events/{code}/results-files` (upload a file, list the Event's files, or check a file first at `/preview`) with its processing report at `/api/v1/organizer/results-files/{code}`, the signed-in Account's own Organizers at `/api/v1/organizer/organizers` (list them, or create one), an Organizer admin's self-service at `/api/v1/organizer/organizers/{code}` (rename, invite members by email, list members and change or remove them, ask moderators to verify it, and close it when it is not in use) with invite acceptance at `/api/v1/organizer/invites/accept` and, for its match managers too, the Clubs that let it name them at `/api/v1/organizer/organizers/{code}/club-grants`, Club self-service at `/api/v1/clubs` (create a Club, or list the Clubs you are an admin of) and `/api/v1/clubs/{code}` (read it, or as its admin change it, invite and remove admins, and grant Organizers the right to name it) with invite acceptance at `/api/v1/clubs/invites/accept`, a Club's Events for any signed-in Account at `/api/v1/clubs/{code}/events`, joining and leaving a Club at `/api/v1/clubs/{code}/membership`, the player's own Clubs at `/api/v1/me/clubs`, and a Club's member list at `/api/v1/clubs/{code}/members` (ADR 0173) and its ranking of its members at `/api/v1/clubs/{code}/rankings` (ADR 0175) and the matches played there at `/api/v1/clubs/{code}/matches` (ADR 0176, ADR 0177), a player's report of an Organizer to moderators at `/api/v1/organizers/{code}/reports` and of a Club at `/api/v1/clubs/{code}/reports`, an approved Partner Application's match submission, reads, corrections, and voids of its own submissions at `/api/v1/partner/matches` and `/api/v1/partner/matches/{code}` (OAuth2 bearer token with the `matches:write` or `matches:read` scope), its submission of up to 100 matches in one request at `/api/v1/partner/matches/bulk` (`matches:write`), a check of such a request that records nothing at `/api/v1/partner/matches/bulk/check` (`matches:write`), an approved Partner Application's reads of current ratings, for up to 100 players at once, and rating history at `/api/v1/partner/ratings` (also as a POST at `/api/v1/partner/ratings/lookup`) and `/api/v1/partner/players/{code}/...` (the `ratings:read` scope, singles and doubles only, players aged 13 to 17 shown like adults), an approved Partner Application's webhook endpoints at `/api/v1/partner/webhooks` (the `webhooks:manage` scope: register, list, change, and delete them, rotate a signing secret, and, in the partner sandbox only, ask for a test event; OPEN sends signed webhook events to them when a linked player's rating or a submitted match changes, and turns off an endpoint that keeps failing), a signed-in Account's own Partner Applications at `/api/v1/me/partner-applications` (registration, which returns the client secret once, a list, one application, a production access request that needs two-factor authentication, and client secret rotation with an overlap and revocation of the previous secret, which need two-factor authentication and a recent two-factor step; a moderator approves a production access request in the admin and the owner gets an email), and in-app notifications of match notices and a ready data export at `/api/v1/me/notifications` (list them, mark them read) with web push to the devices a player allows (`/api/v1/me/push-subscriptions`, with the key at `/api/v1/push/config`, ADR 0075). Outside the API, `/embed/v2/cards/{token}` is a player's rating card, which a partner app shows on the websites it registered while the player keeps the app linked, and `/embed/v2/card.js` puts it on a page with one tag. The app's server gets the address from `/api/v1/rating-cards` (ADR 0149, `docs/partners/rating-card.md`). The first version, under `/embed/v1/`, shows no rating. No OPEN rating is live.

## Technology

Python 3.13 and Django 5.2 LTS, managed with [uv](https://docs.astral.sh/uv/). The stack decisions are in [issue #1](https://github.com/openpickleball/backend/issues/1). [ADR 0001](docs/adr/0001-django.md) explains why the backend uses Django, and [`docs/adr/`](docs/adr/) holds the other architecture decision records.

## Setup and tests

### Prerequisites

- [git](https://git-scm.com/).
- [uv](https://docs.astral.sh/uv/getting-started/installation/). The project uses Python 3.13 (see `.python-version`). If it is missing, uv installs it for you.
- [Docker](https://docs.docker.com/get-docker/) with Compose v2, so that `docker compose` works.
- Ports 5432 and 6379 free on `127.0.0.1`. The local Postgres and Valkey listen there.

### Quick start

From a fresh clone to passing tests:

```bash
git clone https://github.com/openpickleball/backend.git
cd backend
cp .env.example .env
uv sync
docker compose up -d --wait
uv run python manage.py migrate
uv run pytest --no-cov apps/public_ids
```

The `.env` copy gives every command the settings it needs, and its values point at the local services. Before you run the app, set `FIELD_ENCRYPTION_KEYS` in `.env` to a key of your own (see [Settings](#settings)); the tests generate their own. `uv sync` installs the dependencies from `uv.lock`. `docker compose up -d --wait` starts Postgres and Valkey and returns once both are healthy.

The last command is a quick check that the setup works. It runs one small part of the tests and takes about 15 seconds on a quiet machine and about a minute on a busy one, including creating the test database. The full suite is long. Run it in parallel with `uv run pytest -n auto`, one worker per CPU, and plan for 20 to 30 minutes on a 24-core machine. Without `-n auto` it runs in one process, and we expect it to take much longer. See [Tests](#tests).

To run the app, start the development server:

```bash
uv run python manage.py runserver
```

The interactive API docs (the API reference) are then at http://127.0.0.1:8000/api/v1/docs, and the OpenAPI document is at http://127.0.0.1:8000/api/v1/openapi.json. With `DJANGO_DEBUG` on, Try it out sends every method; on production it sends only GET requests (ADR 0129). For a quick check, http://127.0.0.1:8000/api/v1/health/live answers when the app is up. The account endpoints (sign-up, login, email verification, password reset, two-factor authentication, sessions) are documented at http://127.0.0.1:8000/_allauth/openapi.html. With `DJANGO_DEBUG` on, their emails print to the Celery worker's console.

### Settings

Settings come from environment variables. For local development, copy `.env.example` to `.env`; values already set in your shell win over the file. To run Django's system checks, which need no database:

```bash
uv run python manage.py check
```

Without a `.env` or the variables in your environment, every command that loads settings stops with an error. Django's commands name the missing variable; mypy does not (see below). `DJANGO_DEBUG` is off unless set to a true value, and with it off `DJANGO_SECRET_KEY` is required. `FRONTEND_URL` is required too: it is the web app's origin, which links in account emails open, and it must be https when `DJANGO_DEBUG` is off. If your `.env` predates it, copy the line from `.env.example`. A `.env` from before passkeys has no `WEBAUTHN_RP_ID`, so it falls back to `openpb.org` and `manage.py check` warns `accounts.W001` for a localhost `FRONTEND_URL`: copy `WEBAUTHN_RP_ID=localhost` from `.env.example`. A fresh copy of `.env.example` passes the check with no warning.

`FIELD_ENCRYPTION_KEYS` holds the keys that encrypt a Player's first and last name, birth year and month, and gender division, every MFA secret (ADR 0046), each player data export file (ADR 0051), each push subscription's endpoint and keys (ADR 0075), and each webhook endpoint's URL and signing secrets (ADR 0134): Fernet keys, comma separated, newest first. With `DJANGO_DEBUG` off it is required. With it on it may be empty, but then reading or writing a Player fails, and so does building a data export, so set one for local work. Generate a key with `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Never commit a key, and never reuse a local key in production. Losing every key loses the encrypted data, so keep production's keys backed up apart from the database. To rotate, put the new key first, keep the old one after it, run `uv run python manage.py reencrypt_fields`, then remove the old key.

Docker Compose also reads `.env` and treats a `$` in a value as a variable reference. If your secret key contains `$`, wrap it in single quotes: `DJANGO_SECRET_KEY='...'`.

### Environment variables

Every variable that `config/settings.py` and `gunicorn.conf.py` read is in the table below. `config/tests/test_env_var_table.py` fails when settings read a variable the table leaves out, when a row names a variable nothing reads, or when the table and `.do/production.yaml` disagree. Add a row in the same pull request as a new variable.

Where each value is set:

- **Local development:** `.env` (copy `.env.example`, which lists every variable below) or your shell, which wins over the file. `PORT` and `WEB_CONCURRENCY` come from the shell only.
- **Production:** the app-level `envs` in `.do/production.yaml`, every one `RUN_TIME`, and the `migrate` job's own `envs`, which hold only `DIRECT_DATABASE_URL` (ADR 0087). In the Production column, `spec` means the spec holds the value, `bound` that App Platform fills it from the spec's database component, `console` that the spec declares it `type: SECRET` with no value and a maintainer sets it in the App Platform console (see [Before the first deploy](#before-the-first-deploy)), `App Platform` that the platform sets it, `default` that production leaves it unset, `image` that the production image sets it at build time (the `SENTRY_RELEASE` build argument in the `Dockerfile`, which the Publish image workflow sets to the commit, so Sentry events name it; a local build without it leaves it empty), and `never` that settings refuse to start when it has a value.
- **CI:** the `test-checks` job in `.github/workflows/ci.yml` sets made-up production-like values for its deploy check. They are not secrets.
- **GitHub environments:** the Deploy workflow (`.github/workflows/deploy.yml`, #63) uses the `production` environment. It holds the secret `DIGITALOCEAN_ACCESS_TOKEN` (a DigitalOcean token with the scopes listed next) and the variable `DIGITALOCEAN_APP_ID` (the production app's id, not a secret). Create the token as a custom-scoped token with exactly these scopes and nothing else: `app:read` and `app:update`; `actions:read`, `regions:read`, and `sizes:read`, which `app:update` requires; and `database:read` and `database:update`. DigitalOcean lists the database scopes as optional for `app:update`. The app spec attaches the managed Postgres and Valkey clusters (`databases:` in `.do/production.yaml`), and the first release's Deploy run (`v0.1.0`) failed to apply the spec without these scopes. If a deploy fails because the token lacks a scope, create a new token with the full list, set it as the new value of `DIGITALOCEAN_ACCESS_TOKEN` in the `production` environment, then delete the old token in DigitalOcean. The environment needs required reviewers and a deployment rule that allows only `v*` tags. Its "Prevent self-review" setting is optional: while it is off, a single maintainer can push a tag and approve their own deploy, and turning it on needs a second reviewer. A tag push runs `deploy.yml` as it is at the tagged commit, so a repository tag ruleset on `v*` must restrict who creates tags and block their update and deletion. No repository-level secret or variable is needed: the workflows' own `GITHUB_TOKEN` pushes and reads the image on GHCR. Settings never read any of these.

No secret is committed. `.env` is ignored by git, `.env.example` holds placeholders only, the spec declares secrets without values, and the image never contains a `.env` (see [Production image](#production-image)). Every example below is a made-up placeholder; secrets show only `<angle brackets>`. In the Required column, `DEBUG off` means settings refuse to start without it when `DJANGO_DEBUG` is off.

| Variable | Purpose | Required | Secret | Example | Production |
| --- | --- | --- | --- | --- | --- |
| `DJANGO_DEBUG` | Debug mode. Off unless a true value. | no | no | `false` | spec |
| `OPEN_SANDBOX` | A local partner sandbox (#74, ADR 0114, `docs/partners/sandbox.md`). Off unless a true value. With `DJANGO_DEBUG` off it stops startup. | no | no | `false` | never |
| `DJANGO_SECRET_KEY` | Django's signing key. With DEBUG on and empty, a development-only key is used. | DEBUG off | yes | `<long random key>` | console |
| `DJANGO_ALLOWED_HOSTS` | Hosts Django answers on, comma-separated. Empty answers none with DEBUG off. | no | no | `api.example.org,app.example.org` | spec |
| `ADMIN_URL` | The admin's private path (ADR 0045). Empty with DEBUG on means `admin/`. | DEBUG off | yes | `<private-path>/` | console |
| `ADMIN_SESSION_SECONDS` | How long after its latest MFA step a staff session opens the admin. Only a passkey step counts while `ADMIN_REQUIRE_PASSKEY` is on. Default 3600. | no | no | `3600` | default |
| `ADMIN_REAUTHENTICATION_SECONDS` | How recent that step must be for an admin write. Default 300, or the session if lower. | no | no | `300` | default |
| `FIELD_ENCRYPTION_KEYS` | Fernet keys that encrypt personal data fields and stored secrets, newest first (ADR 0046). | DEBUG off | yes | `<newest Fernet key>,<older Fernet key>` | console |
| `VAPID_PRIVATE_KEY` | The key that signs web push (ADR 0075): urlsafe base64 of a raw 32-byte P-256 private key. Empty with DEBUG on turns push off. | DEBUG off | yes | `<VAPID private key>` | console |
| `VAPID_SUBJECT` | The contact push services see: a `mailto:` address or an https URL. Required with a key. Not secret, but set in the console with the key. | DEBUG off | yes | `mailto:<contact address>` | console |
| `DATABASE_URL` | Postgres, or its connection pool in transaction mode (ADR 0038). With `DJANGO_DEBUG` off and a host other than `localhost` or a loopback IP, needs a password and `sslmode=require` (ADR 0087). | yes | yes | `postgres://open_app:<password>@<host>:25061/open-pool?sslmode=require` | console |
| `DIRECT_DATABASE_URL` | The database itself when `DATABASE_URL` is a pool; `migrate` uses it. Non-blank turns on pooled mode. Same TLS and password rule as `DATABASE_URL`. Production sets it on the `migrate` job only (ADR 0087). | no | yes | `postgres://open:<password>@<host>:25060/open?sslmode=require` | bound |
| `DATABASE_POOLED` | True when `DATABASE_URL` is a pool in transaction mode: pooled mode without `DIRECT_DATABASE_URL` (ADR 0038, ADR 0087). False with a `DIRECT_DATABASE_URL` stops startup. | no | no | `true` | spec |
| `REDIS_URL` | Valkey: the cache and the Celery broker (ADR 0006). `rediss://` for TLS. With `DJANGO_DEBUG` off and a host other than `localhost` or a loopback IP, needs `rediss://` and a password (ADR 0087). | yes | yes | `rediss://default:<password>@<host>:6379/0` | bound |
| `PGHOSTADDR` | libpq's own; must stay unset with `DJANGO_DEBUG` off, since it reroutes `DATABASE_URL` (ADR 0087). | no | no | (unset) | never |
| `PGSERVICE` | libpq's own; must stay unset with `DJANGO_DEBUG` off, since it reroutes `DATABASE_URL` (ADR 0087). | no | no | (unset) | never |
| `PGSERVICEFILE` | libpq's own; must stay unset with `DJANGO_DEBUG` off, since it reroutes `DATABASE_URL` (ADR 0087). | no | no | (unset) | never |
| `CELERY_BROKER_URL` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `CELERY_BROKER_READ_URL` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `CELERY_BROKER_WRITE_URL` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `CELERY_RESULT_BACKEND` | Must stay unset: Celery uses `REDIS_URL`. | no | no | (unset) | never |
| `FRONTEND_URL` | The web app's origin, where links in account and match emails open. https with DEBUG off. | yes | no | `https://app.example.org` | spec |
| `BACKEND_URL` | The API's public origin. Emails load the OPEN logo from its `/static/` path (ADR 0044, ADR 0104), and the served OpenAPI document names it as its server (ADR 0129). https with DEBUG off. Empty means emails show the OPEN wordmark as text and no image, and the document names no server. When set, `/api/v1/docs` on any other host redirects to the same path on it (hosts only: a scheme difference, as behind a local TLS tunnel, is served, not redirected), so the page and its document share an origin and Try it out is not blocked (production's `app.openpb.org/api/v1/docs` goes to `api.openpb.org`). Locally, leave it empty or set it to the origin you open the page on. A tunnel or proxy that rewrites the `Host` header (for example to `localhost:8000`) makes the page redirect to `BACKEND_URL` on every visit, so leave it empty in that setup. With `DJANGO_DEBUG` on and an https `BACKEND_URL`, the page opened over plain http is served, but Try it out calls the https server the document names. | no | no | `https://api.example.org` | spec |
| `CORS_ALLOWED_ORIGINS` | Exact browser origins allowed to call `/api/` and `/_allauth/`, comma-separated. Empty allows none. | no | no | `https://app.example.org` | default |
| `CSRF_TRUSTED_ORIGINS` | Extra origins the CSRF check trusts, comma-separated, https with DEBUG off. Empty trusts none. | no | no | `https://app.example.org` | default |
| `CSP_REPORT_ONLY` | Content Security Policy mode (ADR 0040). Empty means report-only with DEBUG on, enforced with it off. | no | no | `false` | default |
| `WEBAUTHN_RP_ID` | The passkey relying party ID (ADR 0056). Default `openpb.org`. | no | no | `example.org` | default |
| `WEBAUTHN_ALLOWED_ORIGINS` | Exact origins passkeys may be used from, https with DEBUG off. Empty means `FRONTEND_URL`. | no | no | `https://app.example.org` | default |
| `ADMIN_WEBAUTHN_ORIGIN` | The admin's exact origin, https with DEBUG off, where active staff may use a passkey (ADR 0158). Empty means the admin takes only codes. | no | no | `https://api.example.org` | spec |
| `ADMIN_REQUIRE_PASSKEY` | Whether the admin takes only a passkey, never a code (ADR 0158). Needs `ADMIN_WEBAUTHN_ORIGIN`, or startup stops. Empty means false. Read `docs/runbook.md` before you turn it on. | no | no | `true` | default |
| `OPEN_PEAK_RATING_WINDOW_DAYS` | How many days a player's window peak goes back, by the date a match was played (#174), 1 to 36500. Default 365. | no | no | `365` | default |
| `OPEN_PUBLIC_PROFILE_URL` | The base of the rating lookup's `profile_url`. Default `https://app.openpb.org/players/`. | no | no | `https://app.example.org/players/` | default |
| `SECURITY_TXT_CONTACT` | The contact in `/.well-known/security.txt`. The email change and sign-in change notices also show it as plain text; an https value makes them show the default's address instead. Default `mailto:security@openpb.org`. | no | no | `mailto:security@example.org` | default |
| `SECURITY_TXT_CANONICAL` | The canonical URL in `/.well-known/security.txt`. Empty means the request's URL. | no | no | `https://api.example.org/.well-known/security.txt` | default |
| `EMAIL_BACKEND` | Django email backend path (ADR 0016). Empty with DEBUG on prints to the console. | DEBUG off | no | `anymail.backends.resend.EmailBackend` | spec |
| `RESEND_API_KEY` | Resend's API key, read when `EMAIL_BACKEND` is Resend's. | Resend, DEBUG off | yes | `<Resend API key>` | console |
| `DEFAULT_FROM_EMAIL` | The sender of every message. Empty with DEBUG on means `OPEN <noreply@localhost>`. | DEBUG off | no | `OPEN <noreply@mail.example.org>` | spec |
| `EMAIL_DAILY_BUDGET` | Emails a day, counted per UTC day in Valkey (#37, ADR 0127). Match notice digests and rating change emails wait for the next day near it; other emails always send. 1 to 1000000. Empty means 100. | no | no | `100` | default |
| `EMAIL_DIGEST_RESERVE` | Sends of the daily budget kept for emails that never wait: match notice digests and rating change emails stop at the budget less this. 0 to one less than the budget. Empty means 20, or one less than a budget under 21. | no | no | `20` | default |
| `EMAIL_BUDGET_WARNING_PERCENT` | Percent of the daily budget at which a warning is logged and a Sentry event is sent, once a day, and from which the Delivery tab of the Operations page shows a warning. The monthly budget uses the same percent. 1 to 100. Empty means 80. | no | no | `80` | default |
| `EMAIL_MONTHLY_BUDGET` | Emails a month that the provider's plan allows (#955). It only sends alerts, at the percent above and at the budget, once a UTC month each for the same budget: no email waits for it. 1 to 1000000. Empty means 3000. | no | no | `3000` | default |
| `CLIENT_IP_HEADER` | The header the proxy sets to the client IP, for throttling. Default `do-connecting-ip`. | no | no | `do-connecting-ip` | default |
| `API_ACCOUNT_THROTTLE_PER_MINUTE` | API requests per Account per minute (ADR 0030). Default 120. | no | no | `120` | default |
| `API_ACCOUNT_THROTTLE_PER_DAY` | API requests per Account per day. Default 10000. | no | no | `10000` | default |
| `API_CLIENT_IP_THROTTLE_PER_MINUTE` | API requests per client IP per minute. Default 60. | no | no | `60` | default |
| `API_CLIENT_IP_THROTTLE_PER_DAY` | API requests per client IP per day. Default 3000. | no | no | `3000` | default |
| `API_PARTNER_THROTTLE_PER_MINUTE` | Partner API requests per Partner Application per minute, across all of its tokens (#119). Default 120. | no | no | `120` | default |
| `API_PARTNER_THROTTLE_PER_DAY` | Partner API requests per Partner Application per day, across all of its tokens. Default 10000. | no | no | `10000` | default |
| `OPEN_RATING_DELAY_THRESHOLD_SECONDS` | How long the oldest change not yet in ratings may wait before the public rating status reports `delayed` (ADR 0069), 60 to 86400. Default 3600. | no | no | `3600` | default |
| `OPEN_EMAIL_DELAY_THRESHOLD_SECONDS` | How long the oldest queued email may wait before the public email status reports `delayed` (ADR 0112), 1500 to 86400. Default 1800. | no | no | `1800` | default |
| `OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS` | How long a due webhook event may wait, with its endpoint neither tried nor resting, before the public webhook status reports `delayed` (ADR 0112), 2400 to 86400. Default 3600. | no | no | `3600` | default |
| `API_ORGANIZER_REPORT_THROTTLE_PER_DAY` | Organizer Reports per Account per day (ADR 0037). Default 5. | no | no | `5` | default |
| `API_CLUB_REPORT_THROTTLE_PER_DAY` | Club Reports per Account per day (ADR 0171). Default 5. | no | no | `5` | default |
| `API_CLUB_PICTURE_THROTTLE_PER_DAY` | Club picture uploads per Account per day (ADR 0172). Default 10. | no | no | `10` | default |
| `API_CLUB_PICTURE_REPORT_THROTTLE_PER_DAY` | Reports of Club pictures per Account per day (ADR 0172). Default 5. | no | no | `5` | default |
| `API_DATA_EXPORT_THROTTLE_PER_DAY` | Data export requests per Account per day (ADR 0051). Default 3. | no | no | `3` | default |
| `API_PROFILE_PICTURE_THROTTLE_PER_DAY` | Profile picture uploads per Account per day (ADR 0107). Default 10. | no | no | `10` | default |
| `API_PICTURE_REPORT_THROTTLE_PER_DAY` | Profile picture reports per Account per day (ADR 0107). Default 5. | no | no | `5` | default |
| `PROFILE_PICTURES_BUCKET` | The private Space that holds profile pictures and Club pictures. Empty means local files under `var/profile-pictures` with DEBUG on (development); with DEBUG off, empty makes every picture call fail, uploads with 503 (ADR 0174), and any of the other four without it stops startup. Once a picture was stored, keep all five picture storage variables set: removed pictures are deleted from the Space only while it is reachable. | no | no | `open-pictures` | spec |
| `PROFILE_PICTURES_REGION` | The Space's region. Optional. | no | no | `nyc3` | spec |
| `PROFILE_PICTURES_ENDPOINT_URL` | The Space's endpoint, an exact https origin. Needed when `PROFILE_PICTURES_BUCKET` is set. | no | no | `https://nyc3.digitaloceanspaces.com` | spec |
| `PROFILE_PICTURES_ACCESS_KEY_ID` | The Space's access key ID. Needed when `PROFILE_PICTURES_BUCKET` is set. | no | yes | `<Spaces access key ID>` | console |
| `PROFILE_PICTURES_SECRET_ACCESS_KEY` | The Space's secret key. Needed when `PROFILE_PICTURES_BUCKET` is set. | no | yes | `<Spaces secret key>` | console |
| `GOOGLE_LOGIN_ENABLED` | Turns on Sign in with Google (#177, ADR 0151, [docs/social-login.md](docs/social-login.md)). Default off. Needs both credentials below. | no | no | `false` | spec |
| `GOOGLE_CLIENT_ID` | The Google OAuth client's id. Set it and `GOOGLE_SECRET` together, or neither. | no | no | `<number>-<name>.apps.googleusercontent.com` | spec |
| `GOOGLE_SECRET` | The Google OAuth client's secret. | no | yes | `<Google client secret>` | console |
| `FACEBOOK_LOGIN_ENABLED` | Turns on Sign in with Facebook (#178, ADR 0151, [docs/social-login.md](docs/social-login.md#facebook)). Default off. Needs both credentials below. | no | no | `false` | default |
| `FACEBOOK_CLIENT_ID` | The Meta app's App ID. Set it and `FACEBOOK_SECRET` together, or neither. | no | no | `<App ID>` | default |
| `FACEBOOK_SECRET` | The Meta app's App Secret. | no | yes | `<App Secret>` | default |
| `API_ORGANIZER_INVITE_THROTTLE_PER_DAY` | Organizer invites per Account per day (ADR 0054). Default 20. | no | no | `20` | default |
| `API_CLUB_INVITE_THROTTLE_PER_DAY` | Club admin invites per Account per day (ADR 0055). Default 20. | no | no | `20` | default |
| `API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR` | Evidence check runs per Organizer per hour (#373), and per Account over all its Organizers at this times `ORGANIZER_CREATE_LIMIT_PER_ACCOUNT` (#889), counted after the admin check. Default 5. | no | no | `5` | default |
| `API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY` | New verification requests per Organizer per day (#687), and per Account over all its Organizers at this times `ORGANIZER_CREATE_LIMIT_PER_ACCOUNT` (#889), counted after the admin check and the 409s. Default 5. | no | no | `5` | default |
| `EMBED_CARD_THROTTLE_PER_MINUTE` | Requests per client IP per minute to the rating card (#96, ADR 0140), in place of the client IP throttle. Default 300. | no | no | `300` | default |
| `EMBED_CARD_THROTTLE_PER_DAY` | Requests per client IP per day to the rating card. Default 20000. | no | no | `20000` | default |
| `API_RANKING_THROTTLE_PER_MINUTE` | Requests per Account per minute to the player rankings at `/api/v1/rankings` (ADR 0074), in place of the Account throttle. A Club's ranking counts in the fixed limits of the Club's member list instead (ADR 0175). Default 30. | no | no | `30` | default |
| `API_RANKING_THROTTLE_PER_DAY` | The same per Account per day. Default 300. | no | no | `300` | default |
| `API_RATING_SIMULATION_THROTTLE_PER_MINUTE` | Score simulation requests per Account per minute (ADR 0160), in place of the Account throttle. Default 10. | no | no | `10` | default |
| `API_RATING_SIMULATION_THROTTLE_PER_DAY` | Score simulation requests per Account per day. Default 100. | no | no | `100` | default |
| `RANKING_PAGE_SIZE` | The most entries one ranking page holds, and its default size (ADR 0074), a Club's ranking included. Default 25. | no | no | `25` | default |
| `RANKING_DEPTH` | How deep any ranking goes, a Club's included: offset plus limit may not pass it. Default 100. | no | no | `100` | default |
| `RANKING_AREA_MINIMUM` | The fewest entries a ranking with a region or city needs before it lists anyone. A Club's ranking has no minimum. Default 5. | no | no | `5` | default |
| `OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS` | How long an OAuth access token lives, 60 to 3600 seconds (#28). Default 3600. | no | no | `3600` | default |
| `OAUTH_REFRESH_TOKEN_EXPIRE_DAYS` | How long a refresh token lives after its access token expires, 1 to 36500 days. Default 30. | no | no | `30` | default |
| `OAUTH_TOKEN_THROTTLE_PER_MINUTE` | Requests per client IP per minute to `/oauth/authorize/`, `/oauth/token/`, and `/oauth/revoke_token/` together. A live code or refresh token of an AI assistant is not counted by IP first. Default 30. | no | no | `30` | default |
| `OAUTH_TOKEN_THROTTLE_PER_DAY` | Requests per client IP per day to `/oauth/authorize/`, `/oauth/token/`, and `/oauth/revoke_token/` together. A live code or refresh token of an AI assistant is not counted by IP first. Default 1000. | no | no | `1000` | default |
| `OAUTH_ASSISTANT_THROTTLE_PER_MINUTE` | Tokens one AI assistant may get per minute, for all its players together. Default 600. | no | no | `600` | default |
| `OAUTH_ASSISTANT_THROTTLE_PER_DAY` | Tokens one AI assistant may get per day, for all its players together. Default 100000. | no | no | `100000` | default |
| `OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE` | Token requests one player may make per minute through one AI assistant. Default 10. | no | no | `10` | default |
| `OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY` | Token requests one player may make per day through one AI assistant. Default 100. | no | no | `100` | default |
| `PASSWORD_MIN_LENGTH` | The shortest password allowed, 8 to 128 (ADR 0047). Default 8. | no | no | `8` | default |
| `PASSWORD_BREACH_TIMEOUT_SECONDS` | The longest wait on the breached password check, 1 to 10. Default 3. | no | no | `3` | default |
| `SESSION_MAX_AGE_DAYS` | A signed-in session's lifetime. Default 30. | no | no | `30` | default |
| `SESSION_IDLE_DAYS` | Days unused before a signed-in session ends. Default 7. | no | no | `7` | default |
| `ORGANIZER_SESSION_MAX_AGE_DAYS` | Session lifetime for Organizer members and Club Roles (ADR 0057). Default 7, or `SESSION_MAX_AGE_DAYS` when lower. | no | no | `7` | default |
| `ORGANIZER_SESSION_IDLE_DAYS` | Idle limit for Organizer members and Club Roles. Default 1. | no | no | `1` | default |
| `SIGN_IN_DEVICE_COOKIE_DAYS` | How long a browser or app is remembered for sign-in emails. Default 365. | no | no | `365` | default |
| `TERMS_OF_SERVICE_VERSION` | The Terms of Service version sign-up requires (ADR 0026). Raising it holds every Account on the API until it accepts (ADR 0082). Default in settings. | no | no | `9` | default |
| `PRIVACY_POLICY_VERSION` | The Privacy Policy version sign-up requires (ADR 0026). Raising it holds every Account on the API until it accepts (ADR 0082). Default in settings. | no | no | `31` | default |
| `MATCH_CONFIRMATION_EXPIRY_DAYS` | Days before a pending match is voided (ADR 0013). Default 30. | no | no | `30` | default |
| `MATCH_DISPUTE_EXPIRY_DAYS` | Days a disputed match, or a dispute of an organizer's void (ADR 0131), waits for a resolution (ADR 0034). Default 30. | no | no | `30` | default |
| `MATCH_DUPLICATE_HOLD_DAYS` | Days a possible duplicate flag stays open (ADR 0034). Default 14. | no | no | `14` | default |
| `UNUSUAL_SUBMISSION_FIRST_MATCHES` | Unusual submission flag: an Organizer's first matches (ADR 0049). Default 25. | no | no | `25` | default |
| `UNUSUAL_SUBMISSION_BATCH_SIZE` | Unusual submission flag: matches in one upload. Default 100. | no | no | `100` | default |
| `UNUSUAL_SUBMISSION_DAILY_MATCHES` | Unusual submission flag: a submitter's matches in one UTC day. Default 200. | no | no | `200` | default |
| `UNUSUAL_SUBMISSION_PLAYER_DAILY_MATCHES` | Unusual submission flag: a player's matches on one date (ADR 0052). Default 30. | no | no | `30` | default |
| `ORGANIZER_TRIAL_MATCHES` | Confirmed matches a new Organizer's trial needs before it ends (ADR 0064). Default 25. | no | no | `25` | default |
| `ORGANIZER_TRIAL_DAYS` | Days since verification before a new Organizer's trial can end (ADR 0064). Default 30. | no | no | `30` | default |
| `ORGANIZER_TRIAL_DAYS_BASIC` | The shortest trial, in days, for an Organizer verified on basic evidence (#372, ADR 0064); at least `ORGANIZER_TRIAL_DAYS`. Default 90. | no | no | `90` | default |
| `PARTNER_TRIAL_MATCHES` | Confirmed direct matches a Partner Application's trial needs before it ends (ADR 0128). Default 25. | no | no | `25` | default |
| `PARTNER_TRIAL_DAYS` | Days since its direct submission approval before a Partner Application's trial can end (ADR 0128). Default 30. | no | no | `30` | default |
| `PARTNER_REVIEW_FLAG_COUNT` | Unusual submission flags on a Partner Application's direct matches in the review window, first matches flags left out, that open an app review (#560, ADR 0128). Default 3. | no | no | `3` | default |
| `ORGANIZER_REVIEW_WINDOW_DAYS` | Days back the moderator review counts disputes and flags, and the window for the Re-review flag count (#394) and the app review flag count (#560). Default 90. | no | no | `90` | default |
| `ORGANIZER_VERIFICATION_REQUEST_DAYS` | Days an Organizer has to answer a moderator's question before its verification request closes (#394). Default 14. | no | no | `14` | default |
| `ORGANIZER_REREVIEW_FLAG_COUNT` | Unusual submission flags in the review window, first matches flags left out, that put a verified Organizer back into review (#394). Default 3. | no | no | `3` | default |
| `ORGANIZER_CREATE_LIMIT_PER_ACCOUNT` | Organizers an Account may be an admin of. Default 5. | no | no | `5` | default |
| `ORGANIZER_OPEN_INVITES_LIMIT` | Unexpired invites an Organizer may have. Default 50. | no | no | `50` | default |
| `ORGANIZER_INVITE_DAYS` | Days an Organizer invite link works. Default 7. | no | no | `7` | default |
| `ORGANIZER_STEP_UP_SECONDS` | How recent a second factor step must be for an authority change, a results upload, or its preview (ADR 0057). Default 300. | no | no | `300` | default |
| `ORGANIZER_NEW_MEMBER_HOLD_HOURS` | Hours a new Organizer member waits for authority. Default 24; 0 turns it off. | no | no | `24` | default |
| `CLUB_CREATE_LIMIT_PER_ACCOUNT` | Clubs an Account may be an admin of (ADR 0055). Default 5. | no | no | `5` | default |
| `CLUB_OPEN_INVITES_LIMIT` | Unexpired invites a Club may have. Default 50. | no | no | `50` | default |
| `CLUB_INVITE_DAYS` | Days a Club invite link works. Default 7. | no | no | `7` | default |
| `PARTNER_APPLICATIONS_PER_ACCOUNT` | Partner Applications an Account may own that are not revoked before registering another is refused. Default 5. | no | no | `5` | default |
| `PARTNER_CLIENT_SECRET_OVERLAP_HOURS` | Hours a Partner Application's previous client secret still works after its owner rotates it (#118). 0 ends it at rotation. Default 24. | no | no | `24` | default |
| `WEBHOOK_ENDPOINTS_PER_APPLICATION` | Webhook endpoints a Partner Application may keep before creating another is refused (#84). Default 5. | no | no | `5` | default |
| `WEBHOOK_SECRET_OVERLAP_HOURS` | Hours a webhook endpoint's old signing secret stays valid after a rotation (#84). 0 ends it at rotation. Default 24. | no | no | `24` | default |
| `WEBHOOK_MAX_ATTEMPTS` | Times OPEN tries to send one webhook event (#86), 1 to 10. With 8 tries the last one comes 18 to 23 hours after the first. Default 8. | no | no | `8` | default |
| `WEBHOOK_DISABLE_AFTER_FAILED_EVENTS` | Webhook events that must have ended without delivery before OPEN turns off an endpoint that gave no 2xx for 72 hours (#87), 1 to 100. They must also have ended on 3 different days. Default 5. | no | no | `5` | default |
| `API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE` | Webhook URL checks that resolve a name, per Partner Application per minute (#84), counted after the ownership check. Default 5. | no | no | `5` | default |
| `API_WEBHOOK_URL_CHECK_THROTTLE_PER_DAY` | The same, per day. Default 50. | no | no | `50` | default |
| `SENTRY_DSN` | Sentry's project DSN (#65). Empty means Sentry is off and nothing is sent. | no | yes | `https://<public key>@<host>/<project id>` | console |
| `SENTRY_ENVIRONMENT` | The environment events carry. Empty means `development` with DEBUG on, `production` with it off. | no | no | `production` | default |
| `SENTRY_RELEASE` | The release events carry: the full commit SHA the image was built from. Empty means none. | no | no | `0123456789abcdef0123456789abcdef01234567` | image |
| `SENTRY_TRACES_SAMPLE_RATE` | The share of requests and tasks traced, 0 to 1. Default 0.05. | no | no | `0.05` | default |
| `SENTRY_ENABLE_LOGS` | Sends a copy of the runtime log lines to Sentry (ADR 0183). Default off. Production turns it on when the pilot opens: see [the runbook](docs/runbook.md#turn-on-sentry-logs). | no | no | `false` | default |
| `STATUS_CHECKS_ALERT_ENABLED` | Turns on the alert for stopped checks of the public status page (#544, ADR 0112): the worker reads GitHub's public API every 15 minutes. The alert goes out through Sentry. Default off: no request is made. | no | no | `false` | spec |
| `OPERATIONS_APP_PLATFORM_URL` | The link to the app in App Platform on the staff Operations pages (#806), an https URL. Empty leaves it out. It holds an app id. | no | yes | `https://cloud.example.org/apps/<app id>` | console |
| `OPERATIONS_SENTRY_URL` | The same, to the project in Sentry. It holds account names. | no | yes | `https://<organization>.example.org/issues/` | console |
| `OPERATIONS_STATUS_URL` | The same, to the public status page. | no | no | `https://status.example.org/` | spec |
| `OPERATIONS_RUNBOOK_URL` | The same, to `docs/runbook.md`. A warning, a problem, or "Unavailable" links to its section there. | no | no | `https://code.example.org/docs/runbook.md` | spec |
| `OPERATIONS_POSTGRES_DISK_GIB` | The size of the Postgres cluster's disk in whole GiB, 1 to 100000, for the same pages (#809). Empty means not known: the pages then show the size of the database without a limit. Change it when the cluster grows. | no | no | `10` | spec |
| `OPERATIONS_VALKEY_MEMORY_GIB` | The same, for the memory of the Valkey cluster. Used only when Valkey gives no limit itself. | no | no | `1` | spec |
| `PORT` | gunicorn's port. Default 8000. Process environment only. | no | no | `8000` | App Platform |
| `WEB_CONCURRENCY` | gunicorn worker processes. Default 2. Process environment only. | no | no | `2` | default |

`.env.example` explains each value's format and range, and `.claude/rules/settings.md` gives the details. These are not read from the environment:

- OAuth scopes, grant types, PKCE, the code lifetime (60 seconds), and the refresh token grace period (0) are fixed in `OAUTH2_PROVIDER` in `config/settings.py` (#28, #75), and so are Log in with OPEN's pending request lifetime and the PWA's sign-in and consent routes (ADR 0115), not read from the environment.
- Social login's rules (#176, ADR 0151) are fixed in `config/settings.py`, not read from the environment: Google's scopes, PKCE, and online access (`GOOGLE_PROVIDER_OPTIONS`), Facebook's Graph API version, scopes, and fields (`FACEBOOK_PROVIDER_OPTIONS`), and never signing in by an address. A provider's three variables are in the table above. Settings refuse a provider turned on without both credentials, and one credential set without the other.
- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_DEFAULT_REGION` are read by boto3, not settings, and only if email moves to Amazon SES (see [Email](#email)).

The PWA's static site (`app` in `.do/production.yaml`) gets two variables at build time only. The frontend reads them, not Django. `.do/sites.yaml` sets no variables.

| Build variable | Purpose | Value in the spec |
| --- | --- | --- |
| `PUBLIC_API_MOCK` | Turns the frontend's mock API off in the production build. | `off` |
| `APP_COMMIT` | The deployed commit the Profile page shows (#349). | `${_self.COMMIT_HASH}` |

### Local services

Migrations and tests need the Postgres that `DATABASE_URL` points to. When `DIRECT_DATABASE_URL` is set (see [Connection pool](#connection-pool)), `migrate` uses the database it points to. `compose.yaml` runs Postgres and Valkey for local development, and the values in `.env.example` point at them. Docker must be running.

`--wait` returns once both services are healthy. The services listen on `127.0.0.1` only: Postgres on port 5432 and Valkey on 6379. Stop any other Postgres, Redis, or Valkey on those ports first. `docker compose down` stops them and keeps the data; `docker compose down -v` also deletes it. To run the app in a container on http://127.0.0.1:8000 instead of with `runserver` on the host, use `docker compose --profile web up -d --wait`. It uses the same port as `runserver`, so stop one before starting the other. The same profile also starts a Celery worker and beat. Beat waits until the migrations are applied, so run `uv run python manage.py migrate` first.

### Tests

`uv run pytest` reports coverage and fails if it drops below the floor set in `pyproject.toml`. That floor counts all of `apps` and `config`, so when you run only some tests (one file, or `-k`), add `--no-cov`. Add `-n auto` to run the tests in parallel, one worker per CPU. Each worker creates its own test database. CI also splits the tests into six shards: add `--shard 1/6 --no-cov` to run only the first.

These times are rough, measured on 2026-12-29, and they grow as tests are added. On a 24-core machine, the quick check in [Quick start](#quick-start) (139 tests) took 14 seconds when little else was running, and 46 and 65 seconds when the machine was busy with other tests. Five runs of the full suite with `-n auto` (24 workers, about 24,000 tests) took about 20 to 29 minutes, with other work running on the machine. In CI, over 12 successful runs, each of the six shard jobs took about 8 to 16 minutes, including setup, such as installing dependencies. They run at the same time, so all six were done 13 to 16 minutes after the first one started. The full suite in one process was not timed.

### Background tasks

Background tasks run in Celery workers, with Valkey as the broker at the same `REDIS_URL` as the cache. To run a worker and the periodic task scheduler on the host:

```bash
uv run celery -A config worker -Q ratings,email,webhooks,default -l info
uv run celery -A config beat -l info
```

Run only one beat process. Tests run tasks eagerly, so they need no worker and no broker.

The web process, the worker, and beat write every log record to stdout as one JSON object per line, with a request ID or the task's name, id, and queue, and never emails, tokens, request bodies, or the private admin path (written `/[admin]`). For exceptions, the formatter never writes an exception's text from the record's exception info, a message that quotes an exception as an argument, or is the record's own exception or its text, gets the class name instead, and Celery's task lines name the exception's class only; any other text a library puts in a message is only scrubbed (ADR 0076). Only OPEN's own code, Celery, and Django log at INFO; every other library logs warnings and errors only. Levels are fixed in settings, so Celery's `-l` flag has no effect. Every response carries the request's ID in its `X-Request-ID` header. Beat sends the `config.heartbeat` task every 5 minutes, and the staff Operations page shows when a worker last ran it. When something breaks in production, see the [runbook](docs/runbook.md).

### Serving like production

To serve the app the way production does, with `DJANGO_DEBUG` off, collect the static files first and then start gunicorn. gunicorn reads `gunicorn.conf.py`, which takes `PORT` (default 8000) and `WEB_CONCURRENCY` (default 2 workers) from the process environment, not from `.env`. With `DJANGO_DEBUG` off, settings redirect plain http to https, so a local request needs the `X-Forwarded-Proto: https` header that the hosting proxy would set, and `DJANGO_ALLOWED_HOSTS` must name the host you request (for example `127.0.0.1`). The two health checks answer a plain http request with any host (see [App Platform](#app-platform)). `FRONTEND_URL` must be https, for example `https://app.example.org`, `ADMIN_URL` must name the admin's private path, for example `staff-x7k2/` (never `admin/`, the local default), `FIELD_ENCRYPTION_KEYS` must hold at least one key (see [Settings](#settings)), `VAPID_PRIVATE_KEY` and `VAPID_SUBJECT` must be set (see `.env.example`), `EMAIL_BACKEND` must name a backend that sends (Resend's also needs `RESEND_API_KEY`), and `DEFAULT_FROM_EMAIL` must be set (see [Email](#email)). `DATABASE_URL` and `REDIS_URL` may stay plain (no TLS, no password) only while their host is `localhost` or a loopback IP, as in `.env.example`; any other host needs TLS and a password (ADR 0087). So the compose `web` profile, whose hosts are `db` and `cache`, does not start with `DJANGO_DEBUG` off: run it with DEBUG on.

```bash
uv run python manage.py collectstatic --noinput
uv run gunicorn
```

With `DJANGO_DEBUG` off, the admin and the API docs pages (`/api/v1/docs` and `/_allauth/openapi.html`) return an error until `collectstatic` has run. This also applies to `runserver` with `DJANGO_DEBUG` off. The compose `web` profile needs `DJANGO_DEBUG` on (see above and ADR 0087).

The admin lets in only a staff Account with two-factor authentication by an authenticator app (TOTP, ADR 0043) or, when `ADMIN_WEBAUTHN_ORIGIN` is set, by a passkey (ADR 0158), one made with `createsuperuser` included. While `ADMIN_REQUIRE_PASSKEY` is on, it takes only a passkey, and the last sentences of this paragraph say what changes. Set it up first through the account endpoints: sign in, verify the address, reauthenticate (`auth/reauthenticate`), then add TOTP at `/_allauth/{client}/v1/account/authenticators/totp`, or a passkey in the web app. Until then the admin shows only a page asking for it, and the API answers its requests with 403 `mfa_required`. An Account made with `createsuperuser` or in the admin has accepted no agreement, so after that the API answers 403 `agreements_required` until it accepts the current versions (`POST /api/v1/accounts/me/agreements`, ADR 0082). The admin is not affected. The admin's login page (at `ADMIN_URL`, `admin/` locally) asks for the password and then a code from the authenticator app; it signs in through allauth's browser endpoints. With `ADMIN_WEBAUTHN_ORIGIN` set to the admin's own origin (locally `http://localhost:8000`, with `WEBAUTHN_RP_ID=localhost`), it also takes a passkey, alone or after the password. Players add passkeys in the web app, never on this page. A staff member's passkey always needs its PIN, fingerprint, or face check, so a security key must have a PIN. A password reset keeps a staff member's passkeys; someone locked out follows the [runbook](docs/runbook.md). A session opens the admin for `ADMIN_SESSION_SECONDS` (default an hour) after its latest code or passkey, and a change needs one from the last `ADMIN_REAUTHENTICATION_SECONDS` (default five minutes): otherwise the login page asks for a new one. With `ADMIN_REQUIRE_PASSKEY` on, the login page never asks for a code, a code opens nothing there and confirms no change, and staff who have a passkey need it to add or remove one. Run `uv run python manage.py check_staff_passkeys` before you turn it on: it lists, by Account id, the staff and how many passkeys each has, and fails when somebody would be locked out (`docs/runbook.md`, "Require a passkey for staff in the admin").

With `DJANGO_DEBUG` off, the session and CSRF cookies are named `__Host-sessionid` and `__Host-csrftoken` (with it on, `sessionid` and `csrftoken`), so a web app that reads the CSRF token must use the name for its mode. Every response but a rating card's carries a Content Security Policy that allows scripts, styles, and requests from the same origin only (ADR 0040). It is enforced with `DJANGO_DEBUG` off and report-only with it on; set `CSP_REPORT_ONLY` to `true` or `false` to choose. The rating card has its own policy, always enforced, which allows no script and lets only the sites of the app it was made for frame it (ADR 0149); the first version, which shows no rating, any site may frame. A request that declares a body over 2.5 MiB gets a 413 before it is read, except a CSV results upload or its preview, which has its own limit.

### Production image

The `Dockerfile` builds the image production runs. It installs only the runtime packages from `uv.lock`, collects the static files at build time, and runs as a non-root user. The image has no uv, git, tests, or dev packages. `.dockerignore` lets only the app's files into the build, so a `.env`, key, or local database in your checkout never reaches the image. Pass every setting as an environment variable when you run it.

```bash
docker build -t open-backend .
```

The default command is gunicorn, which reads `gunicorn.conf.py`, so `PORT` and `WEB_CONCURRENCY` come from the environment. With `DJANGO_DEBUG` off, a container starts only when `DATABASE_URL` and `REDIS_URL` name `localhost` or a loopback IP (with `--network host`, so they reach the host's services) or use TLS with a password (ADR 0087, see [Serving like production](#serving-like-production)). The same image runs migrations, the Celery worker, and beat when you give it another command:

```bash
docker run --rm --env-file prod.env open-backend python manage.py migrate
docker run --rm --env-file prod.env -e PORT=8000 -p 8000:8000 open-backend
docker run --rm --env-file prod.env open-backend celery -A config worker -Q ratings,email,webhooks,default -l info
docker run --rm --env-file prod.env open-backend celery -A config beat -l info
```

Here `prod.env` is a file of settings you keep outside the repository. Run one beat process only.

### Connection pool

Production can reach Postgres through a PgBouncer connection pool in transaction mode, such as a DigitalOcean connection pool (ADR 0038). Then `DATABASE_URL` is the pool's connection string and `DIRECT_DATABASE_URL` is the database's own. A DigitalOcean pool's connection string names the pool as its database, not the database itself, so the two URLs differ in more than the port. `DATABASE_POOLED=true` turns on pooled mode, and a non-blank `DIRECT_DATABASE_URL` turns it on too. `DATABASE_POOLED=false` with a `DIRECT_DATABASE_URL` stops startup. Production sets `DATABASE_POOLED` for every component and `DIRECT_DATABASE_URL` on the `migrate` job only, so web, worker, and beat never hold the owner's credentials (ADR 0087). In pooled mode:

- Requests, Celery tasks, and beat use the pool. A request or task closes its connection when it ends. Beat keeps one connection open, which PgBouncer serves like any other client.
- With `DIRECT_DATABASE_URL` set, `manage.py migrate` from the command line with no `--database` points the default connection at the direct database for its own process, so every migration, data migrations included, runs on the direct connection. The image's `python manage.py migrate` does this too. An explicit `--database` is honored as given (`--database default` goes through the pool), and so is an in-process `call_command("migrate")`, which never rebinds. In pooled mode without `DIRECT_DATABASE_URL`, `manage.py migrate` with no `--database` refuses to run, naming `DATABASE_POOLED` and `DIRECT_DATABASE_URL`; pass `--database default` to go through the pool on purpose. That includes the read-only `migrate --check` and `migrate --plan` in a web console after the rollout, which need `--database default` too.
- Settings refuse `prepare_threshold`, `assume_role`, and `pool` in the `DATABASE_URL` query, because a pool in transaction mode cannot serve them.

Leave `DATABASE_POOLED` and `DIRECT_DATABASE_URL` empty when `DATABASE_URL` is the database itself, as in local development and CI. These protections (closed connections, no server-side cursors, refused URL options) apply only in pooled mode, so a pool URL in `DATABASE_URL` with neither variable set runs unprotected.

Size the pool for client connections at their busiest. Each gunicorn worker (`WEB_CONCURRENCY`, sync workers) holds at most one connection per instance, each Celery worker child process holds one (the worker's `--concurrency`, which defaults to the number of CPUs), and beat holds one. Multiply by the number of instances. PgBouncer accepts many more client connections than its pool size and queues clients while every server connection is busy. A transaction that waits for a lock keeps its server connection for the whole wait, so lock waits use up the pool too. Migrations use direct connections, outside the pool, and these count against the cluster's own connection limit.

To try the pool locally, start PgBouncer in transaction mode on 127.0.0.1:6432, with prepared statements off and a small pool. Its config is inline in `compose.yaml` (a `configs` block with `content`), which needs Docker Compose 2.23.1 or later:

```bash
docker compose --profile pgbouncer up -d --wait
```

Then set `DATABASE_URL=postgres://open@localhost:6432/open` and `DIRECT_DATABASE_URL=postgres://open@localhost:5432/open`. PgBouncer routes every database name to the compose Postgres, so the tests run through it too. At the end of such a run, the test databases cannot be dropped, because PgBouncer still holds idle server connections to them: pytest warns and leaves them behind. Drop them from Postgres afterwards with `DROP DATABASE ... WITH (FORCE)`, or restart PgBouncer before the next run.

With `DJANGO_DEBUG` off, settings trust the `X-Forwarded-Proto` header to tell https from http. So run the web container only behind the hosting proxy, which sets that header, and never let clients reach it directly. To test it locally, send `X-Forwarded-Proto: https` with each request, as in [Serving like production](#serving-like-production).

### App Platform

Production runs on DigitalOcean App Platform, from one app spec: `.do/production.yaml` (app `open-backend-production`). There is no staging environment, to keep costs down: changes are tried in local development (the compose services, and the production image as in [Serving like production](#serving-like-production), which with `DJANGO_DEBUG` off needs loopback data store hosts, `--network host`, or TLS URLs, ADR 0087), then deployed to production. The spec has:

- `web`: the image's gunicorn on port 8000. Its readiness check is `/api/v1/health/ready`, which stops traffic while the database or cache is down. A database connect gives up after 5 seconds, and the query runs under a 2 second `SET LOCAL statement_timeout`, so a slow Postgres fails the check (ADR 0088). Once the database and the cache both answer, the process also compares the release it runs with the last one stored, at most every 4 minutes, and stores a change. That can add about 2 seconds on a slow Postgres (#817). The 2 second bound does not cover a wait in the pool's queue for a server connection, which lasts up to the pool's `query_wait_timeout` (PgBouncer's default is 120 seconds), past gunicorn's worker timeout (ADR 0042). Nothing in the check bounds a Postgres that goes silent while the check holds a server connection (PgBouncer's own `query_timeout` is off by default; DigitalOcean's pool setting is unchecked), so gunicorn's 30 second worker timeout ends that request. See [After the app exists](#after-the-app-exists). Its liveness check is `/api/v1/health/live`, which restarts the container only when the process stops answering.
- `worker`: `celery -A config worker -Q ratings,email,webhooks,default -l info --concurrency 1 --max-memory-per-child 150000`, every queue. It runs one child process: two children and the main process filled about 90% of the 512 MB instance while idle. A child that grows past about 150 MB is replaced after its task finishes.
- `beat`: `celery -A config beat` with the database scheduler, exactly one instance. During a deploy App Platform may run the old and the new beat together for a short time, so a periodic task can be sent twice. Every task must already be safe to run twice (ADR 0006).
- `migrate`: a pre-deploy job, `python manage.py migrate`. It runs before each deploy goes live and migrates on the direct connection by itself, with its own `DIRECT_DATABASE_URL` (ADR 0038, ADR 0087); without it, it refuses to run. A failed migration stops the deploy. The release that encrypts personal data (ADR 0046) must deploy with no traffic to the old release, before production opens to players or with the app stopped while `migrate` runs: the old release keeps serving during the pre-deploy job, and after the data migrations it would read tokens as plain values and write plain-text Players and TOTP secrets that the new release cannot read.
- `app`: the PWA's static site (#304), built from the public repository `openpickleball/frontend` (`app/`, branch `main`) with `pnpm build && pnpm check:build`, serving `build/` with `index.html` for every path that has no file. Its build gets `PUBLIC_API_MOCK=off` and `APP_COMMIT` (the deployed commit, `${_self.COMMIT_HASH}`, #349), both at build time only. Its source is `git`, not `github`, so App Platform needs no access to the organization and a frontend merge never deploys anything: a frontend change goes live with a deploy of the production app (a backend release, or a frontend release, see [Releases and deploys](#releases-and-deploys)), which also redeploys `web`, `worker`, and `beat` and runs `migrate`. The other way round, every deploy of the production app builds frontend `main` at its head. It ships whatever `main` holds, and if `main` fails its build (or the buildpack's Node version does not fit), the whole deploy fails, a backend-only change, a hotfix, or a secret change in the console included.
- `pg`: a managed Postgres cluster (`open-production-pg`), database `open`, user `open`.
- `valkey`: a managed Valkey cluster (`open-production-valkey`), the cache and Celery broker (ADR 0006). DigitalOcean's Valkey takes TLS only (`rediss://`).

Every service, worker, and job runs the same image on the smallest instance size, `apps-s-1vcpu-0.5gb`. The variables are set once, at app level, so every component gets them, and each is `RUN_TIME`, so none reaches the static build of `app`. `DATABASE_URL` is the pool `open-pool`, a secret holding the pool's own connection string (the binding `${pg.open-pool.DATABASE_URL}` did not resolve to a connection string on production, #62), `DATABASE_POOLED` is `true` (pooled mode, ADR 0038), `REDIS_URL` the Valkey cluster (`${valkey.DATABASE_URL}`), and `DJANGO_ALLOWED_HOSTS` the two hosts, `api.openpb.org,app.openpb.org`. `CSRF_TRUSTED_ORIGINS` stays unset (see [Domains](#domains)). `FRONTEND_URL` is `https://app.openpb.org` (#182), where the links in verification and reset emails open the PWA. `BACKEND_URL` is `https://api.openpb.org`, the primary domain, whose `/static/` path serves the logo emails show (ADR 0044, ADR 0104). `CLIENT_IP_HEADER` stays at its default, `do-connecting-ip`. Profile pictures and Club pictures (ADR 0107, ADR 0172) are stored in the private Space `open-storage` in `sfo3` (`PROFILE_PICTURES_BUCKET`, `PROFILE_PICTURES_REGION`, and `PROFILE_PICTURES_ENDPOINT_URL` `https://sfo3.digitaloceanspaces.com`). Keep all five picture storage variables set: with none of them every picture call fails, with only some of them the app does not start (a missing region alone is not noticed), and removed pictures are deleted from the Space only while it is reachable. The one variable set on a component is `DIRECT_DATABASE_URL`, the database itself (`${pg.DATABASE_URL}`, as the owner `open`), on the `migrate` job alone, so only migrate holds the owner's credentials (ADR 0087).

When a live spec still sets `DIRECT_DATABASE_URL` at app level (from before #103), move it in this order. First deploy a release that reads `DATABASE_POOLED`; the old spec keeps working with it, since the direct URL still turns on pooled mode. Then edit the live spec: add app-level `DATABASE_POOLED=true` (`RUN_TIME`), remove app-level `DIRECT_DATABASE_URL`, and add it to the `migrate` job's envs as `${pg.DATABASE_URL}`. In the other order, web, worker, and beat would run unpooled through the transaction-mode pool. Afterwards, check that the migrate job's log shows the migrations ran, that `python manage.py shell -c "from django.conf import settings; import os; print(sorted(settings.DATABASES), 'DIRECT_DATABASE_URL' in os.environ)"` in the web console prints `['default'] False`, and that `/api/v1/health/ready` answers 200. After this change, roll back only to a release that reads `DATABASE_POOLED` (the first tag with #103, or later). An older release ignores it, so once the live spec has no app-level `DIRECT_DATABASE_URL`, web, worker, and beat would run unpooled through the transaction pool, with no startup error. If a rollback past it cannot be avoided, first put `DIRECT_DATABASE_URL` back at app level, which hands the owner's credentials to web, worker, and beat again (ADR 0087), and remove it from app level again after rolling forward.

The spec holds no secret values. `DATABASE_URL` (the pool's connection string), `DJANGO_SECRET_KEY`, `FIELD_ENCRYPTION_KEYS` (see [Settings](#settings)), `VAPID_PRIVATE_KEY` and `VAPID_SUBJECT` (web push, ADR 0075; the subject is not secret but is set with the key), `RESEND_API_KEY`, `ADMIN_URL` (the admin's private path, such as `staff-x7k2/`, never `admin/`), `PROFILE_PICTURES_ACCESS_KEY_ID` and `PROFILE_PICTURES_SECRET_ACCESS_KEY` (a Spaces key limited to the pictures bucket, read and write; with `PROFILE_PICTURES_BUCKET` set, the app refuses to start without them), `GOOGLE_SECRET` (the Google OAuth client's secret; with Google sign-in on, the app refuses to start without it), `SENTRY_DSN` (optional, see [Error monitoring](#error-monitoring)), and `OPERATIONS_APP_PLATFORM_URL` and `OPERATIONS_SENTRY_URL` (optional links on the staff Operations pages; not secret, but they hold account ids) are declared as secrets with no value. Set them in the App Platform console, or in a spec exported from the running app, where App Platform shows them encrypted (`EV[...]`). Never commit a value.

App Platform's HTTP health probes reach the container directly, over plain http, with a Host header that `DJANGO_ALLOWED_HOSTS` refuses. `HealthProbeMiddleware` (`config/health_probe.py`, ADR 0042) answers a GET of exactly the two health paths in that case. Every other request keeps the host check and the https redirect.

#### Alerts

The spec raises an app alert when a deploy fails (`DEPLOYMENT_FAILED`) and when a domain fails (`DOMAIN_FAILED`). DigitalOcean documents that a new app gets failed deploy and failed domain alerts by default. Listing app alerts in the spec is expected to replace those defaults, which is unchecked, so both are listed; listing them is harmless either way, and the app has two custom domains. `web`, `worker`, and `beat` each alert when CPU or memory stays above 80% for five minutes, and on any restart (`RESTART_COUNT` above 0.5 in five minutes, so at least one restart) (ADR 0088). The spec names no destinations: emails and webhook URLs never go in this public file. DigitalOcean documents that an alert with no destinations emails the team's default address; this is unchecked here. Setting destinations is a required owner step (see [After the app exists](#after-the-app-exists)). `config/tests/test_app_spec.py` checks the rules and that the spec names no destination.

The Deploy workflow pins the live spec, not this file, so once the app exists an alert change in `.do/production.yaml` reaches production only when a maintainer applies it by hand, as for any spec change (see [Releases and deploys](#releases-and-deploys)).

#### Domains

The app answers on two hosts (ADR 0061, ADR 0063):

| Host | Paths that reach Django | Who uses it |
| --- | --- | --- |
| `api.openpb.org` (primary) | every path, the admin at `ADMIN_URL` included | partners, staff |
| `app.openpb.org` (alias) | `/api/`, `/_allauth/`, and `/oauth/` only | the PWA, same-origin |

Every other path on `app.openpb.org` goes to the PWA's static site, `app`, through its catch-all rule `/`, listed after the three Django rules. Each ingress rule names its host and keeps its path prefix. App Platform does not document the order it tries rules in, so on each host no rule comes after a shorter prefix of it, and first match and longest prefix give the same result. The admin is on `api.openpb.org` only. No rule routes the app's `ondigitalocean.app` host, and `DJANGO_ALLOWED_HOSTS` leaves it out, so Django refuses it (400) if a request there ever reaches it; App Platform's health probes go straight to the container and still pass. `CSRF_TRUSTED_ORIGINS` stays empty: listing either host would let its pages pass the origin check on the other. Adding a host means changing `domains`, `ingress`, and `DJANGO_ALLOWED_HOSTS` together; `config/tests/test_app_spec.py` checks that they agree.

DNS for `openpb.org` is not on DigitalOcean, so the spec sets no `zone`. At the DNS provider, each host is a CNAME to the app's `ondigitalocean.app` host, with the provider's proxy off (DNS only), so App Platform can issue the certificate and `do-connecting-ip` carries the player's IP. App Platform shows the host to point at under the app's Settings, Domains, once the app exists (#62).

#### Before the first deploy

The spec does not set these. #62 and #63 do, by hand:

- Create the Postgres and Valkey clusters with the cluster names above, in one region. The spec leaves `region` unset: set the app's `region` to the clusters' region right after the app is created, with the secret values (see the step below).
- Create the database `open` and its owner `open`, which a new cluster does not have: `doctl databases db create <cluster-id> open` and `doctl databases user create <cluster-id> open`. Then create the runtime database user `open_app` (`doctl databases user create <cluster-id> open_app`), then the pool `open-pool` in transaction mode on database `open` for user `open_app`: `doctl databases pool create <cluster-id> open-pool --size 10 --mode transaction --db open --user open_app`. Requests and tasks connect through the pool as `open_app`; `migrate` connects as `open` (ADR 0087).
- Set Valkey's eviction policy to `volatile-lru`: `doctl databases configuration update <cluster-id> --engine valkey --config-json '{"valkey_maxmemory_policy":"volatile-lru"}'`. Valkey holds the cache and the Celery queues. Cache and throttle keys all expire, and queued tasks never do, so `volatile-lru` evicts only cache keys. An `allkeys-*` policy could drop queued tasks, and `noeviction` would make every cache write fail once Valkey is full.
- Recommended: set Valkey's idle timeout to 0, so it never closes an idle client connection: `doctl databases configuration update <cluster-id> --engine valkey --config-json '{"valkey_timeout":0}'`. A new cluster starts at 300 seconds. A task runs every minute (`send-due-webhook-events`), so the worker's and beat's main connections seldom sit idle that long, but a connection a process uses less often, such as a web process's cache connection at a quiet time, can. The app recovers from a closed connection (the cache, task publishes, and the worker's acks and unacked writes retry once on a new connection, and the worker reopens its waiting connection itself, #468), so the default is not an outage, but at 0 the app seldom has to. [Data store access](docs/runbooks/data-store-access.md), section 7, has the check.
- Make user `open` the owner of database `open`: as `doadmin`, run `ALTER DATABASE open OWNER TO open;`. On Postgres 15 and later the `public` schema belongs to the database owner, so a user that does not own the database cannot create tables, and the first migrate fails. `open` owns every table, the audit table included, and the runtime user `open_app` owns none.
- Before the first deploy, once `open_app` exists and `open` owns the database, run `docs/runbooks/app-user-grants.sql` as `open`. No table exists yet: it sets the default privileges, so the tables the first migrate creates are granted to `open_app` and the first readiness check passes. Right after the first deploy, run it again to apply the audit table's rules (only SELECT and INSERT for `open_app`). Until then `open_app` holds UPDATE and DELETE on the audit table; the append-only trigger and the ORM still refuse them. See [Data store access](docs/runbooks/data-store-access.md), section 3.
- Before the pilot opens, or as soon as the first real player signs up if that comes first, set up the off-platform backup on its Droplet in the backup's own DigitalOcean team, and the backup user `open_backup` on production's Postgres ([Off-platform backup setup](docs/runbooks/offsite-backup-setup.md), summarized in [Off-platform backups](#off-platform-backups)).
- Let App Platform read the image on GHCR, `ghcr.io/openpickleball/backend`: make the package public, or set `registry_credentials` on each backend component's `image` in the live spec (a GitHub token that can read packages, which App Platform stores encrypted). The pin script keeps that key. Then create the app from the repository spec pinned to an image digest, as in [Releases and deploys](#releases-and-deploys). No `main` tag is published.
- Right after creating the app, set the secret values and the app's `region` (the clusters' region): `DATABASE_URL` (the pool's connection string, `connection.uri` in `doctl databases pool get <cluster-id> open-pool -o json`; it connects as `open_app` to database `open-pool` with `sslmode=require`; set it again whenever `open_app`'s password or the pool changes), `DJANGO_SECRET_KEY`, `FIELD_ENCRYPTION_KEYS` (a newly generated Fernet key, backed up apart from the database), `VAPID_PRIVATE_KEY` (a newly generated key, see `.env.example`) and `VAPID_SUBJECT` (a `mailto:` contact), `RESEND_API_KEY`, and `ADMIN_URL` (a path only staff know, letters, digits, hyphens, and underscores ending in `/`). `SENTRY_DSN` is optional: left empty, Sentry stays off. `OPERATIONS_APP_PLATFORM_URL` and `OPERATIONS_SENTRY_URL` are optional too: left empty, the Operations pages leave those links out. The app's first deployment fails until the secret values are set, since settings refuse to start without them (its `migrate` job fails first). Setting them in the App Platform console starts a new deployment.
- Once the app exists, limit each cluster's trusted sources to the app (and, on Postgres only, the backup Droplet's address once the off-platform backup is on, see [Off-platform backups](#off-platform-backups)), and require two-factor authentication on the DigitalOcean team. The `app` trusted source rule names the app's id, so it cannot be set before the app is created. After the first successful deploy and the second grants run, run every check in [Data store access](docs/runbooks/data-store-access.md) (#62, #103).
- Create the `production` GitHub environment, with its secret, variable, reviewers, and tag rule, and the repository tag ruleset on `v*` (see [Environment variables](#environment-variables)).
- On the first deploy, check the PWA's build. `app/package.json` asks for Node 26 (`engines.node`) and pnpm through `packageManager`, and pnpm refuses to install on any other Node major. Check that the buildpack offers Node 26, and that it installs that pnpm version itself: Node 26 no longer ships Corepack. The fix for either failure belongs in the frontend, whose README lists its own checks. The build reads no secret, only `PUBLIC_API_MOCK` and `APP_COMMIT`. Check also that Profile, Help and about, App version on `app.openpb.org` shows the deployed commit. DigitalOcean documents bindable variables at build and run time in general (Dockerfile builds aside) and lists `${_self.COMMIT_HASH}` for static sites, but that this one is filled at build time is unchecked. If it is not, the frontend ignores the value and shows the version alone.
- On the first deploy, confirm that `${valkey.DATABASE_URL}` is Valkey's `rediss://` connection string. DigitalOcean documents `DATABASE_URL` for every database and `REDIS_URL` only for its older Redis engine.

#### After the app exists

These owner steps come from #66. The app alert step needs the app to exist:

- Set the alert destinations, for every alert: `doctl apps update-alert-destinations <app-id> <alert-id> --app-alert-destinations <file>`, with the alert ids from `doctl apps list-alerts <app-id>`. The file is YAML with an `emails:` list of addresses and, optionally, `slack_webhooks:`, a list of entries with `url` and `channel`, for example `emails: [maintainer@example.org]`. DigitalOcean requires each email to belong to a member of the DigitalOcean team with access to the app. Use the maintainers' real addresses only in that file, and keep the file out of the repository. This step is required: that an alert with no destinations reaches the team's default address is documented by DigitalOcean but unchecked here. After setting them, `doctl apps list-alerts <app-id> --format ID,Spec.Rule,ComponentName,Emails,SlackWebhooks` shows each alert's destinations. That shows the setting, not delivery: the first real alert confirms delivery, and until one arrives treat delivery as unconfirmed. Whether a later spec update keeps the destinations is unchecked, so run `list-alerts` again after one. (See [Alerts](#alerts).)
- Check the pool's `query_wait_timeout`, how long a client waits in the pool's queue for a server connection. The readiness check's 2 second bound does not cover that wait (ADR 0088). If DigitalOcean lets you change it, set it well under gunicorn's 30 second worker timeout.
- Database alerts: done on 2026-12-08. DigitalOcean Insights alert rules for `open-production-pg` (CPU, memory, and disk above 80%) and `open-production-valkey` (memory above 80%) send to the same maintainer email as the app alerts. They are not in the app spec, so recreate them whenever a cluster is created again. The runbook's [Alerts](docs/runbook.md#5-alerts) section has the rules, their settings, and how to recreate them.

#### Releases and deploys

Two workflows ship the backend (#63). Neither applies `.do/production.yaml`: the live app spec is the one they change. A third, in the frontend repository, also deploys this app (see "A frontend release" below).

- **A merge to main** runs CI. When CI passes on that push, Publish image (`.github/workflows/publish-image.yml`) checks out main, checks in its history that the commit is a full commit SHA on main, and stops if it is not. Only then does it check out the commit. It builds the `Dockerfile` at that commit, with the commit as `SENTRY_RELEASE`, pushes `ghcr.io/openpickleball/backend:<full commit SHA>`, and attaches a build provenance attestation signed for that workflow on main. Nothing is deployed. A tag that exists is never pushed again: a rerun checks the existing image's attestation and revision label as Deploy does, reports its digest, and stops. An image someone else pushed under the tag fails the run, and so does one from an earlier run whose attest step failed. When gh reports no attestation for that image, check the Deploy runs' summaries: only if no release uses it, delete that version in GHCR and rerun Publish image. Any other failure, such as an API error, means rerun Publish image later. Never delete an image a release uses: production may run it, and restarts and rollbacks need it.
- **Set the version first** (#914). The version is written once, in `pyproject.toml`, and the API document's `info.version` comes from it. If main does not already carry the next version, set it in a pull request of its own: `uv version X.Y.Z`, then `uv run python manage.py export_openapi_schema` with `DJANGO_DEBUG=true`. Commit `pyproject.toml`, `uv.lock`, and `openapi/openapi.json`. No other pull request changes the version.
- **What to tag:** only a commit Publish image built, with CI green: a merge commit on main, or the head of a push to main. A commit in the middle of a push has no image.
- **A release** is a tag `vX.Y.Z` on such a commit: the merge commit of the version pull request, or a later one. Push the tag with git first. Take its name from the commit's own document, so the two always agree: `version=$(git show <commit>:openapi/openapi.json | jq -r .info.version)`, then `git tag -a "v$version" <commit> -m "v$version"`, then `git push origin "v$version"`. If git says the tag already exists, the version was not raised: set it first. Then publish a GitHub release for that existing tag, which attaches `openapi/openapi.json`, `changelog.md` (the partner contract's changes since the previous release, generated with oasdiff, ADR 0121), and their attestation bundle `openapi.sigstore.json` (`release.yml`, ADR 0120). Every release needs notes that a person wrote: in plain language, the main changes, what changed for partners, and what to check or do before upgrading. GitHub's generated list of pull requests is not enough on its own, and neither is `changelog.md`, which lists only changes to the partner contract. When a release fixes a publicly known vulnerability in OPEN's own code, name its CVE or GitHub advisory ID in the notes. The workflow comes from the tag, so a tag on a commit from before ADR 0120 gets no attestation: tag a newer commit. To check the workflow first, run Release by hand from main: that dry run attests the document without touching a release. Release fails before it signs anything when the tag and `info.version` differ. If that happens, reject the waiting deploy, set the version, and release from a new tag: `v*` tags are protected, so a tag cannot be moved. Do not create the tag from the release form. The tag push starts Deploy (`.github/workflows/deploy.yml`). Its first job holds no secret: it checks that the tagged commit is on main, waits up to 30 minutes for that commit's image, and verifies the image's attestation (built by Publish image on main) and its revision label (the tagged commit). It writes the tag, commit, and digest to the run summary. On the very first release, GHCR may refuse the read until the first Publish image run has finished: the job fails at once, so rerun Deploy once it has.
- **The partner clients** go out with every backend release, in the same sitting (ADR 0142). Before you approve the deploy, follow [Follow a backend release](https://github.com/openpickleball/clients/blob/main/CONTRIBUTING.md#follow-a-backend-release) in the clients repository. In short: once `openapi.json` and `openapi.sigstore.json` are attached to the GitHub release, start the client release there. If this release removes or changes something partners read, do not approve the deploy until that run waits for approval. An urgent security or privacy fix does not wait. Approve the client run only once the deploy is live: a client can fail on the answers of the release before its own.
- **Approval:** the deploy job runs in the `production` environment, so a required reviewer approves it on the run page after reading that summary. Only one deploy job runs at a time, and none is cancelled midway.
- **Not during the backup window:** do not approve a deploy from 03:17 UTC until the off-platform backup job has finished (its journal on the backup Droplet shows how long it took). `pg_dump` holds a lock on every table for the whole dump, so `migrate` altering a table would wait and the app's queries would queue behind it (ADR 0089). Do not approve a frontend release in that window either. It restarts every backend component and runs `migrate`, which finds nothing to apply, but no deploy should overlap the dump.
- **What the run does:** it reads the live spec, sets `web`, `worker`, `beat`, and `migrate` to the image by digest (no tag), and applies it with `--update-sources` (or starts a new deployment when the spec already has that digest). Either way the PWA is rebuilt from frontend `main` at its head. It waits up to 45 minutes for the deployment to go live, then checks `https://api.openpb.org/api/v1/health/ready`, with retries. The run summary names the tag, commit, digest, deployment id, phase, and readiness check.
- **When the run fails**, what it means depends on where:
  - The deployment ends `ERROR` (a failed `migrate` ends here) or `CANCELED`: App Platform keeps the previous version serving, but the live spec now names the failed digest, so any later deployment (a change in the console, a forced redeploy) would ship that release without approval. A frontend release refuses to start in this state. Before anything else redeploys, roll back with Deploy from the previous tag, or fix forward with a new tag. A migration that ran in part before failing stays applied: check the database first.
  - The deployment ends `SUPERSEDED`: a newer deployment, such as a frontend release, took over before this one went live. Check the Activity tab for what is live now.
  - The readiness check fails, or the wait times out: the new version may be live. Check the Activity tab and the runtime logs, and roll back if needed.
- **Roll back** by running Deploy by hand (Actions, Deploy, Run workflow) and choosing the earlier tag as its ref. Its image is still on GHCR, so nothing is rebuilt, but the PWA is rebuilt from the current frontend `main`, so a rollback ships today's frontend with the old backend. The run uses `deploy.yml` and the pin script as they were at the old tag, so a tag made before this workflow existed cannot be deployed. A deploy job waiting for approval holds the deploy group, and a newer run waits behind it, so reject a release waiting for approval before you roll back. Only one more run waits at a time: a newer waiting run cancels an older waiting one, never the one waiting for approval or running. So a rollback dispatched while a release waits behind a running deploy cancels that release's run: rerun it later if it is still wanted. Migrations are not undone: the old code must still work with the newer schema, so a release whose migrations an older release cannot run with needs a fix forward instead. A run by hand from a branch deploys nothing. Roll back only to a release that reads `DATABASE_POOLED` (the first tag with #103, or later). An older release ignores it, so once the live spec has no app-level `DIRECT_DATABASE_URL`, web, worker, and beat would run unpooled through the transaction pool, with no startup error. If a rollback past it cannot be avoided, first put `DIRECT_DATABASE_URL` back at app level, which hands the owner's credentials to web, worker, and beat again (ADR 0087), and remove it from app level again after rolling forward.
- **A frontend release** redeploys this whole app. A `v*` tag on the head of frontend `main` runs the frontend's Deploy app workflow (`.github/workflows/deploy-app.yml` in `openpickleball/frontend`). After a reviewer of the frontend's own `production` environment approves, it runs `doctl apps create-deployment --force-rebuild` on `open-backend-production`. It changes no spec: `web`, `worker`, and `beat` restart on the digest the live spec already names, and `migrate` runs and finds nothing to apply. Before it starts, it refuses when a deployment is in progress or pending, when the live spec differs from the spec the active deployment runs (an image digest or anything else), or when a newer deployment that ended without going live carries a spec change that is not live. So it never ships a backend release or spec change that failed or was never approved. The two deploy workflows are in different repositories, so their concurrency groups cannot hold each other back: the frontend's in-flight check is the guard, and a collision ends `SUPERSEDED`. Its token is its own, separate from this repository's. See the frontend's [Releases](https://github.com/openpickleball/frontend/blob/main/app/README.md#releases) for how to release and what the run checks.
- **A spec change** to the existing app (a new variable, size, or route) is applied by a maintainer, by hand, to the live spec, never to `.do/production.yaml` as it is: the repository spec has secrets without values, no `region`, and no `registry_credentials`, so applying it would wipe production secrets. The live spec holds the encrypted secret values (`EV[...]`): never commit it or paste it anywhere. Use the digest from the last successful Deploy run's summary, never one read from the live spec, which may name a failed release. After a failed deploy, roll back first. Then:

```bash
umask 077; work=$(mktemp -d)
doctl apps spec get <app-id> --format json > "$work/live.json"
# Edit $work/live.json to carry the change from .do/production.yaml.
uv run python scripts/deploy_image.py pin --digest sha256:<digest> --output "$work/pinned.json" "$work/live.json"
doctl apps update <app-id> --spec "$work/pinned.json" --update-sources
rm -rf "$work"
```

- **Creating the app** (#62) is the one time the repository spec is applied, pinned to the digest of the first image Publish image pushed. After the commands below, set the secret values and `region` (see [Before the first deploy](#before-the-first-deploy)). The deployment the create starts fails until the secret values are set, and setting them starts a new one. Applying `.do/production.yaml` unpinned fails its deploy, because no `main` tag exists.

```bash
work=$(mktemp -d)
uv run python scripts/deploy_image.py pin --digest sha256:<digest> --output "$work/pinned.json" .do/production.yaml
doctl apps create --spec "$work/pinned.json"
rm -rf "$work"
```

#### Pool sizing

One instance each of web, worker, and beat opens at most 4 client connections: web 2 (`WEB_CONCURRENCY`, default 2), worker 1 (`--concurrency 1`), and beat 1. The smallest cluster (1 GiB) allows 25 connections, 3 of them reserved, so 22 are usable. DigitalOcean suggests a pool of about half the usable connections, so `open-pool` has size 10. That leaves room for a second web instance and for the old and new instances running side by side during a deploy. Migrations use one direct connection, outside the pool.

#### Validate the spec

```bash
doctl apps spec validate --schema-only .do/production.yaml
doctl apps spec validate --schema-only .do/sites.yaml
```

`--schema-only` checks the fields locally. A full `doctl apps spec validate`, which also checks the bindings and the instance size, needs an authenticated doctl. Run it before creating each app (#62).

#### Check the client IP header

The per-IP throttle reads the client IP from `do-connecting-ip` (ADR 0030). Until this check passes on production, no public operation goes live: a client that can set that header itself could spread its requests across any number of throttle buckets.

1. On the production `web` component, before it opens to players (#68), set `GUNICORN_CMD_ARGS` to `--access-logfile - --access-logformat "%({http_do_connecting_ip}e)s %(s)s"` and redeploy. gunicorn applies `GUNICORN_CMD_ARGS` after `gunicorn.conf.py`. The format logs the header's value as Django reads it (gunicorn joins repeated headers with a comma) and the status, never the request line, which can hold an email verification or password reset key.
2. From a machine whose public IP you know, run `curl -sS -o /dev/null -H 'do-connecting-ip: 203.0.113.7' https://<app domain>/api/v1/health/live`.
3. Read the web runtime logs with `doctl apps logs <app-id> web --type run`. The check passes only if the logged value is exactly your real IP. A comma-separated list, or `203.0.113.7`, fails it.
4. Remove `GUNICORN_CMD_ARGS` and redeploy, since the line logs client IPs, the IPs of readers who load the email logo included (ADR 0104).
5. Record the result on #62. If the check fails, no public operation goes live until the setting or the throttle changes.

#### Off-platform backups

A daily encrypted copy of production's database is kept in a DigitalOcean team of its own, the backup team, so no credential production holds can delete it (ADR 0089, #67). The same login holds both teams, so whoever takes over that login reaches both: an accepted risk for now. **It is not on yet.** It starts before the pilot opens, or when the first real player signs up if that comes first. Until then, DigitalOcean's managed backups (daily, seven days of point-in-time recovery, included in the cluster's price) are the only copy.

The job runs on the smallest Droplet in the backup team. `backup/droplet/setup.sh` builds `backup/Dockerfile` from a checkout of this public repository as `open-backup:current` and installs a systemd timer, `open-backup.timer`, daily at 03:17 UTC. Its service runs the wrapper `/usr/local/sbin/open-backup-run` (`backup/droplet/run-backup.sh`), which runs the image once; `open-backup-run --check` checks the settings and the database connection without taking a backup. A merge never changes the Droplet. The job runs `scripts/offsite_backup.py`: `pg_dump` as the read-only user `open_backup` over TLS with `sslmode=verify-full`, piped into `age` with the backup's post-quantum public key, then one signed upload to the backup bucket. `docs/runbooks/restore.md` restores and checks it.

The owner steps, done once, are in [Off-platform backup setup](docs/runbooks/offsite-backup-setup.md): the backup team, the bucket, the age key pair, the Droplet, the backup user and its trusted source, the cron monitor on Healthchecks.io, the settings, the first run, and the first restore drill, each with its check and its cost. It also covers turning the backup off, what to redo when production's cluster changes, replacing the key, and rebuilding the image after any merged change to `backup/Dockerfile` (a Dependabot update, or a new age version), `scripts/offsite_backup.py`, or `backup/droplet/`. None of the steps is checked against a real account yet.

#### Monthly cost

Prices from DigitalOcean's pricing pages, checked 2026-11-27 (the off-platform backup's rows on 2026-12-03):

| Component | Size | Per month |
| --- | --- | --- |
| web | `apps-s-1vcpu-0.5gb` (512 MiB, shared CPU) | $5.00 |
| worker | `apps-s-1vcpu-0.5gb` | $5.00 |
| beat | `apps-s-1vcpu-0.5gb` | $5.00 |
| migrate job | `apps-s-1vcpu-0.5gb`, billed per second while it runs | under $0.01 per deploy |
| app (static site) | free in a paid app (DigitalOcean: "Static sites in a paid app are $0"); its outbound transfer counts against the pooled allowance of the containers (50 GiB per $5 container, $0.02 per GiB over) | $0.00 |
| Postgres | 1 GiB RAM, 1 vCPU, single node, from 10 GiB storage | $15.15 |
| Valkey | 1 GiB | $15.00 |
| Total (production app) | | $45.15 |
| sites app (`open-sites`, billed apart) | static sites only, on the free tier | $0.00 |
| off-platform backup (in the backup team, billed apart): starts before the pilot opens, or when the first real player signs up if that comes first | nothing is created until then | $0.00 |
| off-platform backup, once on: Droplet | Basic `s-1vcpu-512mb-10gb` (512 MiB, 1 vCPU, 10 GiB disk, 500 GiB transfer) | $4.00 |
| off-platform backup, once on: Spaces | subscription, 250 GiB of storage included | $5.00 |

The sites app is billed apart from the production app. It costs $0.00 while it stays within the free tier: up to 3 apps with only static sites per team, each with 1 GiB of outbound transfer a month, and $0.02 per GiB past it.

There is no staging environment. The production app and the sites app cost $45.15 a month while the sites app stays free, and the off-platform backup (ADR 0089) adds nothing until it starts (before the pilot opens, or when the first real player signs up if that comes first), then $9.00 a month in the backup team: about $54 a month for all hosting once it is on ($45.15 plus $9.00). Each $5 container includes 50 GiB of outbound transfer, pooled across the app, and more costs $0.02 per GiB. Running beat inside the worker (`celery worker -B`) would save $5 a month, but decision Q16 in #1 keeps beat a separate process.

#### Sites app

`.do/sites.yaml` (app `open-sites`) serves OPEN's static sites that need no API, in a second app apart from production (#304):

| Host | Component | Source |
| --- | --- | --- |
| `openpb.org` (primary) | `site` | `openpickleball/frontend` `site/`, built with `pnpm build`, serving `public/` |
| `www.openpb.org` (alias) | none | a 301 redirect to `https://openpb.org` |
| `dev.openpb.org` (alias) | `developers` | `openpickleball/developers`, built with `zensical build --strict`, serving `site/` |
| `partner.openpb.org` (alias) | `partner` | `openpickleball/partner-docs` (#184), built with `uv run --locked python -m builder`, serving `site/` |

It holds only static sites, so it stays on the free tier (see [Monthly cost](#monthly-cost)). It must never hold a service, worker, job, or database. The partner docs build checks each release listed in their `site.toml` with cosign, so that build reaches github.com and Sigstore. The status page stays on GitHub Pages, outside DigitalOcean (#139).

Each source is `github` with `deploy_on_push: true`, so App Platform needs access to these repositories on GitHub, and a push to `main` in any of them deploys the sites app. So a merge puts that site's change live at once, with no separate deploy. A `main` that fails its build fails the whole deploy. The sites app has no dependency on the production app, so the sites should keep loading while production is stopped. This has not been tested yet (#304).

The public site's build copies `/.well-known/funding-manifest-urls` from the frontend repository's root into its output. Files outside `source_dir` are there during the build, not at run time. Each site answers a missing path with its own `404.html`.

DNS stays at the openpb.org DNS provider; the sites app needs no DigitalOcean nameservers. Since 2026-12-08, `openpb.org`, `www`, `dev`, and `partner` point at the sites app's `ondigitalocean.app` host: the apex with a flattened CNAME, the other three with CNAMEs, all with the proxy off (DNS only). `partner.openpb.org` had no record before and is new on the sites app. Until GitHub Pages is turned off (#304), rolling back `openpb.org`, `www`, and `dev` is pointing their DNS back at GitHub Pages.

Static sites cannot set response headers, in this app or in the production app's `app`. So the spec cannot set Cache-Control (for `index.html`, the PWA's `service-worker.js`, and its manifest), the service worker's own policy, or framing protection (`frame-ancestors`, `X-Frame-Options`). Whatever App Platform sends by default applies, and its CDN cache cannot be turned off.

What the first deploy found (2026-12-07 and 2026-12-08, #304):

- No rule routes the app's `ondigitalocean.app` host, so the redirect, well-known file, and 404 checks run only on the custom domains.
- The public site builds on the buildpack's default Node (22.x), because `site/package.json` has no `engines.node`. The buildpack does not read `.nvmrc`. The fix belongs in the frontend.
- The public site uses the pnpm version in `packageManager`.
- The developer and partner sites build with the Python buildpack. It installs Python from `.python-version` and uv, and runs `uv sync --locked --no-default-groups`. `zensical` is on `PATH` for the developer site's build. No GitHub Actions fallback is needed.
- `www.openpb.org` redirects 301 to `openpb.org`, keeping the path and query.
- `openpb.org/.well-known/funding-manifest-urls` serves the copied file.
- A missing path on each host gets that site's own 404 page.
- The app reports no certificate expiry for the apex, although a certificate is served. Check again at renewal.

### CORS

A browser page on another origin can read API responses only if its origin is listed in `CORS_ALLOWED_ORIGINS`, comma-separated, as exact origins such as `https://app.example.org` or `http://localhost:3000`. It is empty by default, so no other origin is allowed. Only `/api/` and `/_allauth/` paths send CORS headers, and the rating card's font files, which any origin may load (ADR 0140). CORS limits what browsers let a page read; it is not access control, and it does not limit other clients.

### Frontend development

The web app's development server (SvelteKit on Vite) runs at `http://localhost:5173`, which is `FRONTEND_URL` in `.env.example`, so links in account emails open there. It proxies `/api` and `/_allauth` to `http://127.0.0.1:8000`, where `runserver` listens, with `changeOrigin: false`. Django then sees the browser's own `Host` (`localhost:5173`) and `Origin` (`http://localhost:5173`), so the app is same-origin: the session and CSRF cookies are set for the page's host, and allauth's cookie-based `browser` client works with no CORS.

- `CSRF_TRUSTED_ORIGINS` stays empty. Django's CSRF check compares the `Origin` header with the request's own host, and through the proxy they match, so no entry is needed (`apps/accounts/tests/test_dev_proxy_csrf.py`). `DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1` already allows `localhost:5173`, since Django compares hosts without the port.
- `CORS_ALLOWED_ORIGINS` stays empty too. It is only for a page on another origin that sends no cookies, such as one using allauth's token-based `app` client (`/_allauth/app/v1/`, `X-Session-Token`). CORS never sends credentials (`CORS_ALLOW_CREDENTIALS` is off), so the cookie-based `browser` client cannot work cross-origin.
- `WEBAUTHN_RP_ID=localhost` lets passkeys work from `http://localhost:5173`.

To sign in at once, seed the database (see [Seed a development database](#seed-a-development-database)) and use one of the dev logins it prints.

### Lint, types, and git hooks

Formatting, lint, and type checks use ruff and mypy (strict, with django-stubs). Install the git hooks once, then run every check by hand when you like:

```bash
uv run pre-commit install
uv run ruff check . && uv run ruff format --check .
uv run mypy .
uv run pre-commit run --all-files
```

mypy loads the Django settings, so it needs `.env` (or the variables) like `check` does. Without them mypy fails with "Error constructing plugin instance", and the message does not name the missing variable. The mypy hook checks the whole project, so an untracked `.py` file with type errors also blocks a commit. The ruff and mypy hooks run through `uv run --locked`: after changing dependencies in `pyproject.toml`, run `uv lock` before you commit.

CI runs lint, types, and tests on every pull request. The `test-checks` job runs `manage.py check` and the missing-migrations check (`makemigrations --check --dry-run`), and fails when the committed OpenAPI document `openapi/openapi.json` is out of date (`export_openapi_schema --check`). After changing the API, regenerate it with `uv run python manage.py export_openapi_schema` and commit it. The API contract workflow fails a pull request that breaks the partner contract unless it carries the `breaking-change-approved` label (ADR 0121; see [API schema](CONTRIBUTING.md#api-schema)). The audit workflow checks the locked dependencies for known vulnerabilities on every pull request and weekly; see [Supply chain checks](CONTRIBUTING.md#supply-chain-checks).

### Email

Requests never send email, the data export's link email and the Organizer invite email included. Each message is stored in the email outbox and sent by a Celery task on the `email` queue after the transaction commits (ADR 0016), so run a worker to see it. With `DJANGO_DEBUG` on and `EMAIL_BACKEND` empty, the worker prints every message to its console. With `DJANGO_DEBUG` off, `EMAIL_BACKEND` and `DEFAULT_FROM_EMAIL` are required, and backends that print or keep messages are refused.

Production sends through Resend with django-anymail: set `EMAIL_BACKEND=anymail.backends.resend.EmailBackend` and `RESEND_API_KEY`. The sending domain, its DNS records (SPF, DKIM, DMARC), and the DMARC rollout are in `docs/email.md`. To switch to Amazon SES, run `uv add "django-anymail[amazon-ses]"`, set `EMAIL_BACKEND=anymail.backends.amazon_ses.EmailBackend`, and set `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_DEFAULT_REGION` in the environment. No code changes. The SES backend uses boto3, which ignores `ANYMAIL_REQUESTS_TIMEOUT`: without more, a slow SES request reaches the send task's 60-second soft time limit, and the sweep retries it about an hour later instead of a backoff retry. For backoff retries, you can optionally add `ANYMAIL["AMAZON_SES_CLIENT_PARAMS"] = {"config": Config(connect_timeout=5, read_timeout=20, retries={"max_attempts": 1})}` in settings, with `Config` from `botocore.config`.

### Error monitoring

Sentry (#65) reports unhandled errors from web and the Celery worker, samples traces, and, with `SENTRY_ENABLE_LOGS` on, receives application log records. It is opt-in: with `SENTRY_DSN` empty (the default, and what local development and tests use), the SDK is never started and nothing is sent. Self-hosted deployments need no Sentry account. OPEN's account stays on a free plan (charter).

Sentry never receives personal data (ADR 0009). `config/sentry.py` turns off the SDK's default personal data, request bodies, and local variables, and scrubs every event, trace, and log record before it is sent: cookies, query strings, the user, and headers outside a short allowlist are dropped, and emails, tokens, secrets, and IP addresses are replaced in the rest. The admin's path is written `/[admin]`, as in the logs. SQL spans carry placeholders only, and Valkey spans the command without its key.

A Sentry log has the same scrubbed message as the runtime line, with its `request_id`, or its `task_name`, `task_id`, and `queue`, and its `status_code` and `exc_type`, but not its `stack` field ([ADR 0183](docs/adr/0183-application-logs-go-to-sentry-from-the-pilot.md)). The setting is off until the pilot opens, and `.do/production.yaml` does not hold it. The runbook has the steps and says what these logs leave out: [Turn on Sentry logs](docs/runbook.md#turn-on-sentry-logs).

One Sentry cron monitor, `worker-heartbeat`, reports a stopped worker or beat. Sentry's free plan includes one monitor, so no other beat entry has one (#142, ADR 0169). Beat checks in when it sends the task, every 5 minutes, and the worker when the task ends. A stopped beat shows as a missed check-in within about 5 minutes. A stopped worker leaves the check-in in progress until the monitor's maximum runtime (30 minutes by default), so the Operations page's "late" after 15 minutes is the quicker sign there. Sentry creates the monitor at its first check-in. Set an alert for it in Sentry.

OPEN reports the scheduled jobs that are late or keep failing itself. The `check-scheduled-jobs` entry looks at every entry in `CELERY_BEAT_SCHEDULE` every 15 minutes, and logs an error when no run of a job has succeeded for over an hour after one was due (`config/scheduled_jobs.py`). Sentry groups the errors by the job and its last success, so one stoppage opens one issue, with one new event a day while it lasts. It needs no setting. Without Sentry, the error is a line in the worker's log. See the runbook, [A scheduled job is late or failing](docs/runbook.md#a-scheduled-job-is-late-or-failing). `recompute_ratings`, which a person runs by hand, reports a failure only where it runs.

With `STATUS_CHECKS_ALERT_ENABLED` on, the `check-status-page-runs` entry logs an error when no check of the public status page has succeeded for over an hour (#544, ADR 0112). Sentry groups the errors by the last successful check, so one stoppage opens one issue, or two when GitHub could not be read at first. The setting is off by default. A value in `.do/production.yaml` does not reach production by itself: a maintainer adds it to the live spec once a release has the entry (see [Releases and deploys](#releases-and-deploys)).

OPEN also sends an event when the emails of a day or a month near the provider's limit, when they reach it, and when the provider refuses an email for it (#955). See the runbook, [Email limit alerts](docs/runbook.md#email-limit-alerts), for what to do and for the alert rule that Sentry needs.

## Test data

Use only made-up data. Do not put real player names, contact details, or match histories in this repository, including in test fixtures and screenshots. To build test records, prefer the factory_boy factories, such as `UserFactory` in `apps/accounts/tests/factories.py`, which fill in made-up Faker data on example domains.

### Partner sandbox

Partners run the backend on their own machine with `sandbox/compose.yaml`, the published image, and a fixed set of made-up data (#74, ADR 0114). `docs/partners/sandbox.md` is the guide: start it, get the published credentials, lower the limits, run the advisory `sandbox_check`, and reset. The `sandbox_setup` and `sandbox_check` commands run only with `OPEN_SANDBOX` and `DJANGO_DEBUG` on, and settings refuse `OPEN_SANDBOX` with `DJANGO_DEBUG` off.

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

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for this repository's workflow: branches and pull requests, code style, tests, migrations, and the API schema. It adds to the organization [contributing guide](https://github.com/openpickleball/.github/blob/main/CONTRIBUTING.md). Every commit must be signed off. Please report security problems privately, as described in the [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md).

Found something wrong? [Open a bug report](https://github.com/openpickleball/backend/issues/new?template=bug_report.yml). Ask questions in the organization's [discussions](https://github.com/openpickleball/.github/discussions).

## License

This repository is licensed under [AGPL-3.0-or-later](LICENSE). See [how OPEN is licensed](https://github.com/openpickleball/.github/blob/main/LICENSING.md). API specifications are licensed under Apache-2.0. The `partner-docs` repository publishes them at [partner.openpb.org](https://partner.openpb.org), from the signed `openapi.json` of each backend release it lists. The `openapi/openapi.json` file here is a generated copy for review and release assets, not the canonical one.
