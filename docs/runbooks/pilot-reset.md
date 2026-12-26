# Pilot reset

How to recreate production's database once, just before the pilot opens (issue #711, ADR 0152). Production still holds made-up Accounts, Players, and matches from #62. The Ledger is append-only, so nothing can delete those matches later, and the first official ratings will be calculated from the whole Ledger (#548). So the database `open` is dropped and created again, empty, on the same cluster, while the app is archived, and everything outside Postgres that points at the old records is cleared. From then on every record is real, and the Ledger is never reset again.

**When:** on or after January 19, 2027, once the 30-day comment period on openpickleball/.github#63 has ended and its outcome is recorded there, and before the opening date is posted. No league or partner platform sends a real match before the reset is done. Allow about two hours for Part 2.

The owner runs it once, in production's DigitalOcean team, with a second maintainer watching, as [Restore](restore.md), section 4, asks for its change to production. If no second maintainer is available, say so in the record on #711 (step 33).

Do the steps in order. Each ends with a "Check:" line: do not go on until it passes. None of these steps has been run against production yet, so a step that does not match what DigitalOcean shows is a finding: stop, note it on #711, and fix this runbook. Steps 1 to 6 change nothing in production. Step 13 drops the old data. Before every drop of database `open`, on any path, save the codes it holds (step 11), and every load of them merges (step 19). When you stop partway, see Rollback for the stage you are at, and always remove your address from the trusted sources (step 28) before you leave.

Never paste a password, a key, a connection string, an address, an id, or a query result into an issue, a pull request, or a chat. This runbook holds none, and the commands below use placeholders in angle brackets.

## What you need

- doctl, authenticated to production's team.
- `psql`, `pg_dump`, and `pg_restore` 18 (the last two only for Rollback, stage e), `jq`, `s3cmd`, and `valkey-cli` (or `redis-cli` 7 or later) built with TLS.
- A checkout of this repository at production's release tag, not main, with `uv sync` done and a `.env` copied from `.env.example`, for the grants files, `migrate`, and `check_restore`. Main may hold migrations production has not applied. `migrate` writes no encrypted value on an empty database, so the `.env`'s local keys do not matter.
- The app's id (`doctl apps list --format ID,Spec.Name`), and the digest from the last successful Deploy run's summary, never one read from the live spec (README, "Releases and deploys").
- Production's CA certificate, for `sslmode=verify-full`: `doctl databases get-ca <pg-cluster-id> -o json | jq -r .certificate | base64 --decode > ca.pem`, in a directory only you can read (`umask 077`). Check that the file starts with `-----BEGIN CERTIFICATE-----`.
- The host and port of each cluster: `doctl databases connection <pg-cluster-id> --format Host,Port,User` and `doctl databases connection <valkey-cluster-id> --format Host,Port,User`. Never print the full connection, which holds the password.
- The passwords of `doadmin`, `open`, and Valkey's user, from each cluster's page in the control panel. Type them only at a prompt.
- No `PG*` variable set in your shell (`env | grep '^PG'` prints nothing): libpq reads them.
- [Off-platform backup setup](offsite-backup-setup.md), for step 32. It comes with the #67 pull request (#748), which must be merged before the reset. Until then, the same steps are in README, "Off-platform backups".

The psql commands below connect with a keyword string and no password, so psql prompts for it:

```bash
psql "host=<pg host> port=25060 dbname=defaultdb user=doadmin sslmode=verify-full sslrootcert=<path to ca.pem>"
psql "host=<pg host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to ca.pem>" -v ON_ERROR_STOP=1
```

The first is "as `doadmin`" below, the second "as `open`". Both connect straight to the database on port 25060, never through the pool.

The Valkey commands read the password at a prompt, so it is never on a command line:

```bash
read -rs REDISCLI_AUTH; export REDISCLI_AUTH
valkey-cli --tls -h <valkey host> -p <valkey port> --user <valkey user> <command>
```

`redis-cli` reads `REDISCLI_AUTH`. Check under `--pass` in `valkey-cli --help` which variable your `valkey-cli` reads, and use that name. `unset REDISCLI_AUTH` when the step is done.

## Part 1: Before the reset

Days before the reset. Nothing here changes production.

### 1. Real players

As staff, in the admin, look at the Accounts and Players lists, and decide whether any belongs to a real person (not a maintainer, and not made up for #62). Write down only whether there are any.

If there are, email each one from a maintainer's own mail, at least 14 days before the reset date. Say the date, how to download their data (the data export in the app), and that they can sign up again after the reset.

Check: a comment on #711 says "no real players" or "real players emailed on <date>", with no names, addresses, or counts.

### 2. The date and the freeze

Pick the date and the start time, in UTC, outside both clusters' maintenance windows (each cluster's Settings page shows its window). From step 9 until step 31, nothing else may change the app: approve no backend Deploy run, ship no frontend release (it redeploys this whole app and runs `migrate`), and make no other live spec change. From step 9 until step 26's deployment is live, merge nothing to frontend `main` either: every deployment builds the PWA from frontend `main` at its head (README, "Releases and deploys"), and a broken `main` fails it. Tell the other maintainers.

Check: on the day, before step 9, `doctl apps list-deployments <app-id>` shows no deployment pending or in progress, no Deploy run (here) or Deploy app run (openpickleball/frontend) waits for approval, and frontend `main`'s head builds (its CI is green).

### 3. What is set up again by hand

Gone with the database, and set up again after the reset:

| What | After the reset |
| --- | --- |
| Staff Accounts, their TOTP, their accepted agreements, and Moderator group membership | Set up again in step 29 |
| `DATABASE_URL` (the pool's connection string) | Set again in step 25 |
| The issued OPEN Codes (`public_ids_issuedcode`, ADR 0008) | Saved in step 11, loaded again in step 19 |
| `open_backup`'s grants | Step 20 |

Gone with the database, and not recreated:

| What | After the reset |
| --- | --- |
| Test Partner Applications, Organizers, Clubs, Events, platform player links, and webhook endpoints | Partners register again |
| Sessions, push subscriptions, and profile pictures | Players sign in and turn on notifications again |
| The cache and queued tasks in Valkey | Cleared in step 23 |

Unchanged on the same cluster: the users `open` and `open_app` (and `open_backup`, if it exists) and their passwords, the trusted sources, the CA certificate, `cluster_name` in `.do/production.yaml`, the Insights alert rules (docs/runbook.md, "Alerts"), Valkey's settings (`valkey_maxmemory_policy`, `valkey_timeout`), the app alerts and their destinations, the `production` GitHub environment, and Sentry's cron monitors. The Moderator group and its permissions come back with the migrations; only its members are set by hand. `FIELD_ENCRYPTION_KEYS` does not need to change. If you rotate it anyway, do it in step 25, before the first real sign-up.

Check: you have the staff email addresses and their authenticator apps ready.

### 4. Backups and the privacy promise

Privacy Policy version 25 says that backups, server logs, and error reports from before the reset are gone within 30 days after it (openpickleball/frontend#785). Check where each is now:

1. Managed backups: `doctl databases backups <pg-cluster-id>`. They are kept seven days, so on the same cluster the ones holding the old data age out inside the 30 days. They are also the rollback (see Rollback).
2. The off-platform backup: it is not on yet (ADR 0089), so there is no backup Droplet and no copy of the old data. If it was turned on before the reset after all, its user `open_backup` and the Droplet's `ip_addr` trusted source belong to the cluster and survive the drop. Then: stop its timer before step 9 (`systemctl disable --now open-backup.timer` on the Droplet), and follow the steps marked "If the off-platform backup is on" below.
3. Error reports: on Sentry's subscription or data retention page for the `backend` project, read how long errors, traces, and logs are kept. Traces are on by default (`SENTRY_TRACES_SAMPLE_RATE`), and logs only when `SENTRY_ENABLE_LOGS` is set. If any is kept more than 30 days, step 35 deletes that data from before the drop.
4. Logs: App Platform keeps runtime logs only until the next deployment, so step 9's deployment ends them. Build and deploy logs are kept 90 days and hold no personal data (ADR 0009, docs/runbook.md, "Log retention").

Check: the newest managed backup is under 24 hours old, you have written down which case of point 2 applies, and you have noted Sentry's retention for errors, traces, and logs.

### 5. Rehearse on your machine

Rehearse the database steps against a throwaway container, never production. Use a free local port, not the one compose's Postgres uses:

```bash
docker run --rm -d --name open-reset-rehearsal -e POSTGRES_PASSWORD=<made-up password> -p 127.0.0.1:55432:5432 postgres:18
```

Use the same release tag that step 17 runs on the day. If a new release ships between the rehearsal and the reset, rehearse again: `check_restore` counts rows in tables such as `auth_permission` and `django_content_type`, which change with releases.

Then, from the release tag checkout:

1. As `postgres`, create the roles and the database: `CREATE ROLE open LOGIN PASSWORD '<made-up>';`, `CREATE ROLE open_app LOGIN PASSWORD '<made-up>';`, and `CREATE DATABASE open OWNER open;`.
2. As `open`, run `docs/runbooks/app-user-grants.sql`. It prints the notice that `audit_auditevent` does not exist.
3. Migrate as `open`: `DATABASE_URL='postgresql://open:<made-up>@127.0.0.1:55432/open' DIRECT_DATABASE_URL= DATABASE_POOLED= uv run python manage.py migrate`.
4. As `open`, run the grants file again. It prints no notice.
5. Run `check_restore` the same way as point 3, and keep its row counts: they are what the migrations alone leave, and step 22 compares production with them.
6. As `open`, rehearse the issued codes copy (steps 11 and 19): insert one made-up row (`INSERT INTO public_ids_issuedcode (code, issued_at) VALUES ('<made-up code>', now());`), `\copy public_ids_issuedcode (code, issued_at) TO '<file>' WITH (FORMAT csv)`, `DELETE FROM public_ids_issuedcode;`, then load it back the way step 19 does (the temporary table and the merge), and count the rows.
7. As `postgres`, `CREATE ROLE open_backup LOGIN PASSWORD '<made-up>';`, `ALTER ROLE open_backup SET default_transaction_read_only = on;`, and `ALTER ROLE open_backup CONNECTION LIMIT 2;`. Then, as `open`, run `docs/runbooks/backup-user-grants.sql`.
8. As `open`, run the queries in [Data store access](data-store-access.md), section 4.
9. `docker stop open-reset-rehearsal` (the container is removed on stop), and delete the file.

Check: every command ends without error, the copy loads back the one row, the section 4 queries give the expected results, and you have the rehearsal's row counts.

### 6. The new wording

Both policies, the home page, and the app's signup screen say that accounts will be erased. That is no longer true for someone who signs up after the reset. openpickleball/frontend#778 holds the new Privacy Policy and Terms wording. Get that release ready, to ship in step 31, and keep #778 unmerged until step 26's deployment is live, so no deployment during the reset builds it early. Get the backend side ready too: a pull request that moves the code defaults of `TERMS_OF_SERVICE_VERSION` and `PRIVACY_POLICY_VERSION` in `config/settings.py` (now 8 and 25). Production leaves both at the default (README, "Environment variables"), and the defaults must match what openpb.org shows (the Agreement versions workflow checks them), so a backend release is the only route. Releases are at most one a week: plan it as that week's backend release, tagged after step 26, so the tag used for the reset does not carry the new versions.

Check: the frontend release and the backend pull request are reviewed and ready, and neither is merged.

## Part 2: The reset

One sitting, in order. The app stays archived from step 9 until the recreated database has passed its checks (steps 21 and 22), and is restored in step 26.

### 7. Your address in the trusted sources

```bash
doctl databases firewalls append <pg-cluster-id> --rule ip_addr:<your address>
doctl databases firewalls append <valkey-cluster-id> --rule ip_addr:<your address>
```

Check: `doctl databases firewalls list <pg-cluster-id>` and the same for Valkey each show the app's rule and your address (and, if the off-platform backup is on, the Droplet's rule on Postgres).

### 8. Real players, again

Just before the archive, look again at the Accounts and Players lists, as in step 1. Write down only yes or no, and the UTC date and time you looked (for example 2027-01-20 14:05).

Check: nobody real signed up after step 1. If someone did, stop: remove your address (step 28), email them as in step 1, and pick a new date.

### 9. Archive the app

Archiving stops every running component and serves an offline page at the app's address (DigitalOcean's documentation). Use the spec change procedure (README, "Releases and deploys", "A spec change"), pinned to the last good digest. In `$work/live.json`, add at the top level:

```json
"maintenance": {"archive": true}
```

Do not use `maintenance.enabled` alone: DigitalOcean's documentation does not say it stops workers and jobs. While the app is archived, Sentry's cron monitors miss their check-ins and alert: expect that, and tell the other maintainers.

Check: the deployment is ACTIVE, and write down the time it went live. `https://api.openpb.org/api/v1/health/live` and `https://app.openpb.org/` show the offline page, not the app. The app's Overview or Insights page in the control panel shows `web`, `worker`, and `beat` with no running instance. On Valkey, `CLIENT LIST` lists only your own connection. Managed Valkey may refuse `CLIENT LIST`: then rely on the control panel's components view and the query below alone, and note it on #711. As `doadmin`:

```sql
SELECT usename, state, state_change FROM pg_stat_activity WHERE datname = 'open' ORDER BY state_change;
```

shows no `open` session, and every `open_app` session is `idle` with a `state_change` before the archive deployment went live. Those are the pool's own server connections. A pool health check can touch one; if a row looks newer, run the query again a minute later: a live worker shows `active` rows or times that keep moving. If `worker` or `beat` still run, stop: archiving did not do what the documentation says. Restore the app (Rollback, stage a) and note it on #711.

### 10. Record T0

Write down, in your own notes, the UTC time of step 9's check. This is T0: no write reached the database after it, and it is the point the rollback goes back to. Then list the backups again.

A sign-up can land between step 8's look and the archive. As `open`, on the old database, count the Accounts that are not staff and joined after step 8's look. Use the date and time written down in step 8, rounded down, not up:

```sql
SELECT count(*) FROM accounts_user WHERE NOT is_staff AND date_joined > '<date and time of step 8>+00';
```

Check: T0 is written down, `doctl databases backups <pg-cluster-id>` shows a backup under 24 hours old, and the count is 0. If it is not 0, someone signed up in the window: stop before step 12, restore the app (Rollback, stage a), and email them first, as in step 1.

### 11. Save the issued codes

ADR 0008 promises that an OPEN Code is never issued twice. The table `public_ids_issuedcode` remembers every code ever issued, and the drop empties it. Save it, as `open`, into a directory only you can read (`umask 077`):

```sql
\copy public_ids_issuedcode (code, issued_at) TO '<file>' WITH (FORMAT csv)
SELECT count(*) FROM public_ids_issuedcode;
```

The file holds codes and times only, no personal data. Keep it until step 26 is done, then delete it. Every rollback path deletes its saved files at its end.

Check: the file's line count (`wc -l <file>`) equals the count, and you have written the count down.

### 12. Delete the pool

The pool names the database, so it goes first:

```bash
doctl databases pool delete <pg-cluster-id> open-pool
```

Check: `doctl databases pool list <pg-cluster-id> --format Name,Database,User,Mode,Size` lists no pool.

### 13. Drop the database

This deletes the old data. Before this step, Rollback stage b still brings everything back without a backup.

```bash
doctl databases db delete <pg-cluster-id> open
```

If it refuses because sessions remain, list them as `doadmin`, from `defaultdb`:

```sql
SELECT pid, usename, application_name FROM pg_stat_activity WHERE datname = 'open';
SELECT pg_terminate_backend(<pid>);
```

Run the second line for each session, then try the delete again. Whether `doadmin` may end another user's session is unchecked; if it may not, ask DigitalOcean support.

Check: `doctl databases db list <pg-cluster-id>` no longer lists `open`, and you have written down the UTC time the drop finished.

### 14. Create it again

```bash
doctl databases db create <pg-cluster-id> open
```

Then, as `doadmin`, make `open` its owner:

```sql
ALTER DATABASE open OWNER TO open;
```

Check: as `doadmin`, `SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'open';` prints `open`. As `open`, `\dt` finds no relations. `doctl databases user list <pg-cluster-id> --format Name,Role` lists `doadmin`, `open`, and `open_app`, and no `open_backup`. If the off-platform backup is on, it lists `open_backup` too.

### 15. Create the pool again

```bash
doctl databases pool create <pg-cluster-id> open-pool --size 10 --mode transaction --db open --user open_app -o json | jq 'if type == "array" then .[0] else . end | {name, db, user, mode, size}'
```

Check: `doctl databases pool list <pg-cluster-id> --format Name,Database,User,Mode,Size` shows `open-pool` on database `open`, user `open_app`, mode `transaction`, size 10.

### 16. The first grants run

As `open`, from the release tag checkout:

```bash
psql "host=<pg host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to ca.pem>" -v ON_ERROR_STOP=1 -f docs/runbooks/app-user-grants.sql
```

No table exists yet, so it sets the default privileges for the tables `migrate` creates ([Data store access](data-store-access.md), section 3).

Check: it ends without error and prints the notice that `audit_auditevent` does not exist.

### 17. Migrate, while the app is archived

From the release tag checkout, as `open`, straight to the database:

```bash
read -rs OPEN_PASSWORD
DATABASE_URL="postgresql://open:${OPEN_PASSWORD}@<pg host>:25060/open?sslmode=verify-full&sslrootcert=<path to ca.pem>" DIRECT_DATABASE_URL= DATABASE_POOLED= uv run python manage.py migrate
```

Keep `OPEN_PASSWORD` set until step 22. If you stop anywhere between this step and step 22, `unset OPEN_PASSWORD` first.

Check: it ends without error, and its last lines show the release's last migrations applied.

### 18. The second grants run

As `open`, the same command as step 16, for the audit table's rules.

Check: it ends without error and prints no notice.

### 19. Load the issued codes again

Load them through a temporary table, and merge, so a code already in the table is kept once. As `open`, in one session:

```sql
CREATE TEMP TABLE issued_codes_in (code varchar(32), issued_at timestamptz);
\copy issued_codes_in FROM '<file>' WITH (FORMAT csv)
INSERT INTO public_ids_issuedcode (code, issued_at) SELECT code, issued_at FROM issued_codes_in ON CONFLICT (code) DO NOTHING;
SELECT count(*) FROM public_ids_issuedcode;
```

`code` is unique, so `ON CONFLICT (code)` skips a code the table already holds.

Check: the count is at least the one written down in step 11, and equals it on the first run.

### 20. The backup user

For the off-platform backup (#67), after `migrate` and the second grants run:

```bash
doctl databases user create <pg-cluster-id> open_backup -o json | jq 'if type == "array" then .[0] else . end | {name, role}'
```

Do not keep its password now: the setup runbook's settings step reads it later from the cluster's Users page in the control panel. If the off-platform backup is on, `open_backup` already exists: skip the create. Then, in either case, as `doadmin`:

```sql
ALTER ROLE open_backup SET default_transaction_read_only = on;
ALTER ROLE open_backup CONNECTION LIMIT 2;
```

Then, as `open`:

```bash
psql "host=<pg host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to ca.pem>" -v ON_ERROR_STOP=1 -f docs/runbooks/backup-user-grants.sql
```

Do not add a trusted source for a backup Droplet that does not exist yet. Whether `doadmin` may alter a user `doctl` created is unchecked; if it may not, ask DigitalOcean support ([Data store access](data-store-access.md), section 3).

Check: both commands end without error, and `doctl databases user list <pg-cluster-id> --format Name,Role` lists `open_backup`.

### 21. Users and grants checks

Run [Data store access](data-store-access.md), sections 3 and 4: the queries in section 4, as `open`, the `open_backup` ones included.

Check: every query gives the expected result, every table is owned by `open`, and `open_app` has only `INSERT` and `SELECT` on `audit_auditevent`.

### 22. No made-up record is left

From the release tag checkout, run `check_restore` against production as `open`, straight to the database:

```bash
DATABASE_URL="postgresql://open:${OPEN_PASSWORD}@<pg host>:25060/open?sslmode=verify-full&sslrootcert=<path to ca.pem>" DIRECT_DATABASE_URL= DATABASE_POOLED= uv run python manage.py check_restore
unset OPEN_PASSWORD
```

It prints the migrations, tables, and audit triggers checks and each table's row count, never a row ([Restore](restore.md), section 3).

Check: the migrations, tables, and audit triggers checks pass. Beat has not run on the new database yet, so every row count equals the rehearsal's (step 5, on the same release tag), except `public_ids_issuedcode`, which equals the count from step 11. In particular `accounts_user`, `players_player`, `clubs_organizer`, `events_event`, `matches_match`, `ratings_ratingstate`, and `audit_auditevent` are 0.

### 23. Clear Valkey

The cache and the Celery queues share one Valkey database, and nothing runs now. With the password read as above:

```bash
valkey-cli --tls -h <valkey host> -p <valkey port> --user <valkey user> FLUSHALL
```

If `FLUSHALL` is refused, try `FLUSHDB`. If both are refused, delete every key with `valkey-cli <the same options> --scan | xargs -r -n 100 valkey-cli <the same options> UNLINK`, or ask DigitalOcean support. Then run `DBSIZE` with the same options, and only after that `unset REDISCLI_AUTH`.

Check: `DBSIZE` prints 0.

### 24. Delete the stored profile pictures

Make a temporary Spaces access key, limited to the bucket `open-storage` with Read/Write/Delete. Never read the app's own key from the spec. Then:

```bash
umask 077; s3dir=$(mktemp -d)
s3cmd --configure -c "$s3dir/s3cfg"
s3cmd -c "$s3dir/s3cfg" del --recursive --force s3://open-storage/
s3cmd -c "$s3dir/s3cfg" ls -r s3://open-storage/
rm -rf "$s3dir"
```

In `--configure`, give the temporary key, region `sfo3`, endpoint `sfo3.digitaloceanspaces.com`, and the DNS-style bucket host template `%(bucket)s.sfo3.digitaloceanspaces.com` (its default points at AWS), and do not let it test the key against every bucket. The pictures are at the bucket's root. Never delete the bucket: the app needs it. Then delete the temporary key.

Check: the `ls` printed nothing, and the temporary key no longer exists in the control panel.

### 25. Set `DATABASE_URL` again

The pool was created again, so set the secret even if its value looks the same. In the App Platform console, the app's Settings, App-Level Environment Variables, paste the pool's connection string as `DATABASE_URL`. Copy it with `doctl databases pool get <pg-cluster-id> open-pool -o json | jq -r 'if type == "array" then .[0] else . end | .connection.uri'` piped to your clipboard tool, never printed, and clear the clipboard after pasting. The spec never holds the plain value. If you rotate `FIELD_ENCRYPTION_KEYS`, set it here too.

Saving starts a deployment of the archived app.

Check: that deployment is ACTIVE, and the app still shows the offline page. If the app came back online instead, go on with step 26 at once anyway: the live spec still holds `maintenance`.

### 26. Restore the app

Use the spec change procedure again, pinned to the same digest. Fetch the live spec again: never reuse step 9's file. Remove the `maintenance` object from the new `$work/live.json` (or set `archive` to false). This deployment runs the `migrate` job, which finds nothing to apply, then starts `web`, `worker`, and `beat`, and builds the PWA.

Check: the deployment is ACTIVE. The `migrate` job's log (Activity tab) shows no migrations to apply. `https://api.openpb.org/api/v1/health/ready` answers 200. `doctl apps spec get <app-id> --format json | jq .maintenance` prints `null` or shows `"archive": false`.

From here the app is live again. A sign-up from now on is a real record, which is fine, but the old wording still shows until step 31, so do steps 27 to 31 the same day.

### 27. The rest of the data store checks

Run [Data store access](data-store-access.md), section 1 (trusted sources: the app's rule, your address for now, and the Droplet's rule on Postgres only if the off-platform backup is on), section 2 (TLS, from a `web` console), section 5 (two-factor authentication on the team), and section 7 (`valkey_timeout` still 0).

Check: each section passes.

### 28. Remove your address

```bash
doctl databases firewalls remove <pg-cluster-id> --uuid <rule-uuid>
doctl databases firewalls remove <valkey-cluster-id> --uuid <rule-uuid>
```

The rule ids are in `doctl databases firewalls list`. Do this whenever you stop, at any stage.

Check: `doctl databases firewalls list <pg-cluster-id>` and the same for Valkey show only the app's rule (and, if the off-platform backup is on, the Droplet's rule on Postgres).

## Part 3: After the reset

### 29. Staff Accounts

Sign up at `https://app.openpb.org` with a staff address, and verify it from the email: this also checks email delivery. Finish the Player details. Then, in a `web` console (App Platform console, Console tab), run `python manage.py shell` and type these lines, giving the address at the prompt:

```python
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
u = get_user_model().objects.get_by_natural_key(input("address: "))
u.is_staff = True
u.save()
u.groups.add(Group.objects.get(name="Moderator"))
```

Set `u.is_superuser = True` (then `u.save()`) for the owner only. Other staff get `is_staff` and the Moderator group. Add TOTP through the account endpoints and sign in to the admin at `ADMIN_URL` (README, the paragraph that starts "The admin lets in only a staff Account"). Repeat for each staff member. Do not record a match, not even a test one: it would be permanent.

Check: the verification email arrived, and the admin opens after the TOTP code.

### 30. The app works

Check: `https://api.openpb.org/api/v1/health/ready` answers 200, `https://api.openpb.org/api/v1/status/email` answers `ok`, the staff Operations page (`<ADMIN_URL>operations/`) shows a worker heartbeat under 15 minutes old and short queues, the admin's periodic tasks list the beat entries, and Sentry's cron monitors for the frequent entries (`worker-heartbeat` and the 15-minute ones, except `check-status-page-runs`, which has none) check in again. The daily ones check in at their next run.

### 31. The new wording

Merge and ship the release prepared in step 6 (openpickleball/frontend#778). In the same hour, merge the backend pull request from step 6 and ship it as that week's backend release (a new tag, deployed by the Deploy workflow), so the code defaults of `TERMS_OF_SERVICE_VERSION` and `PRIVACY_POLICY_VERSION` move with the published pages. Never set them in the console. A sign-up between the two releases records the old versions, and is then held with 403 `agreements_required` until it accepts again, so keep the gap short. Staff who accepted the old versions in step 29 accept the new ones (the API answers 403 `agreements_required` until they do). This ends the freeze from step 2.

Check: openpb.org and the app show the new Privacy Policy and Terms versions, and the staff Accounts have accepted them.

### 32. The off-platform backup

Follow [Off-platform backup setup](offsite-backup-setup.md) from its step 1, before other backlog work, as decided on #67 on 2026-12-19 (README, "Off-platform backups", until #748 is merged). In its step 6, `open_backup` and its grants already exist from step 20: add only the Droplet's `ip_addr` trusted source, and run its checks. Go on through its step 12, which records the first restore drill and closes SSH.

If the off-platform backup is on: follow that runbook's "When production's cluster changes" section instead of starting from step 1, then restart the timer (`systemctl enable --now open-backup.timer`) and run `open-backup-run --check`. Delete every object in the backup bucket written before the drop.

Check: the drill (or, if the backup was on, the next scheduled run's check-in) passes and is recorded on #67.

### 33. Record it

Comment on #711: the date, T0, who watched, which steps needed a change from this runbook, and whether every check passed. Record no data, no counts, no ids, and no connection string.

Check: the comment is posted.

### 34. Tell the comment period issue

Comment on openpickleball/.github#63 that the reset is done, so the opening date can be posted. On that date, do step 36.

Check: the comment is posted.

### 35. Within 30 days of the drop

The policy's promise (step 4), counted from the time the drop finished (step 13):

1. Eight days after the drop, `doctl databases backups <pg-cluster-id>` lists no backup taken before it.
2. `doctl databases list` shows no forked cluster (no `open-restore-*` or rollback fork) holding the old data.
3. For each Sentry data type kept longer than 30 days (step 4): delete every issue first seen before the drop, and the traces and logs from before it, by date, as far as Sentry allows. Note on #711 anything that cannot be deleted.
4. If the off-platform backup was on before the reset, the backup bucket holds no object written before the drop.

Check: each is done and noted on #711, within 30 days of the drop.

### 36. Turn on the pilot wording

Do this on the opening date, when the pilot opens. It does not wait for step 35's 30 days. Never do it before step 31 has passed: the words promise that confirmed matches will count, which is false before the reset.

It turns "demonstration" into "pilot rating" in the rating change email, on the rating card (and in the name its script gives the frame), and in the notes of match predictions and score simulations (#858). The live release must be one that reads `PILOT_OPEN`.

1. Add `PILOT_OPEN` with the value `"true"` and the scope `RUN_TIME` to the app-level `envs` of the live spec, with README's steps for a spec change ("Releases and deploys"). Put it at app level, not on one component: `web` renders the card, its script, and the notes, and `worker` renders the email.
2. Add the same entry to `.do/production.yaml` in a pull request, so the repository's spec agrees. CI needs these in the same pull request:
   - `config/tests/test_app_spec.py`: add `"PILOT_OPEN": "true"` to `LITERALS`.
   - `README.md`, the environment variable table: change the Production column of the `PILOT_OPEN` row from `default` to `spec` (`config/tests/test_env_var_table.py` checks it).
   - `config/tests/test_pilot_settings.py`: remove `test_no_app_platform_spec_turns_it_on`, which holds that no spec names the setting, and the `Path` import only it uses.

To turn it off again, set the value to `"false"` in the live spec, and in a pull request in `.do/production.yaml` and in `LITERALS`.

Check: the deployment is `ACTIVE`. If match predictions or score simulations are on, the note of an answer says "pilot ratings". If rating cards are on, a card of a player who linked the app says "Pilot rating" (a browser may keep an old card for five minutes, and the card's script, which names the frame for screen readers, for an hour). If rating change emails are on, the next ones, sent from 23:20 UTC, say "pilot rating". If none of these is on, there is nothing to see yet beyond the deployment.

## Rollback

Remove your address (step 28) whenever you stop, and `unset OPEN_PASSWORD` if it is set. At the end of every path, delete every saved codes file and dump file.

- **a. Before step 12** (the pool and the database exist): restore the app as in step 26, and delete step 11's file if it exists. Nothing is lost.
- **b. The pool is deleted, the database is not dropped:** create the pool again (step 15), set `DATABASE_URL` again (step 25), and restore the app (step 26). Delete step 11's file. Nothing is lost.
- **c. The database is dropped, the app is still archived:** fix forward: redo the failed step. To start over, go back to step 12 (the pool first, then the database). If step 19 has run, first save the recreated database's codes again (step 11, a new file), and load that file in step 19. If `open_backup` was already created, skip its create in step 20 and run only its role settings and grants.
- **d. The app is restored, and no real record exists:** archive the app again first (step 9). Check, as `open`, that `SELECT count(*) FROM accounts_user WHERE NOT is_staff;` prints 0 (no admin needed). The maintainers' own staff Accounts do not count, as in step 1. If it does not print 0, someone real signed up: go to stage f. Otherwise do as in stage c, and clear Valkey again (step 23).
- **e. Going back to the old data**, if the reset is called off before any real record, within seven days of T0:
  1. Fork the cluster at T0 ([Restore](restore.md), section 1), and replace the fork's trusted sources at once with only your address.
  2. Dump database `open` from the fork as `open`, into a directory only you can read (`umask 077`): `pg_dump --format=custom --file=<dump file> --dbname="host=<fork host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to the fork's ca.pem>"`.
  3. Archive the app again if it is live (step 9). If step 26 ran (the app was restored), check before the drop, as `open`, that `SELECT count(*) FROM accounts_user WHERE NOT is_staff;` prints 0. If it does not, someone real signed up: go to stage f. Before step 26 the app has been archived since step 9, so no sign-up was possible: skip the count. If step 19 has run (the old codes were loaded), save the recreated database's codes (step 11, a new file); otherwise skip the save. Then do steps 12 to 16 on production.
  4. Restore as `open`: `pg_restore --no-owner --no-privileges --exit-on-error --single-transaction --dbname="host=<pg host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to ca.pem>" <dump file>`. Then, if point 3 saved a file, merge it into the restored `public_ids_issuedcode` (step 19), so the codes issued since the reset stay issued.
  5. `read -rs OPEN_PASSWORD` (step 22's command uses it). Run the grants file again (step 18), and the backup grants file only if `open_backup` exists. Run `check_restore` (step 22) and compare its counts with the fork's. `public_ids_issuedcode` may hold more rows than the fork's by design: the codes issued after the reset.
  6. Clear Valkey (step 23), set `DATABASE_URL` (step 25), and restore the app (step 26). Its `migrate` job finds nothing to apply.
  7. Delete the fork, the dump file, and the codes files.

  The profile pictures do not come back. They were made-up test data.
- **f. After the first real record** (a sign-up or a match from a real person): never go back to the old data. Fix forward. The Ledger from here on is never reset again.

## If a new cluster is used instead

ADR 0152 chose the same cluster. If it cannot be used, a new cluster needs these steps on top of the ones above:

- Create its database, users, pool, and grants from nothing ([Data store access](data-store-access.md), section 3), and set Valkey's settings if Valkey is new too (README, "Before the first deploy").
- Its trusted sources start empty: add the app's rule. Add the backup Droplet's `ip_addr` rule only once the Droplet exists ([Off-platform backup setup](offsite-backup-setup.md), step 6).
- The Droplet's `/etc/open-backup/ca.pem` uses the new cluster's CA certificate.
- A new `cluster_name` changes `.do/production.yaml`, `config/tests/test_app_spec.py`, which pins it, and every doc that names `open-production-pg` (`git grep open-production-pg`), in one pull request. `scripts/restore_drill.py` reads the cluster names from the spec.
- Recreate the Insights alert rules for the new cluster's id (docs/runbook.md, "Alerts").
- Set `DATABASE_URL` to the new pool's connection string.
- Copy the issued codes (steps 11 and 19) from the old cluster.
- Before deleting the old cluster, check what happens to its backups. Delete the old cluster, and any backup of it, within 30 days of the drop.
