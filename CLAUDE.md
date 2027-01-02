# CLAUDE.md

This file gives Claude Code guidance for working in this repository.

## What this repository is

The backend for OPEN, the Open Pickleball Evaluation Network: a free, open-source, community-governed pickleball rating network. This repository will hold the services and APIs that store players and matches and serve ratings. The rating math itself lives in the separate `engine` repository.

Planned services, from the project roadmap:

- **Results API:** platforms, clubs, and tournaments submit matches.
- **Ratings and stats API:** any app can read OPEN ratings, history, and stats for free.
- **Organizer tools (backend side):** upload results, review flagged matches.

## Current status

The Django project, its apps under `apps/`, the django-ninja API at `/api/v1/`, allauth's headless auth at `/_allauth/`, Celery, and the App Platform deploy exist. The full inventory of what has landed, module by module, is in `.claude/rules/current-status.md`. No OPEN rating is published: the rating operations return demonstration ratings to signed-in Accounts (ADR 0031) and to approved Partner Applications holding `ratings:read` (ADR 0086), and the rating card shows them on the sites of an app the player linked (ADR 0149). The work is planned as GitHub issues grouped into outcome milestones (v0.1 MVP through v0.4), epics with sub-issues, native blocked-by links, and the "OPEN backend" org project board. Issue #1 records the plan's decisions and open questions; other issues cite them as "decisions Qn" or "Fn". Read the relevant ones before starting an issue.

## Topic rules

The detailed rules for each area live in `.claude/rules/`, one file per section, each loaded when you work on the files its `paths` list names. A reference to a CLAUDE.md section in code or docs ("CLAUDE.md, API") means the section of that name, here or in its rules file. Read the file for an area before changing it, even when it did not load on its own.

- "Authentication": `.claude/rules/authentication.md`
- "Audit log": `.claude/rules/audit-log.md`
- "Email": `.claude/rules/email.md`
- "Players": `.claude/rules/players.md`
- "Rating card": `.claude/rules/embed.md`
- "Account deletion": `.claude/rules/account-deletion.md`
- "Data export": `.claude/rules/data-export.md`
- "Notifications": `.claude/rules/notifications.md`
- "Clubs and organizers": `.claude/rules/clubs-and-organizers.md`
- "Events": `.claude/rules/events.md`
- "Matches": `.claude/rules/matches.md`
- "Ratings": `.claude/rules/ratings.md`
- "Community stats": `.claude/rules/insights.md`
- "Charts": `.claude/rules/charts.md`
- "Partner applications": `.claude/rules/partner-applications.md`
- "Platform player links": `.claude/rules/platform-links.md`
- "Partner sandbox": `.claude/rules/sandbox.md`
- "API": `.claude/rules/api.md`
- "Webhook endpoints": `.claude/rules/webhooks.md`
- "Outbound HTTP": `.claude/rules/outbound-http.md`
- "Operations samples and dashboard": `.claude/rules/operations.md`
- "Settings": `.claude/rules/settings.md`
- "Current status" (full inventory): `.claude/rules/current-status.md`

Keep this file under 40,000 characters: put a new area's rules in its own rules file with a `paths` list, and add it here.

## Stack (decided, see issue #1)

- Python 3.13, managed with uv (`uv.lock` committed)
- Django 5.2 LTS (`Django>=5.2,<5.3`, decision Q1), project package `config`, first-party apps under `apps/`
- django-ninja for the API, mounted at `/api/v1/` with OpenAPI docs; every operation has an explicit `operation_id`
- Postgres (psycopg 3), Valkey as cache and Celery broker (decision Q11)
- Celery with django-celery-beat; queues `default`, `ratings`, `email`, `webhooks`
- Settings from environment variables via django-environ; `.env.example` holds placeholders only
- pytest, pytest-django, pytest-cov, pytest-xdist, factory_boy; ruff, mypy with django-stubs, pre-commit
- gunicorn serves the app (`gunicorn.conf.py`), WhiteNoise serves static files, django-cors-headers handles CORS
- django-allauth 65 in headless mode for Account sign-up, login, email verification, and password reset (ADR 0014), with `allauth.socialaccount` for social login on the browser client only; Google and Facebook are the providers, each off by default (#176, #177, #178, ADR 0151, `docs/social-login.md`)
- django-oauth-toolkit 3.4 for partner OAuth2 (decisions Q2, Q3), with local type stubs in `typings/oauth2_provider` (`mypy_path`)
- django-anymail 15 with the Resend extra for outgoing email (ADR 0016); only the Resend extra is installed
- django-csp 4 for the Content Security Policy (ADR 0040), in its 4.x settings format (`CONTENT_SECURITY_POLICY` dicts); its system check refuses the old `CSP_*` settings, so no Django setting may be named `CSP_REPORT_ONLY`
- sentry-sdk 3.x for opt-in error, trace, log, and cron monitoring (#65), started in settings only when `SENTRY_DSN` is set, with every event scrubbed in `config/sentry.py`
- http-ece 1.2 for web push payload encryption only (`aes128gcm`, RFC 8291, ADR 0075); OPEN signs the VAPID header with pyjwt and sends through `apps/outbound_http`
- dnspython 2.x for the Organizer domain check's TXT lookup only (#373), through the system resolver with the fixed `ORGANIZER_CHECK_DNS_*` limits; every HTTP request still goes through `apps/outbound_http` (ADR 0065)
- Pillow 13 for profile picture and Club picture uploads only (#169, ADR 0107, #885, ADR 0172): JPEG, PNG, and WebP of one frame (an MPO from its first frame), decoded in `apps/players/pictures.py` with the bomb warning made an error, and stored as WebP from the pixels alone
- django-storages 1.14 with the S3 extra (boto3) for the `profile_pictures` storage only, which holds Club pictures too (ADR 0107, ADR 0172): a private DigitalOcean Space when `PROFILE_PICTURES_BUCKET` is set, else local files under `var/` with DEBUG on and a storage that refuses every call with DEBUG off; boto3's loggers stay at WARNING and Sentry's boto3 integration is off
- Chart.js 4.6.4 for the charts on the admin's Operations pages only (#805, ADR 0165): one vendored, checksummed file in `apps/charts/static/charts/vendor/chartjs/`, never a CDN; `docs/charts.md` has its record and upgrade steps
- HTMX 2.0.11 for tabs, time ranges, and the refresh on the admin's Operations pages only (#806, ADR 0165, OD33): one vendored, checksummed file in `apps/operations/static/operations/vendor/htmx/`, never a CDN; `docs/operations-dashboard.md` has its record and upgrade steps
- Deployed on DigitalOcean App Platform (M3)

## Ordering rules

- `AUTH_USER_MODEL` is `accounts.User` (issue #3) and is fixed: never swap it. Other apps reference it through `settings.AUTH_USER_MODEL` for foreign keys and `get_user_model()` in code, never by importing `apps.accounts.models.User`.
- `OAUTH2_PROVIDER_APPLICATION_MODEL` is `partners.PartnerApplication` (issue #22, decision Q3) and is fixed like `AUTH_USER_MODEL`: never swap it. Outside `apps/partners`, reference it through `settings.OAUTH2_PROVIDER_APPLICATION_MODEL` for foreign keys and `oauth2_provider.models.get_application_model()` in code (a type-only import under `TYPE_CHECKING` is fine). django-oauth-toolkit's `0001_initial` has foreign keys to that model without depending on it, so `apps/partners/migrations/0001_initial.py` carries `run_before = [("oauth2_provider", "0001_initial")]`, a hand edit to a generated migration (ADR 0010). A test pins the order.
- The engine is installed from PyPI as `openpickleball-engine`, pinned to one exact version (`==`) from the default index, never from a git tag or TestPyPI (ADR 0095, which replaces decision Q4's git pin). It is a demonstration package, so its output stays labeled as demonstration ratings.

## Account emails

- An Account's email is its login. Forms (through `clean()`) and the manager normalize it: NFKC, strip, then lowercase one character at a time.
- Normalize text only through `config.unicode_text.nfkc`, never `unicodedata.normalize` (a test checks it): it returns text over 1,024 characters unchanged, because normalizing long text can be slow. Strip whitespace that does not count before calling it, and refuse or never match a result over 254 characters. Django's own `AbstractBaseUser.clean()` has no such limit, so refuse a long address before `full_clean()` on an Account (#401).
- The normalized email must be ASCII, at most 254 characters, and a valid address. The field validator and the manager enforce these rules. Keep every new check on the normalized value, not the raw input.
- The database enforces the column length, case-insensitive uniqueness (`Lower("email")`), and ASCII. It does not normalize. Raw writes (`save()` without `full_clean()`, `bulk_create`, `update`) skip normalization, so create Accounts through the manager or a form.
- Find an Account by email (an identity lookup, such as login or linking) only through `get_user_model().objects.get_by_natural_key()` (or `aget_by_natural_key()`), which compares with the unique constraint's own `Lower("email")` expression. Do not use `email__iexact` or an exact match on raw input: on Postgres `iexact` compares `UPPER()`, which can match accounts the constraint treats as distinct.

## Public identifiers

- A model whose records have a public identity (Player, Club, Event, Organizer, Match, Results File, Webhook Endpoint) inherits `apps.public_ids.models.PublicCodeModel` and sets `public_code_type`. The system check `public_ids.E001` reports a concrete subclass without one. ADR 0008 records the scheme.
- Codes are created only by `save()` (or `objects.create()`), which issues the code, records it in `IssuedCode`, and refuses to change it later. Fixtures (`loaddata`), `bulk_create`, `QuerySet.update`, and raw SQL skip all of this and must not set codes. To copy a record, set `public_code = None`, `pk = None`, and `_state.adding = True` before saving. Saving a deleted record raises.
- Never expose or accept a row id in the API. A path parameter that names a record is `Annotated[str, PublicCodePath(CodeType.X)]`, and the view looks the record up with `get_by_public_code()`. `PublicCodePath` is for path parameters only, not body or response fields; the one exception is the `team` and `opponents` query lists of the match prediction and the score simulation (ADR 0146, ADR 0160). A test fails on any numeric `id`, `pk`, `*_id`, `*Id`, or plural of these in the OpenAPI document, hidden operations included. allauth's emailed keys are the one exception (see Authentication).
- To read a code from other input (such as a CSV column), use `apps.public_ids.codes.normalize()`, then look up the canonical form.

## Personal data

- ADR 0009 sets what OPEN collects. Every model field that holds personal data is listed in `docs/privacy/personal-data-inventory.md`. Add, change, or remove its entry in the same pull request as the field.
- Never store a full birthdate (store birth year and month only), a raw gender, a street address, a phone number, or payment data.
- A Player's first and last name (ADR 0062; no legal name is stored or derived from them, ADR 0070, ADR 0119), birth year and month, and gender division, the same fields stored with a new Account from signup until its Player exists (`players.SignupHold`, ADR 0094), the data export's JSON (`exports.DataExport.content`, ADR 0051), a push subscription's endpoint and keys (ADR 0075), a webhook endpoint's URL and signing secrets (not personal data, ADR 0134), and allauth's TOTP secrets and recovery code seeds are encrypted with the keys in `FIELD_ENCRYPTION_KEYS` (ADR 0046). The MFA secrets go through OPEN's MFA adapter (`MFA_ADAPTER`, `apps/accounts/mfa_adapter.py`), whose `decrypt()` never falls back to plain text. The pending TOTP secret and the signup hold in the session stay plain text. A new field that must be encrypted uses `EncryptedCharField`, `EncryptedTextField`, or `EncryptedPositiveSmallIntegerField` from `apps.encryption.fields` (no other encryption code), adds a data migration for its stored values, and is listed in the inventory as encrypted.
- `config/tests/test_personal_data_inventory.py` fails when an installed model is not named in the inventory by its label (`` `app_label.ModelName` ``), or a first-party model's field (other than `id`) is not named on a line that names its model or as `` `app_label.ModelName.field` ``. Name every new model and field there, personal data or not.
- Only the player sets their own first and last name, birth year and month, gender division, city and region, and home club (#157). The first and last name, the birth year and month, and the gender division are set once, at signup or when the Player is created, and the player cannot change them after that (ADR 0023, ADR 0062). The display name is built from the names and the player's `name_format` privacy setting; the player cannot type it (ADR 0062). Others may only remove them (#190, #116).
- Every path that creates a Player refuses anyone under 13, and a new Player always has a birth year and month and a gender division (`mens` or `womens`, ADR 0019). `Player.save()` still allows an empty gender division, for removal (#190, Account deletion); the database checks nothing about it (ADR 0046). The birth year and month columns allow NULL only for Account deletion and a moderator's removal of an under-13 player (#190, ADR 0059): `Player.save()` refuses a new Player without them (ADR 0048). Outside their privacy settings, players aged 13 to 17 are shared with partners like adults (ADR 0123); their before-18 privacy defaults and locks do not change. A Player whose birth year and month were removed (#190, #116) is excluded from all partner sharing, permanently.
- The identifying personal data fields are email, display name, first and last name, birth year and month, gender division, city and region, a Player's home club (`players.Player.home_club`, #157), which Clubs a Player is in (`players.ClubMembership`, #884, ADR 0173; an event names it `clubs`), an Organizer's name (`clubs.Organizer.name`), platform player IDs (#82), a provider account's uid (`socialaccount.SocialAccount.uid`, #176), a Player's profile picture (`players.Player.picture_key` and its stored objects, #169, ADR 0107; an event names it `picture`), and a Club's picture, the same way (`clubs.Club.picture_key`, #885, ADR 0172). An Audit Event about one of them records the field's name, never its value. Account deletion is wider: it removes all personal data except what ADR 0009's Retention section keeps.
- No model's `__str__` returns an identifying field, so the admin log's `object_repr` and admin messages never hold one (a Player's, a Club's, an Organizer's, an Event's, and a Match's return their OPEN Code, a Match Participant's and a Game's their Match's OPEN Code with the team or game number, and a Partner Application's its `client_id`). allauth's `EmailAddress.__str__` returns the email, so its admin is unregistered. `accounts.User.__str__` returns the email, the known exception: Account deletion deletes the admin log entries tied to the Account (ADR 0048).

## Commands

Fill these in as the M0 issues land. A command for a tool or service that has not landed yet fails until its issue does. Every command that loads settings needs the settings variables. That includes `check`, `mypy`, and the pre-commit mypy hook (the django-stubs plugin imports `config.settings`). Copy `.env.example` to `.env` first; process environment values win over it. `migrate`, the tests, `runserver` (which checks migrations at startup), and `celery beat` (which needs the migrations applied) need the Postgres that `DATABASE_URL` names; when `DIRECT_DATABASE_URL` is set, `migrate` uses the database it names, and from the command line in pooled mode without it, `migrate` refuses unless given `--database` (ADR 0038). A Celery worker needs the Valkey that `REDIS_URL` names. `docker compose up -d --wait` starts it and Valkey from `compose.yaml` and waits until both are healthy; the `.env.example` URLs point at them. Docker Compose also reads `.env` and treats a `$` in a value as a variable reference, so wrap a secret key that contains `$` in single quotes. `uv run pytest` runs the suite with coverage and fails when total coverage is below `fail_under` in `pyproject.toml`. The floor counts all of `apps` and `config`, so a narrow run (one file or a `-k` selection) usually fails it even when every test passes: add `--no-cov` to those runs. To build test records, prefer the factory_boy factories (such as `UserFactory` in `apps/accounts/tests/factories.py`), which fill in made-up Faker data. Expected shape:

```bash
cp .env.example .env                      # local settings; never commit .env; set FIELD_ENCRYPTION_KEYS to a generated key
uv sync                                   # install from uv.lock
uv run pre-commit install                 # git hooks: ruff, mypy, hygiene checks
uv run python manage.py check             # Django system checks, no database needed
docker compose up -d --wait               # local Postgres and Valkey, healthy
uv run python manage.py migrate
uv run python manage.py runserver
DJANGO_DEBUG=true uv run python manage.py seed_dev_data --players 20   # made-up dev data; DEBUG only; reset with down -v
DJANGO_DEBUG=true uv run python manage.py seed_dev_data --insights full --seed 1   # Insights data on an empty database: empty, sparse, or full (#727)
OPEN_SANDBOX=true DJANGO_DEBUG=true uv run python manage.py sandbox_setup   # partner sandbox data and credentials; sandbox only (docs/partners/sandbox.md)
OPEN_SANDBOX=true DJANGO_DEBUG=true uv run python manage.py sandbox_check --client-id open-sandbox-client   # advisory sandbox report
uv run celery -A config worker -Q ratings,email,webhooks,default -l info   # background tasks, every queue
uv run celery -A config beat -l info      # periodic tasks; run one beat only, after migrate
uv run python manage.py collectstatic --noinput   # before serving with DEBUG off
uv run python manage.py reencrypt_fields          # after a new key is put first in FIELD_ENCRYPTION_KEYS; prints counts only
uv run python manage.py recompute_ratings --dry-run  # full replay of the counted ledger; drop --dry-run to write (after an engine or spec version change)
uv run python manage.py export_engine_dataset --recipient 1 --approved-by 2 --output /tmp/d.json   # de-identified match copy for one approved volunteer; personal data, never publish; docs/runbooks/engine-dataset.md
uv run python manage.py export_evaluation_data --run-by 2 --purpose count --output-dir /mnt/encrypted/export-1   # private, identifiable match files for the evaluation; the maintainer only; never before the runbook's conditions are met; docs/runbooks/evaluation-export.md
uv run python manage.py withdraw_community_chart matches_by_month   # delete a wrong or unsafe community chart until its next release; docs/runbook.md
uv run python manage.py check_staff_passkeys      # who would lose the admin with ADMIN_REQUIRE_PASSKEY on; Account ids only; docs/runbook.md
uv run python manage.py check_restore --nonempty accounts_user   # check a restored database (DATABASE_URL); counts only; docs/runbooks/restore.md
uv run gunicorn                           # serve with gunicorn.conf.py (PORT, WEB_CONCURRENCY)
docker build -t open-backend:dev .        # production image: gunicorn by default; override the command for migrate, worker, beat
docker compose --profile web up -d --wait # optional: the app, a worker, and beat in containers, instead of on the host (beat waits for migrate)
docker compose --profile pgbouncer up -d --wait   # optional: PgBouncer in transaction mode on 127.0.0.1:6432; set DATABASE_URL to it and DIRECT_DATABASE_URL to db
docker compose down -v                    # stop and delete local data
uv run pytest                             # tests with coverage (Postgres, not SQLite)
uv run pytest -n auto                     # the same in parallel, one worker per CPU; CI runs it in six shards (--shard 1/6)
uv run pytest --no-cov apps/accounts      # part of the suite, without the coverage floor
uv run ruff check . && uv run ruff format --check .
uv run mypy .                             # strict; needs the settings variables
uv run python manage.py makemigrations --check --dry-run   # CI fails on missing migrations
uv run python manage.py export_openapi_schema              # regenerate openapi/openapi.json after an API change
uv run python manage.py export_openapi_schema --check      # CI fails when openapi/openapi.json is stale
uv run python manage.py export_error_codes                 # regenerate docs/partners/error-codes.md after an error code change
uv run python manage.py export_error_codes --check         # CI fails when docs/partners/error-codes.md is stale
uv run python scripts/audit_dependencies.py               # pip-audit on every locked package; CI fails on a known vulnerability
uv run python scripts/partner_contract.py check --oasdiff "$(command -v oasdiff)"   # partner contract vs the newest release tag (ADR 0121); oasdiff from scripts/install_oasdiff.sh
uv run python -m scripts.compare_improvement_measures --output docs/insights/05-improvement-results.md --workers 8   # compare improvement measures on made-up players (#740); about 5 minutes, no database
uv run --group fuzz python -m fuzz --seconds 60           # fuzz the input parsers, no database needed; Linux x86_64 only (CONTRIBUTING.md, "Fuzzing")
uv run pre-commit run --all-files
```

`.github/workflows/ci.yml` runs on every pull request and every push to `main`, in these jobs: `lint` (`ruff check`, `ruff format --check`, and the pre-commit hygiene hooks), `types` (`mypy .`), `test-checks` (`manage.py check`, `check --deploy --fail-level WARNING` with made-up production-like values, `makemigrations --check --dry-run`, `export_openapi_schema --check`, and `export_error_codes --check`, against a Postgres service), `test-shard` (six matrix jobs, each running one part of the suite with `pytest -n auto --shard K/6`, `config/tests/sharding.py`), `test` (the required check: it always runs, fails unless `test-checks` and every shard succeeded, then applies the coverage floor to the shards' combined coverage), and `image` (builds the `Dockerfile` with a planted `.env` and local database, then checks that the image runs as a non-root user, holds neither of them and no uv, git, or dev package, carries `LICENSE`, has the collected static files, and passes `manage.py check`). `.github/workflows/pull-request.yml` calls the organization's reusable `pull-request` workflow (openpickleball/.github, its `scripts/check_pull_request.py`: commit message rules, no type prefix in the title, an issue link in the description, no shell escaping damage; Dependabot is exempt) on every pull request and again when its title or description is edited; its check is `pull-request / check`. The pre-commit `commit-message` hook from the same repository checks the commit message rules and the sign-off locally. The workflow and the hook pin the same release commit, and a test keeps them equal. `.github/workflows/publish-image.yml` pushes the image `ghcr.io/openpickleball/backend:<commit>` after each green CI run of a push to `main`, and `.github/workflows/deploy.yml` deploys a `v*` tag's image to production by digest after a `production` environment reviewer approves (#63, docs/deployment.md "Releases and deploys"); every value reaches their `run:` scripts through `env:`, and `config/tests/test_deploy_workflows.py` checks their shape. Neither runs on pull requests, so neither is ever a required status check: those are the jobs of `ci.yml` (`test-checks` and `test-shard` only through `test`), `audit.yml`, `dependency-review.yml`, and `secrets.yml`, `sign-off`, and `pull-request / check`, plus `api-contract.yml`'s `partner-contract`, which the `main` ruleset does not require yet. `.github/workflows/api-contract.yml` runs its `partner-contract` job on every pull request and again when a label is added or removed: it compares the partner contract (the `PartnerAuth` operations) in `openapi/openapi.json` with the newest `vX.Y.Z` tag's copy using `scripts/partner_contract.py` and a pinned, checksummed oasdiff, and fails on a breaking change unless the pull request carries the `breaking-change-approved` label (ADR 0121). `release.yml` attaches that script's `changelog.md` to each release beside `openapi.json`, attested with it. `.github/workflows/audit.yml` runs its `audit` job (`scripts/audit_dependencies.py`) on every pull request, every push to `main`, and weekly. `.github/workflows/agreement-versions.yml` compares the default Terms of Service and Privacy Policy versions with the ones openpb.org shows (`scripts/check_agreement_versions.py`, ADR 0026), daily, on every push to `main`, by hand, and on pull requests that change the settings or the check. It depends on a website, so it is never a required check. `.github/workflows/rating-spec.yml` compares the rating specs recorded in `scripts/check_rating_spec.py` with the tags of openpickleball/rating-spec (ADR 0181), daily, on every push to `main`, by hand, and on pull requests that change the check; it is never a required check either. `.github/workflows/fuzz.yml` runs the fuzz targets in `fuzz/` (#401) for 60 seconds on pull requests that change a parser they cover, a target, `uv.lock`, or the workflow, and for 15 minutes weekly and by hand; it is never a required check, because a run can find an old bug. `.github/workflows/secrets.yml` runs its `gitleaks` job (the checked-out commit's full history, a pinned and checksummed gitleaks binary with only its default rules, inline allow comments ignored, findings that are not secrets listed in `.gitleaksignore`, #103) on every pull request and every push to `main`. The names of these required jobs are meant to be required status checks on `main` alongside `sign-off` and `pull-request / check`, so a change that renames a job must also update the `main` ruleset.

## Documentation

- `README.md`: public overview, quick start, and links. Keep it short: details go in the pages below.
- `docs/development.md`: running, testing, and serving the backend locally, the git hooks, email, CORS, and the seed data.
- `docs/environment-variables.md`: the table of every environment variable. A test compares it with the settings and `.do/production.yaml`.
- `docs/deployment.md`: the production image, the connection pool, App Platform, releases and deploys, costs, and error monitoring.
- `CONTRIBUTING.md`: this repository's contribution workflow (pull requests, DCO, code style, tests, migrations, the API schema, good first issues). It adds to the org guide.
- `CONTEXT.md`: the domain language (Match, Ledger, Replay, Rating Format, Reliability, and so on). Read it before naming models, endpoints, or fields.
- `docs/adr/`: architecture decision records. Check here before changing a decision, and add a record when you make one.
- `docs/privacy/personal-data-inventory.md`: every personal data field, with purpose, visibility, retention, and encryption (ADR 0009).
- `docs/engine.md`: the engine pin, how to read the installed engine version, and the upgrade procedure.
- `docs/email.md`: the sending domain `mail.openpb.org`, its Resend setup and DNS records (SPF, DKIM, DMARC), and the DMARC rollout.
- `docs/social-login.md`: Sign in with Google (#177) and Facebook (#178): the three variables of each, the Google console and Meta app setup, why an address never signs in to an Account, turning each on and off, and the yearly check of Facebook's Graph API version.
- `docs/data-export.md`: the player data export format (#39, ADR 0051), the file `download_data_export` returns.
- `docs/runbook.md`: when something breaks in production: the health checks, App Platform insights and runtime logs (search by request ID), Sentry issues and Crons, the staff Operations page, App Platform and database alerts, and log retention.
- `docs/runbooks/restore.md`: managed backups and point-in-time recovery, the off-platform copy (ADR 0089; not on yet, then run on a Droplet in the backup team), restoring either into a new cluster, `check_restore`, and the restore drill.
- `docs/runbooks/offsite-backup-setup.md`: turning on the off-platform backup before the pilot opens, or at the first real player's sign-up if that comes first (ADR 0089): each owner step with its check and cost, `open-backup-run --check`, the first restore drill, turning it off, replacing the age key, and what to redo when production's cluster changes.
- `docs/runbooks/engine-dataset.md`: giving an approved volunteer a de-identified Engine Dataset (#485, ADR 0144): the steps, the agreement they sign, and deleting it within 90 days.
- `docs/runbooks/evaluation-export.md`: making the maintainer's private Evaluation Export (#789, ADR 0157): what has to happen first, the key, each run, and deleting the files on time.
- `docs/runbooks/club-handover.md`: when somebody says a Club is theirs (#927, ADR 0171): the proof, the emails to both sides, changing the admins, and deleting the proof after 90 days.
- `docs/security/endpoint-access.md`: who may call each operation, allauth route, and admin page, what ties its record to the caller, and its tests (#978). A test compares it with the live routes.
- `docs/security/incident-response.md`: what OPEN does after a security report or breach: roles, first steps, notices, and timelines (#105). How to report a problem is the organization's `SECURITY.md`; never add a repository-level `SECURITY.md`, which would replace it here.
- `docs/partners/sandbox.md`: the local partner sandbox (#74, ADR 0114): run `sandbox/compose.yaml`, the published credentials, lowering the limits, the advisory check, and reset.
- `docs/partners/error-codes.md`: every error code a partner operation and `/oauth/token/` can return, with its status, meaning, retry rule, and action (#520). Generated from `config/error_codes.py` by `export_error_codes`; never edit it by hand.
- `docs/partners/match-payload.md`: the open submission format, version 1 (#80): the one match payload every partner path uses, its fields, errors, and the CSV column map. `apps/matches/submission_format.py` is its code.
- `docs/partners/webhooks.md`: registering webhook endpoints (#84): the operations, the URL rules, the events, checking the signature, the retries, and rotating the signing secret.
- `docs/partners/rating-card.md`: the public rating card (#96, #121): the script or iframe to copy, its options and size, and what "Rating not available" means.
- `docs/peak-ratings.md`: guidance for organizers on peak ratings (#174, ADR 0079): the window peak for divisions, what to watch for, and who sees them.
- `docs/insights/README.md`: what each Insights number means and its minimum, how the community charts protect players, and how to add a personal insight or a community chart (#730).
- `docs/charts.md`: the admin's chart components (#805): how to use each one, how a refresh and a swap work, and the vendored Chart.js file with its checksums and upgrade steps.
- `docs/operations-dashboard.md`: the staff Operations pages (#806): how to add a tab, a fact, a section, or a chart, who sees what, the refresh, and the vendored HTMX file with its checksums and upgrade steps.
- `docs/csv-format.md`: the CSV results format organizers upload (#70, #71), with its column-to-field map and common errors. `docs/csv-results-template.csv` is its template, with made-up players.
- GitHub issue #1: the backend plan's decisions (Q1 to Q16, F1 to F11) and checked package versions.
- Organization-wide policy lives in the `openpickleball/.github` repository: charter, governance, roadmap, contributing guide, security policy, licensing. A local checkout may exist at `../OPEN-pickleball`.
- The reference engine may be checked out at `../OPEN-engine`. The production requirements the backend must meet are in its `docs/behavior.md`, section "Backend requirements".

## Hard rules

1. **No real player data, anywhere.** Not in code, fixtures, seed scripts, migrations, logs, issues, pull requests, or screenshots. Use made-up data. An Engine Dataset (ADR 0144) is de-identified but still personal data, and an Evaluation Export (ADR 0157) is identifiable, so neither ever goes in any of these. `.gitignore` excludes local data directories and database files; keep it that way.
2. **Do not reimplement rating math.** The backend calls the engine. If a calculation seems wrong or missing, the fix belongs in the engine or the rating spec, not here.
3. **The match ledger is append-only.** Corrections are new records that reference the old one, never in-place edits or deletes of counted matches. Authoritative ratings come from a deterministic replay of the ledger; live updates between replays are provisional. The API labels them with its `provisional` field, and during the pilot the pilot label ("Pilot rating") covers this for readers (ADR 0167).
4. **Store replay provenance.** Persist each replay's `as_of` date, config version, and config fingerprint so any published rating can be reproduced.
5. **No external ratings.** OPEN takes no rating or reliability from another rating system, whether a player types it or someone verifies it (ADR 0150). Every player starts at the engine's default, and a rating changes only through OPEN matches. Never call the engine's `seed_external_rating()`.
6. **Do not name competing rating systems** in code, docs, issues, or comments. Say "standard external rating system" or "external rating".
7. **Charter limits.** No paid tiers, premium features, ads, or payment flows. Players can always export their data. Do not build anything that conflicts with the [mission charter](https://github.com/openpickleball/.github/blob/main/CHARTER.md).
8. **Security-sensitive areas:** score confirmation, organizer verification, duplicate detection, identity linking, and anything that lets one party change another player's rating. Treat bypasses here as security bugs, not feature gaps.

## Contribution conventions

- Every commit needs a DCO sign-off (`git commit -s`). CI (`.github/workflows/dco.yml`) rejects pull requests with unsigned commits. That check runs only on pull requests, so commits pushed straight to `main` must be signed off by hand.
- Founding phase: repository admins may push directly to `main` while the project is getting established. Everyone else, and admins once this phase ends, uses one change per pull request, linked to an issue. Add or update tests and docs when behavior changes.
- Data stores (#103, ADR 0087): with DEBUG off, settings refuse a database or Valkey URL without TLS or a password unless its host is `localhost` or a loopback IP. The runtime user `open_app` (the pool's user) gets its grants from `docs/runbooks/app-user-grants.sql`, run by hand as the owner `open`; `docs/runbooks/data-store-access.md` lists the checks. The off-platform backup job (ADR 0089, `backup/`, `scripts/offsite_backup.py`) starts before the pilot opens, or at the first real player's sign-up if that comes first; it then runs from a systemd timer on a Droplet in its own DigitalOcean team, under the same login as production's (`backup/droplet/`), encrypts only to a post-quantum age key (`age1pq1...`, `age-keygen -pq`, #973), and reads production as `open_backup`, whose read-only grants come from `docs/runbooks/backup-user-grants.sql`; production never holds a backup setting or bucket credential. Never commit a real secret; a gitleaks finding that is not one goes in `.gitleaksignore` with a reason.
- Supply chain (#104, `CONTRIBUTING.md` "Supply chain checks"): every `uv sync` in a workflow or the Dockerfile passes `--locked`, every action is pinned to a full commit SHA with its version in a comment, with no exception (the release workflow signs with GitHub's attestation action, ADR 0120), and every workflow sets top-level `permissions:` that only read; `config/tests/test_supply_chain.py` checks these. Every package in `uv.lock` comes from PyPI, the engine included (ADR 0095): its source is the PyPI index and every file URL is on `files.pythonhosted.org`, and pip-audit checks them all; the audit fails otherwise. An accepted vulnerability goes in `.github/pip-audit-exceptions.toml` with a reason and an expiry date, never as a pip-audit flag in the workflow. A `noqa` for a ruff `S` rule always says why (`# noqa: S608 - why`, `config/tests/test_noqa_reasons.py`), and code scanning is CodeQL's default setup, a repository setting with no workflow file.
- `.github/CODEOWNERS` makes the maintainers team the owner of every path. When an app for a security-sensitive area (hard rule 8) or the match ledger lands, give its directory its own entry, owned by the maintainers team, in the same pull request. A test requires every CODEOWNERS path to match a tracked file or a directory that holds one.
- The `.editorconfig` Python settings (indent and line length) must agree with ruff format. A test compares them with ruff's resolved settings, so change both together.
- License: AGPL-3.0-or-later for this repository. API specifications are Apache-2.0, and the `partner-docs` repository (#184) publishes them at partner.openpb.org from the signed `openapi.json` of each release it lists, so do not place OpenAPI specs here as the canonical copy. `openapi/openapi.json` is a generated copy for review and release assets, not the canonical copy (see API).
- Before proposing a feature, ask whether it makes the standard more accurate, more trusted, or easier to adopt. If not, it probably belongs in a partner's product.

## Git exception

This section overrides a contributor's global no-commit rule for the `/work-issue` workflow only.

- The workflow may commit (`git commit -s`, with explicit paths) and push, but only on the `issue-<N>-*` branch it creates or resumes.
- After a rebase it may push that branch with `--force-with-lease`. It never force-pushes any other branch.
- It may open a pull request against `main`, edit its description, label it (creating the `ready-for-review` label if it does not exist), and reply to review comments on it.
- It never commits or pushes to `main`, never merges, and never enables auto-merge. A human reviews and merges every pull request.

## Writing style

Docs in this project use plain, short sentences. No emojis and no em dashes. Prefer "player", "match", and "organizer" over generic words like "user" or "entity" (see `CONTEXT.md`).
