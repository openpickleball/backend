# Data store access

How production's Postgres and Valkey are locked down, and how to check it (issue #103, ADR 0087; the backup user and its trusted sources, #67, ADR 0089), plus Valkey's idle timeout setting (#468). Do every check in sections 1 to 6 once the app exists and before production opens to players (#68), and again after any change to a cluster, its users or pool, or the app. Section 7 is a recommended setting, not a check that blocks opening. Settings check TLS at startup; the rest lives in DigitalOcean and is set by hand.

Never paste a password, a connection string, or a query result that holds personal data into an issue, a pull request, or a chat. Use made-up values in examples.

## 1. Trusted sources

Each cluster accepts connections only from the app, plus a maintainer's own IP address for the time a task needs it. Once the off-platform backup is on (ADR 0089; it starts before the pilot opens, or when the first real player signs up if that comes first), Postgres also accepts the backup Droplet's public IPv4 address. Valkey does not.

Set them:

```bash
doctl databases firewalls append <pg-cluster-id> --rule app:<app-id>
doctl databases firewalls append <valkey-cluster-id> --rule app:<app-id>
doctl databases firewalls append <pg-cluster-id> --rule ip_addr:<droplet-ip>
```

Add the last rule only when the off-platform backup starts. Read the Droplet's public IPv4 address in the backup account (the Droplet's page, or `doctl compute droplet get <droplet-id> --format PublicIPv4`). A Droplet keeps that address until it is destroyed. DigitalOcean's documentation does not say outright that the Droplet's outbound traffic leaves from it, so this is unchecked: the first backup run shows it.

Check them:

```bash
doctl databases firewalls list <pg-cluster-id>
doctl databases firewalls list <valkey-cluster-id>
```

Expect one `app` rule naming the app's id on each. On Postgres, once the off-platform backup is on, expect also one `ip_addr` rule, the backup Droplet's address; on Valkey, nothing else. Remove any other `ip_addr` rule left from a past task with `doctl databases firewalls remove <cluster-id> --uuid <rule-uuid>`.

## 2. TLS

With `DJANGO_DEBUG` off, the app does not start when `DATABASE_URL` or `DIRECT_DATABASE_URL` lacks `sslmode=require` (or `verify-ca`, `verify-full`) or a password, or when `REDIS_URL` is not `rediss://` with a password, unless the host is `localhost` or a loopback IP. The error names the variable only. DigitalOcean's bound strings (`${pg.DATABASE_URL}`, `${valkey.DATABASE_URL}`) and the pool's own connection string, which `DATABASE_URL` holds as a secret, already meet these rules.

Check the pool leg from a running `web` container (App Platform console, Console tab). Through the pool, `pg_backend_pid()` names PgBouncer's own server connection, not the app's, so the app-to-pool leg is checked on the client side.

The app to the pool (`DATABASE_URL`):

```bash
python manage.py shell -c "from django.db import connection; connection.ensure_connection(); print(connection.connection.pgconn.ssl_in_use)"
```

Expect `True`.

The database itself (`DIRECT_DATABASE_URL`) is set on the `migrate` job alone (ADR 0087), so `web` has no `direct` connection to check. Its TLS is enforced at the migrate job's startup: with `DJANGO_DEBUG` off, the job does not start without `sslmode` and a password. Check instead that `web` holds no owner URL:

```bash
python manage.py shell -c "from django.conf import settings; import os; print(sorted(settings.DATABASES), 'DIRECT_DATABASE_URL' in os.environ)"
```

Expect `['default'] False`. Managed Valkey accepts TLS connections only.

## 3. Users and grants

Three database users, none a superuser:

- `open` owns database `open` and every table. Migrations run as it (`DIRECT_DATABASE_URL`, `${pg.DATABASE_URL}`, the spec's `db_user`), set on the `migrate` job alone, so web, worker, and beat never hold its credentials.
- `open_app` is the runtime user. The pool `open-pool` is created for it, so `DATABASE_URL` (a secret holding the pool's own connection string, README, "Before the first deploy") connects as `open_app`.
- `open_backup` is the off-platform backup job's read-only user (ADR 0089). Only the backup account's job connects as it, straight to the database, never through the pool.

Set them up once, in this order:

1. Create the database `open` and the users `open` and `open_app`, since a new cluster has none of them: `doctl databases db create <pg-cluster-id> open`, `doctl databases user create <pg-cluster-id> open`, and `doctl databases user create <pg-cluster-id> open_app`.
2. Make `open` the owner of the database: as `doadmin`, `ALTER DATABASE open OWNER TO open;`.
3. Create the pool for `open_app`: `doctl databases pool create <pg-cluster-id> open-pool --size 10 --mode transaction --db open --user open_app`. A pool made earlier for `open` is deleted and made again: `doctl databases pool delete <pg-cluster-id> open-pool`.
4. As `open`, run the grants file from a checkout of the commit you will deploy, from a machine in the trusted sources:

   ```bash
   psql "<the database's own connection string, as open>" -v ON_ERROR_STOP=1 -f docs/runbooks/app-user-grants.sql
   ```

   No table exists yet, so it prints a notice that `audit_auditevent` does not exist and sets the default privileges: every table and sequence `open` creates later is granted to `open_app`.
5. Deploy. The deploy job's `migrate` creates the tables as `open`, and `open_app` can already use them, so the readiness check (`/api/v1/health/ready`, which the Deploy workflow waits on) passes. The answer of that check depends only on a connection, `SELECT 1`, and Valkey. After a pass it also stores the running release in a table (`operations_releasemarker`), and a failure there does not change the answer.
6. Run the grants file again, the same way, for the audit table's rules. It prints no notice this time.

Between steps 5 and 6, `open_app` holds UPDATE and DELETE on `audit_auditevent` through the default privileges. The append-only trigger and the ORM still refuse those changes, but the database privileges do not; step 6 closes that gap, so run it right after the first deploy.

The file is safe to run again. Run it again after a migration adds a table that needs narrower grants than the defaults (add that table to the file first).

Then set up the backup user, once, before the backup job's first run (ADR 0089; [Off-platform backup setup](offsite-backup-setup.md), step 6):

1. Create it: `doctl databases user create <pg-cluster-id> open_backup`. Keep its password only in `BACKUP_DATABASE_URL`, in the backup Droplet's root-only `/etc/open-backup/backup.env`.
2. As `doadmin`, make it read-only by default and limit its connections: `ALTER ROLE open_backup SET default_transaction_read_only = on;` and `ALTER ROLE open_backup CONNECTION LIMIT 2;`. Whether `doadmin` may alter a user `doctl` created is unchecked; if it may not, ask DigitalOcean support, since the grants below still keep the user from writing.
3. As `open`, run the backup grants file the same way as step 4 above:

   ```bash
   psql "<the database's own connection string, as open>" -v ON_ERROR_STOP=1 -f docs/runbooks/backup-user-grants.sql
   ```

   It grants SELECT on every table and sequence, and the same for every table and sequence `open` creates later, and nothing that writes. It is safe to run again. It refuses the owner and the roles the app user's file refuses, and more: a backup user with CREATEDB or REPLICATION, one that belongs to any role but the five read roles it names, and a database where PUBLIC can write (ADR 0089).
4. Put the cluster's CA certificate (the cluster's Overview page, Download CA certificate) on the backup Droplet as `/etc/open-backup/ca.pem`, root-only, mode 600. The wrapper passes it to the job as `BACKUP_DATABASE_CA_CERT`. The job always connects with `sslmode=verify-full`.

## 4. Role attributes

As `open`, run the queries below. Until the off-platform copy is on, the backup user does not exist, so leave out the `open_backup` queries and expectations: `'open_backup'::regrole` and `pg_has_role('open_backup', ...)` fail on a missing role. `information_schema.role_table_grants` shows only grants that involve the current user's roles, so as `doadmin` the grants queries can return no rows and look like a pass.

```sql
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication, rolconnlimit, rolconfig
FROM pg_roles WHERE rolname IN ('open', 'open_app', 'open_backup');
SELECT pg_has_role('open_app', 'open', 'MEMBER'), pg_has_role('open_backup', 'open', 'MEMBER');
SELECT DISTINCT privilege_type FROM information_schema.role_table_grants
WHERE grantee = 'open_backup';
SELECT r.rolname FROM pg_roles r
WHERE r.oid <> 'open_backup'::regrole AND pg_has_role('open_backup', r.oid, 'MEMBER');
SELECT tableowner, count(*) FROM pg_tables WHERE schemaname = 'public' GROUP BY tableowner;
SELECT privilege_type FROM information_schema.role_table_grants
WHERE grantee = 'open_app' AND table_name = 'audit_auditevent' ORDER BY 1;
```

Expect:

- `rolsuper` and `rolbypassrls` false for all three. Neither `open_app` nor `open_backup` has `rolcreaterole` or `rolcreatedb`, and `open_backup` has no `rolreplication`; if DigitalOcean gave any, remove it as `doadmin` (`ALTER ROLE open_app NOCREATEROLE NOCREATEDB;`, and `ALTER ROLE open_backup NOCREATEROLE NOCREATEDB NOREPLICATION;`). Whether `doadmin` may remove REPLICATION is unchecked: on Postgres 16 and later that needs a superuser or a role that holds REPLICATION itself; if it may not, ask DigitalOcean support. The backup grants file refuses `open_backup` with any of them.
- `open_backup` has `rolconnlimit` 2 and `default_transaction_read_only=on` in `rolconfig`.
- Both `pg_has_role` false: neither user may act as the owner.
- Only `SELECT` for `open_backup`.
- No rows from the membership query, or only `pg_read_all_data`, `pg_read_all_stats`, `pg_stat_scan_tables`, `pg_monitor`, and `pg_read_all_settings`. The backup grants file refuses any other membership, such as `open_app`, `pg_signal_backend`, or `pg_maintain`: revoke it as `doadmin`.
- Every table owned by `open`.
- Only `INSERT` and `SELECT` on `audit_auditevent`.

## 5. Two-factor authentication on the DigitalOcean team

Anyone who can change a cluster can undo all of the above. In the DigitalOcean control panel, Settings, Team, require two-factor authentication for every team member, and check that each member's row shows it as on. Keep the team to the people who run production.

## 6. Secret scan

The `Secrets` workflow (`.github/workflows/secrets.yml`) runs gitleaks over the whole git history on every pull request and push to `main`. A finding fails the check.

- A real secret: rotate it first (a new password, key, or token, set in the App Platform console), then remove it from the code. It stays in the history, so rotating is what makes it safe.
- Not a secret (a made-up test value or a published test vector): check it by hand, then add its fingerprint (`commit:path:rule:line`, from the scan's report) to `.gitleaksignore` with a comment saying why. A file with a merge conflict prints its path with a `b/` prefix: copy the fingerprint as printed. A fingerprint names a commit, so one for a pull request's own commit goes stale if that commit is rebased or squashed: add it once the history is final.

The scan uses only gitleaks' default rules. Inline `gitleaks:allow` comments and a repository `.gitleaks.toml` are ignored. The scan also covers files git treats as binary (a `.gitattributes` `-diff` line or a NUL byte makes one) and the full content of a file renamed in an ordinary commit. It ignores the user's and the system's git configuration, and `git replace` (#800). It prints the entries of `.gitleaksignore`, whose findings it skips. It does not find a secret in gitleaks' default allowlisted paths (such as `node_modules/`, `venv/lib/`, lock files, and `.svg` or `.pdf` files), in a file stored as UTF-16, or in a commit message. It also misses a secret added to an allowlisted path when a merge then moves the file to another path. So reviewers check changes to `.gitleaksignore`, and any secret-looking content in those places. It scans the checked-out commit's whole history, not other branches.

The `main` ruleset requires the `gitleaks` check, so a pull request with a finding cannot merge.

To scan locally the way the workflow does, from the repository root, with gitleaks installed from its release page and checked against the release's checksums file:

```bash
bash scripts/scan_secrets.sh "$(command -v gitleaks)"
```

The script runs gitleaks with `-v --redact` and the default rules only, scans merge commits with `--remerge-diff`, and fails when the history was not fully scanned (see `CONTRIBUTING.md`, "Secrets"). `bash scripts/check_scan_secrets.sh "$(command -v gitleaks)"` checks the script itself on throwaway repositories.

## 7. Valkey idle timeout

Set Valkey's `valkey_timeout` to 0, so the server never closes an idle client connection. A new cluster starts at 300 seconds. Set it:

```bash
doctl databases configuration update <valkey-cluster-id> --engine valkey --config-json '{"valkey_timeout":0}'
```

Check it:

```bash
doctl databases configuration get <valkey-cluster-id> --engine valkey -o json
```

Expect `valkey_timeout` to be 0. At 300, Valkey can close a connection that a process leaves idle for 5 minutes, such as a web process's cache connection at a quiet time. The worker's and beat's main connections seldom sit idle that long, since a task runs every minute (`send-due-webhook-events`). The app recovers (the cache, task publishes, and the worker's acks and unacked writes retry once on a new connection, and the worker reopens its waiting connection itself, #468), so the default is not an outage and this check does not block opening to players. The setting lives only in DigitalOcean, and a rebuilt cluster starts at 300 again.
