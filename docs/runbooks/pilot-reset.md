# Pilot reset

How to recreate production's database once, just before the pilot opens (issue #711, ADR 0151). Production still holds made-up Accounts, Players, and matches from #62. The Ledger is append-only, so nothing can delete those matches later, and the first official ratings will be calculated from the whole Ledger (#548). So the database `open` is dropped and created again, empty, on the same cluster, and everything outside Postgres that points at the old records is cleared. From then on every record is real, and the Ledger is never reset again.

**When:** on or after January 19, 2027, once the 30-day comment period on openpickleball/.github#63 has ended and its outcome is recorded there, and before the opening date is posted. No league or partner platform sends a real match before the reset is done. Allow about two hours for Part 2.

The owner runs it once, in production's DigitalOcean team, with a second maintainer watching ([Restore](restore.md), section 4, asks for one for changes to production). If no second maintainer is available, say so in the record on #711 (step 27).

Do the steps in order. Each ends with a "Check:" line: do not go on until it passes. None of these steps has been run against production yet, so a step that does not match what DigitalOcean shows is a finding: stop, note it on #711, and fix this runbook. Steps 1 to 6 change nothing in production. Step 11 is the one that cannot be undone without the backups.

Never paste a password, a key, a connection string, an address, an id, or a query result into an issue, a pull request, or a chat. This runbook holds none, and the commands below use placeholders in angle brackets.

## What you need

- doctl, authenticated to production's team.
- `psql` 18, `jq`, `s3cmd`, and `valkey-cli` (or `redis-cli` 7 or later) built with TLS.
- A checkout of this repository at production's release tag, not main, with `uv sync` done and a `.env` copied from `.env.example`, for the grants files and `check_restore`. Main may hold migrations production has not applied.
- The app's id (`doctl apps list --format ID,Spec.Name`), and the digest from the last successful Deploy run's summary, never one read from the live spec (README, "Releases and deploys").
- Production's CA certificate, for `sslmode=verify-full`: `doctl databases get-ca <pg-cluster-id> -o json | jq -r .certificate | base64 --decode > ca.pem`, in a directory only you can read (`umask 077`). Check that the file starts with `-----BEGIN CERTIFICATE-----`.
- The host and port of each cluster: `doctl databases connection <pg-cluster-id> --format Host,Port,User` and `doctl databases connection <valkey-cluster-id> --format Host,Port,User`. Never print the full connection, which holds the password.
- The passwords of `doadmin`, `open`, and Valkey's user, from each cluster's page in the control panel. Type them only at a prompt.
- No `PG*` variable set in your shell (`env | grep '^PG'` prints nothing): libpq reads them.

The psql commands below connect with a keyword string and no password, so psql prompts for it:

```bash
psql "host=<pg host> port=25060 dbname=defaultdb user=doadmin sslmode=verify-full sslrootcert=<path to ca.pem>"
psql "host=<pg host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to ca.pem>" -v ON_ERROR_STOP=1
```

The first is "as `doadmin`" below, the second "as `open`". Both connect straight to the database on port 25060, never through the pool.

## Part 1: Before the reset

Days before the reset. Nothing here changes production.

### 1. Real players

As staff, in the admin, look at the Accounts and Players lists, and decide whether any belongs to a real person (not a maintainer, and not made up for #62). Write down only whether there are any.

If there are, email each one from a maintainer's own mail, at least 14 days before the reset date. Say the date, how to download their data (the data export in the app), and that they can sign up again after the reset.

Check: a comment on #711 says "no real players" or "real players emailed on <date>", with no names, addresses, or counts.

### 2. The date and the freeze

Pick the date and the start time, in UTC. From step 8 until step 25, nothing else may change the app: approve no backend Deploy run, ship no frontend release (it redeploys this whole app and runs `migrate`), and make no other live spec change. Tell the other maintainers.

Check: on the day, `doctl apps list-deployments <app-id>` shows no deployment pending or in progress, and no Deploy run (here) or Deploy app run (openpickleball/frontend) waits for approval.

### 3. What is set up again by hand

Gone with the database, and set up again after the reset:

| What | After the reset |
| --- | --- |
| Staff Accounts, their TOTP, their accepted agreements, and Moderator group membership | Set up again in step 23 |
| `DATABASE_URL` (the pool's connection string) | Set again in step 17 |
| `open_backup` and its grants | New, in step 20 |

Gone with the database, and not recreated:

| What | After the reset |
| --- | --- |
| Test Partner Applications, Organizers, Clubs, Events, platform player links, and webhook endpoints | Partners register again |
| Sessions, push subscriptions, and profile pictures | Players sign in and turn on notifications again |
| The cache and queued tasks in Valkey | Cleared in step 15 |

Unchanged on the same cluster: the users `open` and `open_app` and their passwords, the trusted sources, the CA certificate, `cluster_name` in `.do/production.yaml`, the Insights alert rules (docs/runbook.md, "Alerts"), Valkey's settings (`valkey_maxmemory_policy`, `valkey_timeout`), the app alerts and their destinations, the `production` GitHub environment, and Sentry's cron monitors. The Moderator group and its permissions come back with the migrations; only its members are set by hand. `FIELD_ENCRYPTION_KEYS` does not need to change. If you rotate it anyway, do it in step 17, before the first real sign-up.

Check: you have the staff email addresses and their authenticator apps ready.

### 4. Backups and the privacy promise

Privacy Policy version 25 says that backups, server logs, and error reports from before the reset are gone within 30 days after it (openpickleball/frontend#785). Check where each is now:

1. Managed backups: `doctl databases backups <pg-cluster-id>`. They are kept seven days, so on the same cluster the ones holding the old data age out inside the 30 days. They are also the rollback (see Rollback).
2. The off-platform backup: it is not on yet (ADR 0089), so there is no backup Droplet and no copy of the old data, and nothing needs deleting from a backup bucket. If it was turned on before the reset after all, stop its timer before step 8 (`systemctl disable --now open-backup.timer` on the Droplet), and delete every object in the backup bucket after step 21.
3. Error reports: on Sentry's subscription or data retention page for the `backend` project, read how long events are kept. If it is more than 30 days, step 29 deletes the issues from before the reset.
4. Logs: App Platform keeps runtime logs only until the next deployment, so step 8's deployment ends them. Build and deploy logs are kept 90 days and hold no personal data (ADR 0009, docs/runbook.md, "Log retention").

Check: the newest managed backup is under 24 hours old, you have written down which case of point 2 applies, and you have noted Sentry's retention.

### 5. Rehearse on your machine

Rehearse the database steps against a throwaway container, never production. Use a free local port, not the one compose's Postgres uses:

```bash
docker run --rm -d --name open-reset-rehearsal -e POSTGRES_PASSWORD=<made-up password> -p 127.0.0.1:55432:5432 postgres:18
```

Then, from the release tag checkout:

1. As `postgres`, create the roles and the database: `CREATE ROLE open LOGIN PASSWORD '<made-up>';`, `CREATE ROLE open_app LOGIN PASSWORD '<made-up>';`, and `CREATE DATABASE open OWNER open;`.
2. As `open`, run `docs/runbooks/app-user-grants.sql`. It prints the notice that `audit_auditevent` does not exist.
3. Migrate as `open`: `DATABASE_URL='postgresql://open:<made-up>@127.0.0.1:55432/open' DIRECT_DATABASE_URL= DATABASE_POOLED= uv run python manage.py migrate`.
4. As `open`, run the grants file again. It prints no notice.
5. As `postgres`, `CREATE ROLE open_backup LOGIN PASSWORD '<made-up>';`, `ALTER ROLE open_backup SET default_transaction_read_only = on;`, and `ALTER ROLE open_backup CONNECTION LIMIT 2;`. Then, as `open`, run `docs/runbooks/backup-user-grants.sql`.
6. As `open`, run the queries in [Data store access](data-store-access.md), section 4.
7. Run `check_restore` the same way as step 3 and keep its row counts: they are what the migrations alone leave, and step 22 compares production with them.
8. `docker stop open-reset-rehearsal` (the container is removed on stop).

Check: every command ends without error, the section 4 queries give the expected results, and you have the rehearsal's row counts.

### 6. The new wording

Both policies, the home page, and the app's signup screen say that accounts will be erased. That is no longer true for someone who signs up after the reset. openpickleball/frontend#778 holds the new Privacy Policy and Terms wording and the matching backend agreement settings. Get that release ready, to ship in step 25.

Check: the frontend release and the backend agreement settings change are reviewed and ready.

## Part 2: The reset

One sitting, in order.

### 7. Your address in the trusted sources

```bash
doctl databases firewalls append <pg-cluster-id> --rule ip_addr:<your address>
doctl databases firewalls append <valkey-cluster-id> --rule ip_addr:<your address>
```

Check: `doctl databases firewalls list <pg-cluster-id>` and the same for Valkey each show the app's rule and your address.

### 8. Archive the app

Archiving stops every running component and serves an offline page at the app's address (DigitalOcean's documentation). Use the spec change procedure (README, "Releases and deploys", "A spec change"), pinned to the last good digest. In `$work/live.json`, add at the top level:

```json
"maintenance": {"archive": true}
```

Do not use `maintenance.enabled` alone: DigitalOcean's documentation does not say it stops workers and jobs.

Check: the deployment is ACTIVE. `https://api.openpb.org/api/v1/health/live` and `https://app.openpb.org/` show the offline page, not the app. `doctl apps get <app-id>` shows no running `worker` or `beat`. As `doadmin`:

```sql
SELECT usename, count(*) FROM pg_stat_activity WHERE datname = 'open' GROUP BY usename;
```

shows no `open` session, and at most the pool's own `open_app` connections. If `worker` or `beat` still run, stop: archiving did not do what the documentation says. Restore the app (see Rollback) and note it on #711.

### 9. Record T0

Write down, in your own notes, the UTC time of step 8's check. This is T0: no write reached the database after it, and it is the point the rollback goes back to. Then list the backups again.

Check: T0 is written down, and `doctl databases backups <pg-cluster-id>` shows a backup under 24 hours old.

### 10. Delete the pool

The pool names the database, so it goes first:

```bash
doctl databases pool delete <pg-cluster-id> open-pool
```

Check: `doctl databases pool list <pg-cluster-id>` lists no pool.

### 11. Drop the database

This deletes the old data. Everything before it is undone by restoring the app.

```bash
doctl databases db delete <pg-cluster-id> open
```

If it refuses because sessions remain, list them as `doadmin`, from `defaultdb`:

```sql
SELECT pid, usename, application_name FROM pg_stat_activity WHERE datname = 'open';
SELECT pg_terminate_backend(<pid>);
```

Run the second line for each session, then try the delete again. Whether `doadmin` may end another user's session is unchecked; if it may not, ask DigitalOcean support.

Check: `doctl databases db list <pg-cluster-id>` no longer lists `open`.

### 12. Create it again

```bash
doctl databases db create <pg-cluster-id> open
```

Then, as `doadmin`, make `open` its owner:

```sql
ALTER DATABASE open OWNER TO open;
```

Check: as `doadmin`, `SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'open';` prints `open`. As `open`, `\dt` finds no relations. `doctl databases user list <pg-cluster-id>` lists `doadmin`, `open`, and `open_app`, and no `open_backup`.

### 13. Create the pool again

```bash
doctl databases pool create <pg-cluster-id> open-pool --size 10 --mode transaction --db open --user open_app
```

Check: `doctl databases pool get <pg-cluster-id> open-pool -o json | jq 'if type == "array" then .[0] else . end | {db, user, mode, size}'` shows database `open`, user `open_app`, mode `transaction`, and size 10. Print only those fields: the JSON holds the password. If the filter prints nulls, list the field names with `jq '[paths | map(tostring) | join(".")]'` first, never the whole JSON.

### 14. The first grants run

As `open`, from the release tag checkout:

```bash
psql "host=<pg host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to ca.pem>" -v ON_ERROR_STOP=1 -f docs/runbooks/app-user-grants.sql
```

No table exists yet, so it sets the default privileges for the tables `migrate` creates ([Data store access](data-store-access.md), section 3).

Check: it ends without error and prints the notice that `audit_auditevent` does not exist.

### 15. Clear Valkey

The cache and the Celery queues share one Valkey database, and nothing runs now. Read the password at a prompt, so it is never on a command line:

```bash
read -rs REDISCLI_AUTH; export REDISCLI_AUTH
valkey-cli --tls -h <valkey host> -p <valkey port> --user <valkey user> FLUSHALL
valkey-cli --tls -h <valkey host> -p <valkey port> --user <valkey user> DBSIZE
unset REDISCLI_AUTH
```

`redis-cli` reads `REDISCLI_AUTH`. Check under `--pass` in `valkey-cli --help` which variable your `valkey-cli` reads, and use that name. If `FLUSHALL` is refused, try `FLUSHDB`. If both are refused, delete every key with `valkey-cli <the same options> --scan | xargs -r -n 100 valkey-cli <the same options> UNLINK`, or ask DigitalOcean support.

Check: `DBSIZE` prints 0.

### 16. Delete the stored profile pictures

Make a temporary Spaces access key, limited to the bucket `open-storage` with Read/Write/Delete. Never read the app's own key from the spec. Then:

```bash
umask 077; work=$(mktemp -d)
s3cmd --configure -c "$work/s3cfg"
s3cmd -c "$work/s3cfg" del --recursive --force s3://open-storage/
s3cmd -c "$work/s3cfg" ls -r s3://open-storage/
rm -rf "$work"
```

In `--configure`, give the temporary key, region `sfo3`, and endpoint `sfo3.digitaloceanspaces.com`, and do not let it test the key against every bucket. The pictures are at the bucket's root. Never delete the bucket: the app needs it. Then delete the temporary key.

Check: the `ls` printed nothing, and the temporary key no longer exists in the control panel.

### 17. Set `DATABASE_URL` again

The pool was created again, so set the secret even if its value looks the same. In the App Platform console, the app's Settings, App-Level Environment Variables, paste the pool's connection string as `DATABASE_URL`. Copy it with `doctl databases pool get <pg-cluster-id> open-pool -o json | jq -r 'if type == "array" then .[0] else . end | .connection.uri'` piped to your clipboard tool, never printed. The spec never holds the plain value. If you rotate `FIELD_ENCRYPTION_KEYS`, set it here too.

Saving starts a deployment of the archived app.

Check: that deployment is ACTIVE, and the app still shows the offline page. If the app came back online instead, the deployment ran `migrate` too: skip step 18's spec change and do its checks.

### 18. Restore the app

Use the spec change procedure again, pinned to the same digest, and remove the `maintenance` object from `$work/live.json` (or set `archive` to false). This deployment runs the `migrate` job as `open` on the empty database, then starts `web`, `worker`, and `beat`, and builds the PWA.

Check: the deployment is ACTIVE. The `migrate` job's log (Activity tab) shows the migrations applied. `https://api.openpb.org/api/v1/health/ready` answers 200. `doctl apps spec get <app-id> --format json | jq .maintenance` prints `null` or `"archive": false`. If `migrate` did not run, stop and note it on #711: the app is live on an empty database without tables, and the fix is a deploy (a Deploy run of the same tag), which runs it.

From here the app is live again. A sign-up from now on is a real record, which is fine, but the old wording still shows until step 25, so do steps 19 to 25 the same day.

### 19. The second grants run

As `open`, the same command as step 14, for the audit table's rules.

Check: it prints no notice. The queries in [Data store access](data-store-access.md), section 4, without the `open_backup` ones, give the expected results, and `open_app` has only `INSERT` and `SELECT` on `audit_auditevent`.

### 20. The backup user

For the off-platform backup (#67), after `migrate` and the second grants run:

```bash
doctl databases user create <pg-cluster-id> open_backup
```

Keep its password only for the setup runbook's step 8, never in your notes. Then, as `doadmin`:

```sql
ALTER ROLE open_backup SET default_transaction_read_only = on;
ALTER ROLE open_backup CONNECTION LIMIT 2;
```

Then, as `open`:

```bash
psql "host=<pg host> port=25060 dbname=open user=open sslmode=verify-full sslrootcert=<path to ca.pem>" -v ON_ERROR_STOP=1 -f docs/runbooks/backup-user-grants.sql
```

Do not add a trusted source for the backup Droplet yet: it does not exist. Whether `doadmin` may alter a user `doctl` created is unchecked; if it may not, ask DigitalOcean support ([Data store access](data-store-access.md), section 3).

Check: every query in [Data store access](data-store-access.md), section 4, the `open_backup` ones included, gives the expected result.

### 21. The rest of the data store checks

Run [Data store access](data-store-access.md), section 1 (trusted sources: the app's rule and, for now, your address), section 2 (TLS, from a `web` console), section 5 (two-factor authentication on the team), and section 7 (`valkey_timeout` still 0). Sections 3 and 4 are done. Then remove your address from both clusters (`doctl databases firewalls remove <cluster-id> --uuid <rule-uuid>`), unless step 22 runs at once; then remove it after step 22.

Check: each section passes, and in the end both firewall lists show only the app's rule.

## Part 3: After the reset

### 22. No made-up record is left

Right after step 21, from the release tag checkout, run `check_restore` against production as `open`, straight to the database:

```bash
read -rs OPEN_PASSWORD
DATABASE_URL="postgresql://open:${OPEN_PASSWORD}@<pg host>:25060/open?sslmode=verify-full&sslrootcert=<path to ca.pem>" DIRECT_DATABASE_URL= DATABASE_POOLED= uv run python manage.py check_restore
unset OPEN_PASSWORD
```

It prints the migrations, tables, and audit triggers checks and each table's row count, never a row ([Restore](restore.md), section 3).

Check: the migrations, tables, and audit triggers checks pass. Every row count matches the rehearsal's (step 5): 0, except the tables the migrations or beat fill, such as `django_migrations`, `django_content_type`, `auth_permission`, `auth_group` and `auth_group_permissions` (the Moderator group), and the `django_celery_beat` tables. In particular `accounts_user`, `players_player`, `clubs_organizer`, `events_event`, `matches_match`, `ratings_ratingstate`, and `audit_auditevent` are 0. If `accounts_user` is not 0, check in the admin that every Account joined after step 18's deployment went live: those are real sign-ups.

### 23. A staff Account

Sign up at `https://app.openpb.org` with a staff address, and verify it from the email: this also checks email delivery. Finish the Player details. Then, in a `web` console (App Platform console, Console tab), make it staff:

```bash
python manage.py shell -c "from django.contrib.auth import get_user_model; u = get_user_model().objects.get_by_natural_key('<staff address>'); u.is_staff = True; u.is_superuser = True; u.save()"
```

Add TOTP through the account endpoints, sign in to the admin at `ADMIN_URL`, and add Moderator group membership where needed (README, the paragraph that starts "The admin lets in only a staff Account"). Repeat for each staff member. Do not record a match, not even a test one: it would be permanent.

Check: the verification email arrived, and the admin opens after the TOTP code.

### 24. The app works

Check: `https://api.openpb.org/api/v1/health/ready` answers 200, `https://api.openpb.org/api/v1/status/email` answers `ok`, the staff Operations page (`<ADMIN_URL>operations/`) shows a worker heartbeat under 15 minutes old and short queues, the admin's periodic tasks list the beat entries, and Sentry's cron monitors check in.

### 25. The new wording

Ship the release prepared in step 6 (openpickleball/frontend#778), with the matching backend agreement settings. This ends the freeze from step 2.

Check: openpb.org and the app show the new Privacy Policy and Terms versions.

### 26. The off-platform backup

Follow [Off-platform backup setup](offsite-backup-setup.md) from its step 1, before other backlog work, as decided on #67 on 2026-12-19. In its step 6, `open_backup` and its grants already exist from step 20: add only the Droplet's `ip_addr` trusted source, and run its checks. Finish with its first restore drill (its step 11).

Check: the drill passes and is recorded on #67.

### 27. Record it

Comment on #711: the date, T0, who watched, which steps needed a change from this runbook, and whether every check passed. Record no data, no counts, no ids, and no connection string.

Check: the comment is posted.

### 28. Tell the comment period issue

Comment on openpickleball/.github#63 that the reset is done, so the opening date can be posted.

Check: the comment is posted.

### 29. Within 30 days of T0

The policy's promise (step 4):

1. Eight days after T0, `doctl databases backups <pg-cluster-id>` lists no backup older than T0.
2. If Sentry keeps events longer than 30 days, delete the `backend` issues last seen before T0.
3. If the off-platform backup was on before the reset, the backup bucket holds no object older than T0.

Check: each is done and noted on #711, within 30 days of T0.

## Rollback

- **Before step 10** (the pool and the database still exist): restore the app as in step 18, without changing `DATABASE_URL`. Nothing is lost.
- **From step 10 on, while no real record exists:** the usual fix is forward. Redo the failed step. To start over, drop the new, empty `open` and go back to step 11. To go back to the old data, if the reset is called off: within seven days of T0,
  1. Fork the cluster at T0 ([Restore](restore.md), section 1), and replace the fork's trusted sources at once with only your address.
  2. Dump database `open` from the fork as `open`, into a directory only you can read (`umask 077`): `pg_dump --format=custom --file=<dump file> "<the fork's connection, as open, dbname=open, sslmode=verify-full with the fork's CA>"`.
  3. Archive the app again if it is live (step 8), then do steps 10 to 14 on production.
  4. Restore as `open`: `pg_restore --no-owner --no-privileges --exit-on-error --single-transaction --dbname="<production's connection, as open, dbname=open>" <dump file>`.
  5. Run the grants file again (step 19), and the backup grants file only if `open_backup` exists. Run `check_restore` (step 22) and compare its counts with the fork's.
  6. Set `DATABASE_URL` (step 17) and restore the app (step 18).
  7. Delete the fork and the dump file.

  The profile pictures and Valkey's keys do not come back. They were made-up test data.
- **After the first real record** (a sign-up or a match from a real person): never go back to the old data. Fix forward. The Ledger from here on is never reset again.

## If a new cluster is used instead

ADR 0151 chose the same cluster. If it cannot be used, a new cluster needs these steps on top of the ones above:

- Create its database, users, pool, and grants from nothing ([Data store access](data-store-access.md), section 3), and set Valkey's settings if Valkey is new too (README, "Before the first deploy").
- Its trusted sources start empty: add the app's rule. Add the backup Droplet's `ip_addr` rule only once the Droplet exists ([Off-platform backup setup](offsite-backup-setup.md), step 6).
- The Droplet's `/etc/open-backup/ca.pem` uses the new cluster's CA certificate.
- A new `cluster_name` changes `.do/production.yaml`, `config/tests/test_app_spec.py`, which pins it, and every doc that names `open-production-pg` (`git grep open-production-pg`), in one pull request. `scripts/restore_drill.py` reads the cluster names from the spec.
- Recreate the Insights alert rules for the new cluster's id (docs/runbook.md, "Alerts").
- Set `DATABASE_URL` to the new pool's connection string.
- Before deleting the old cluster, check what happens to its backups. Delete the old cluster, and any backup of it, within 30 days of T0.
