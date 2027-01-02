# OPEN backend

[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/openpickleball/backend/badge)](https://scorecard.dev/viewer/?uri=github.com/openpickleball/backend)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18906/badge)](https://www.bestpractices.dev/projects/18906)

Backend services and APIs for [OPEN](https://github.com/openpickleball), the Open Pickleball Evaluation Network: a free, open-source, community-governed pickleball rating network.

> **Project status:** OPEN is in early development. No OPEN rating is live: every rating the API returns is a demonstration rating.

## What it does

- **Players** sign up, submit and confirm matches, and see their ratings, history, and stats.
- **Organizers** run Events, upload results as CSV files, and settle disputes.
- **Clubs** have members, their own rankings, and a list of the matches played there.
- **Partner applications** submit matches, read ratings, receive webhooks, and offer Log in with OPEN, over OAuth2.
- **The match ledger** is append-only, and ratings come from replaying it through the separate [rating engine](docs/engine.md).

The [API reference](https://api.openpb.org/api/v1/docs) lists every operation. To build on OPEN, start at [partner.openpb.org](https://partner.openpb.org), or run the [partner sandbox](docs/partners/sandbox.md) on your own machine.

## Quick start

You need:

- [git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs Python 3.13 if it is missing.
- [Docker](https://docs.docker.com/get-docker/) with Compose v2.
- Ports 5432 and 6379 free on `127.0.0.1`, for the local Postgres and Valkey.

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

The last command is a quick check that the setup works. The full suite takes much longer: see [Tests](docs/development.md#tests).

Before you run the app, generate a key and set it as `FIELD_ENCRYPTION_KEYS` in `.env`:

```bash
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Then add [made-up data](docs/development.md#seed-a-development-database) and start the server. The seed command prints logins you can use:

```bash
uv run python manage.py seed_dev_data --players 20
uv run python manage.py runserver
```

- API reference: http://127.0.0.1:8000/api/v1/docs
- Account endpoints (sign-up, login, and so on): http://127.0.0.1:8000/_allauth/openapi.html
- Health check: http://127.0.0.1:8000/api/v1/health/live

Emails and other background work need a [Celery worker](docs/development.md#background-tasks). In local development, the worker prints emails to its console.

## Documentation

| Page | What it covers |
| --- | --- |
| [Development](docs/development.md) | Settings, local services, tests, lint, background tasks, the frontend, and test data |
| [Environment variables](docs/environment-variables.md) | Every setting, its default, and where production sets it |
| [Deployment](docs/deployment.md) | The production image, App Platform, releases, costs, and error monitoring |
| [Runbook](docs/runbook.md) | What to do when something breaks in production |
| [Partner docs](docs/partners/) | The match payload, webhooks, error codes, the rating card, and the sandbox |
| [Domain language](CONTEXT.md) | What Match, Ledger, Replay, Reliability, and other terms mean |
| [Decision records](docs/adr/README.md) | Why things are the way they are |
| [Personal data inventory](docs/privacy/personal-data-inventory.md) | Every personal data field OPEN stores |

The backend is Python 3.13 and Django 5.2 LTS, with django-ninja, Postgres, Valkey, and Celery.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow. Every commit must be signed off. Use only made-up data: never put real player names, contact details, or match histories in this repository.

Found something wrong? [Open a bug report](https://github.com/openpickleball/backend/issues/new?template=bug_report.yml). Ask questions in the organization's [discussions](https://github.com/openpickleball/.github/discussions). Report security problems privately, as described in the [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md).

## License

This repository is licensed under [AGPL-3.0-or-later](LICENSE). API specifications are licensed under Apache-2.0 and published at [partner.openpb.org](https://partner.openpb.org); `openapi/openapi.json` here is a generated copy, not the canonical one. See [how OPEN is licensed](https://github.com/openpickleball/.github/blob/main/LICENSING.md).
