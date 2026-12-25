# 0087. Database users and TLS to the data stores

- Status: Accepted
- Date: 2026-12-03
- Amends: [ADR 0007](0007-append-only-audit-log.md) (the runtime role that must not own the audit table)
- Amended by: [ADR 0089](0089-off-platform-backups-pull-model.md) (a third database user, the read-only `open_backup`, and the backup Droplet's address in Postgres's trusted sources)
- Amended by: issue #800, 2026-12-24 (the secret scan also covers files git treats as binary)

This answers issue #103 (restrict and encrypt access to the managed Postgres and Valkey, and audit committed secrets).

## Context

Production reaches DigitalOcean Managed Postgres through the connection pool `open-pool` (`DATABASE_URL`) and the database itself (`DIRECT_DATABASE_URL`, ADR 0038), and Managed Valkey through `REDIS_URL`. DigitalOcean's bound connection strings carry `sslmode=require` and `rediss://`, but nothing in settings stopped a mistyped or hand-set URL from sending queries, sessions, and the task queue in plain text.

Both URLs used one user, `open`, which owns every table. The audit log's append-only trigger (`apps/audit` migration `0002_append_only`) does not stop a table's owner, who can disable it, so the app's runtime user must not own the audit table (Audit log rules).

## Decision

- **Two database users.** `open` owns the database and every table. It is the migration user: `DIRECT_DATABASE_URL` and the deploy job's `migrate` connect as it. `open_app` is the runtime user: the pool `open-pool` is created for it, so `DATABASE_URL` (requests and tasks) connects as `open_app`. Neither is a superuser.
- **Least privilege for `open_app`.** `docs/runbooks/app-user-grants.sql`, run by hand as `open`, grants CONNECT on the database, USAGE on schema `public` (no CREATE), SELECT, INSERT, UPDATE, and DELETE on every table, USAGE and SELECT on every sequence, the same for tables and sequences `open` creates later (default privileges), and only SELECT and INSERT on `audit_auditevent`. It runs only as the database's owner, and refuses an app role that is missing, a superuser, bypasses row security, has CREATEROLE, or is a member of the owner, of a role that owns a table or function in `public`, or of `pg_write_all_data`. Each run first revokes the app role's grants and default privileges, so a wider grant does not survive. A test runs that exact file against the test database. Grants are not applied by a migration: role names are deployment facts.
- **The grants run in two steps (owner's decision).** Before the first deploy, once `open_app` exists and `open` owns the database, the owner runs the file once. No table exists yet, so it skips the audit table with a notice and sets the default privileges, and the tables the first `migrate` creates are already granted: the first deploy's readiness check passes. Right after the first `migrate`, the owner runs it again for the audit table's rules.
- **TLS and a password, with DEBUG off.** Settings refuse to start when `DATABASE_URL`, or a non-blank `DIRECT_DATABASE_URL`, names a host without `sslmode` of `require`, `verify-ca`, or `verify-full` in its query (what django-environ hands psycopg; for a repeated `sslmode` it keeps the first), or without a password. They refuse a `REDIS_URL` without `rediss://` or without a password. They refuse a database URL whose query sets `host`, `hostaddr`, or `service`, since those libpq options replace the URL's host, and a query option whose name is not a plain lowercase libpq keyword (django-environ keeps a padded `sslmode ` apart from `sslmode`, and libpq still reads it). A password of only spaces counts as none. They refuse libpq's `PGHOSTADDR`, `PGSERVICE`, and `PGSERVICEFILE` when set, since each can send a connection somewhere other than the URL's host. Each error names the variable, never the value.
- **One exemption.** A host that is literally `localhost` or a loopback IP address (127.0.0.0/8, `::1`) is exempt from the TLS and password rules, so serving like production on one machine still works. No environment variable turns the check off. An empty host (a Unix socket) is not exempt. With DEBUG on, nothing changes.
- **Secret scan.** The `Secrets` workflow runs gitleaks over the full git history on every pull request and push to `main`. The binary is pinned by version and sha256 in the workflow. Findings checked by hand that are not secrets are listed by fingerprint in `.gitleaksignore`, each with a reason. Inline `gitleaks:allow` comments are ignored, and the scan passes an explicit config with only the default rules, so a repository `.gitleaks.toml` is never read. `.gitleaksignore` entries quiet findings, and reviewers check them in the diff. It scans the checked-out commit's history, not every fetched branch.
- **Cloud settings by hand.** Trusted sources, users, the pool's user, and two-factor authentication on the DigitalOcean team are set in the console or with `doctl`, and checked as `docs/runbooks/data-store-access.md` describes.

## Consequences

- A database or Valkey URL without TLS cannot reach production unnoticed: the app does not start.
- The compose `web` profile with `DJANGO_DEBUG` off is refused, because its hosts are `db` and `cache`. Run it with DEBUG on, or serve on the host against `localhost`.
- `sslmode=require` encrypts but does not verify the server's certificate. `verify-full` with DigitalOcean's CA certificate would; that is left for later.
- After a migration adds a table, default privileges grant `open_app` full row access to it. A table that needs narrower grants, like the audit log, needs its own line in the grants file and a rerun.
- The runtime user can still insert audit events and read them, as the app must.
- The secret scan has limits this decision does not close. Besides `.gitleaksignore` entries, gitleaks does not scan its default allowlisted paths (such as `node_modules/`, `venv/lib/`, lock files, and `.svg` or `.pdf` files). Reviewers check `.gitleaksignore` and secret-looking content in those files. `CONTRIBUTING.md` lists what else it cannot find.
- **Only the migrate job holds the owner's credentials (owner's decision, #103).** `DATABASE_POOLED` turns on pooled mode by itself (ADR 0038, as amended). `.do/production.yaml` sets it at app level, and sets `DIRECT_DATABASE_URL` (`${pg.DATABASE_URL}`, as `open`) on the `migrate` job alone. So `web`, `worker`, and `beat` get no direct URL and build no `direct` connection: a compromised runtime process holds only `open_app`. A limit remains: anyone who can change the app spec, or read the migrate job's environment, can still get `open`'s credentials.
- Between the first `migrate` and the second run of the grants file, `open_app` holds UPDATE and DELETE on `audit_auditevent` through the default privileges. The append-only trigger and the ORM still refuse those changes; the second run closes the gap.

## Alternatives considered

- **An environment variable that turns the TLS check off.** Rejected: one wrong setting in production would turn it off silently.
- **Applying the grants in a migration.** Rejected: migrations run in every environment, the role names differ by deployment, and the migration user would need to create roles.
- **Keeping the owner's credentials out of the runtime processes.** Chosen: a separate switch for pooled mode, `DATABASE_POOLED`, so the runtime processes need no direct URL at all, and only the `migrate` job sets `DIRECT_DATABASE_URL`. Not chosen: an app-level `DIRECT_DATABASE_URL` set to the pool URL (`open_app`), with the `migrate` job's component-level variable overriding it with `${pg.DATABASE_URL}`. That needs no code change, but it adds a second secret holding the pool's string to rotate, and it gives web, worker, and beat a `direct` alias that is not direct. Also not chosen: telling a pool from its URL (port 25061 or a pool name), which is fragile.
- **A pre-commit gitleaks hook.** Not now: GitHub's push protection already refuses known patterns, and the CI scan covers the history.
