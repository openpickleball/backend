# Restore

How to get production's database back, and how to drill it (issue #67, ADR 0089). There are two kinds of backup:

- **Managed backups and point-in-time recovery**, kept by DigitalOcean in production's own team. DigitalOcean's documentation says backups are taken daily and kept seven days, and that point-in-time recovery reaches any moment in that window. A restore always creates a new cluster. It never writes over the live one.
- **The off-platform copy**, taken daily at 03:17 UTC by the backup job on a Droplet in the backup's own DigitalOcean team (`backup/droplet/`). It is not on yet (ADR 0089): until it is, only the managed backups exist, and the off-platform sections below apply once it is on. It starts before the pilot opens, or when the first real player signs up if that comes first; [Off-platform backup setup](offsite-backup-setup.md) turns it on. Each copy is a `pg_dump` custom-format dump, encrypted with age, at `open/YYYY/MM/DD/open-YYYYMMDDTHHMMSSZ.dump.age` in the backup bucket, and is deleted 29 days after it was written. Use it when the managed backups are gone or out of reach (a lost team, a deleted cluster), or for a point older than seven days.

Never restore over the live database. Every restore below goes to a new cluster or a new, empty database, and the drill script refuses a database that already has tables. Both of its commands also refuse a target that looks like production (see Production guards, below), before they restore or check anything.

Never paste a password, a connection string, the age identity, or any row of data into an issue, a pull request, or a chat. That includes `pg_restore`'s own errors: a failed `COPY` prints a `CONTEXT` line that can quote a row. Summarize an error in your own words instead. Restored data is production's personal data: keep it in the throwaway cluster, and delete that cluster when the drill or the recovery is done.

## Deleted Accounts

A backup is never restored to bring a deleted Account back (ADR 0048). A restore to a point before an Account deletion brings that Account's personal data back, so after any restore that becomes production, run every deletion made after the restore point again. The audit log of the database that is being replaced lists them (`account.delete` events), and lists a moderator's removals of players under 13 apart (`player.underage_remove` events). Run those again as the same removal in the Player admin, never as an Account deletion: the event keeps the player's matches out of every Engine Dataset (ADR 0144). Make no Engine Dataset from a restored database until this is done.

When that database is lost, which is the off-platform copy's main case, its audit log is lost with it, and the deletions made after the copy cannot be listed from the restored data. This is an accepted limit (ADR 0089): up to one day of deletions, the time since the last daily copy, may come back unnoticed. Try first to get the list some other way: if production's team still exists, fork the lost cluster's own managed backups or point-in-time recovery to a new cluster (section 1) and read its `account.delete` and `player.underage_remove` events since the copy's time. A backup taken before a deletion still holds the data until it ages out: seven days for managed backups, 29 days for the off-platform copy (ADR 0009).

## What a restore needs

- A machine in the trusted sources of the cluster you restore to (and of production's, to compare row counts in section 3; `docs/runbooks/data-store-access.md`, section 1), with `doctl`, `psql`, `jq`, `age` 1.3.0 or later (for a restore from the off-platform copy; an older one cannot read its post-quantum key, and [Off-platform backup setup](offsite-backup-setup.md#3a-install-age), step 3a, installs it), and a `pg_restore` at least as new as the backup image's `pg_dump` (18). Add your address as a trusted source for the task, and remove it after. Unset every `PG*` variable in your shell first: libpq reads them, so the drill refuses to run while one is set.
- The throwaway cluster's CA certificate, for `sslmode=verify-full`. The drill moves decrypted personal data, so it refuses a target off your machine without `sslmode=verify-full` and `sslrootcert`. Get it with `doctl databases get-ca <throwaway-cluster-id> -o json | jq -r .certificate | base64 --decode > ca.pem` (or the cluster's Overview page, Download CA certificate). doctl's own help gives this form., and check that the file starts with `-----BEGIN CERTIFICATE-----`.
- A checkout of this repository at the commit production runs, with `uv sync` done, for `check_restore`.
- For the off-platform copy: the age identity (the private key, `open-backup-identity.txt`), which the owner keeps offline on two USB sticks, never in either DigitalOcean team, and read access to the backup bucket. A copy made before the key was last replaced needs the old private key's file (`open-backup-identity-old-<date>.txt` on a stick, [Off-platform backup setup](offsite-backup-setup.md), "Replacing the key"). If the DigitalOcean login itself is lost or locked, the copies are out of reach too, since the same login holds the backup team (accepted, ADR 0089).
- The `FIELD_ENCRYPTION_KEYS` in use when the backup was taken (ADR 0046). Encrypted fields stay encrypted in every backup, and without those keys a restore cannot read them. So after a key rotation, keep each retired key offline, never in either DigitalOcean team, until the last backup that needs it has expired, 30 days after the key left `FIELD_ENCRYPTION_KEYS`, then destroy it (ADR 0089).

## Production guards

`scripts/restore_drill.py` refuses, for both `restore` and `check`, a target that looks like production. Its message never holds the URL or the password. Before it connects, it refuses:

- a URL that names more than one host (a comma in the host): libpq would try each;
- a host whose first label (less a leading `private-`) is, or starts with, a `cluster_name` in `.do/production.yaml` followed by `-`. When that file exists but cannot be read or names no `cluster_name`, the drill stops and names the file;
- a host with a label part `production` or `prod` (the host split on `.`, `-`, and `_`);
- port 25061, DigitalOcean's connection pool. Connect to the database directly, on port 25060, or locally.

Then, in the read-only connection that counts the target's tables, it refuses a target with any other session from `open_app` or `open_backup`, the app's and the backup job's users: "the target has sessions from the app or the backup job: it looks like production". A throwaway cluster has no such session once its trusted sources hold only your address. So name a throwaway `open-restore-<yyyymmdd>`, never with `prod` in it, and connect on port 25060. A real recovery's replacement cluster also takes a new name without `prod`; if section 4, step 3, points the spec at it by `cluster_name`, see [Off-platform backup setup](offsite-backup-setup.md), "When production's cluster changes".

If the drill refuses a fork for sessions from `open_app`, the pool the fork kept may hold server connections. Delete the fork's pool, `doctl databases pool delete <new-cluster-id> open-pool`, and run the drill again. Never do this on production's cluster. Once the app connects to a restored cluster, the drill refuses it, so run the drill's check before section 4.

## 1. Point-in-time recovery or the latest managed backup

List the backups:

```bash
doctl databases backups <pg-cluster-id>
```

Fork the cluster to a new one, at a time inside the last seven days (UTC), or leave out `--restore-from-timestamp` for the latest backup (the flags and the time format are from `doctl databases fork --help`):

```bash
doctl databases fork open-restore-<yyyymmdd> --restore-from-cluster-id <pg-cluster-id> --restore-from-timestamp "2026-12-03 02:00:00 +0000 UTC" --wait -o json | jq -r '.[] | [.id, .name, .size, .region, .status] | join(" ")'
```

The fork takes the source cluster's size and region: the command has no size, region, or tag flag. Its JSON output holds the `doadmin` connection string with its password, so filter it as above, and do not add `--format`, which `fork` refuses.

DigitalOcean does not document what a fork keeps. The 2026-12-07 drill found that it keeps the users (`doadmin`, `open`, `open_app`), the pool (`open-pool`), and the trusted sources, so the new cluster trusts the production app. Still check each with `doctl databases user list`, `doctl databases pool list`, and `doctl databases firewalls list` on the new cluster, and recreate what is missing as `docs/runbooks/data-store-access.md` describes.

For a drill, replace the trusted sources at once so that only your own address remains, and the production app cannot reach the throwaway cluster:

```bash
doctl databases firewalls replace <new-cluster-id> --rule ip_addr:<your address>
```

For a real restore, keep the app's rule (section 4). Tagging the cluster (`doctl compute tag apply`) needs a token with the tag scope; without it, the name alone marks the cluster.

Then check it, from the checkout, with the new cluster's connection string as `open`, its `sslmode` changed to `verify-full` and its CA certificate added (see What a restore needs):

```bash
RESTORE_DATABASE_URL='postgresql://open:<password>@<new cluster host>:25060/open?sslmode=verify-full&sslrootcert=<path to ca.pem>' uv run python scripts/restore_drill.py check --nonempty accounts_user --nonempty audit_auditevent
```

Drop a `--nonempty` for a table that is empty in production too: before the first players, `accounts_user` and `audit_auditevent` may have no rows, and the check would fail.

## 2. The off-platform copy

Download a copy from the backup bucket with any S3 client, for example `s3cmd get s3://<backup-bucket>/open/2026/12/03/open-20261203T031700Z.dump.age`, using a key for the backup bucket. Keep it in a directory only you can read (`umask 077`). It stays encrypted on disk.

Create a new, empty cluster (a size that fits the dump), or a new database on a throwaway cluster, and add your address as its trusted source. Then restore and check:

```bash
RESTORE_DATABASE_URL='postgresql://<owner>:<password>@<throwaway host>:25060/<empty database>?sslmode=verify-full&sslrootcert=<path to ca.pem>' uv run python scripts/restore_drill.py restore --identity <age identity file> --nonempty accounts_user --nonempty audit_auditevent open-20261203T031700Z.dump.age
```

The script refuses a database that already has a table in schema `public`, and a target that looks like production (Production guards, above). It pipes `age --decrypt` into `pg_restore --no-owner --no-privileges --exit-on-error --single-transaction`, so the plain dump never touches disk, then runs `manage.py check_restore` against the database. It prints how long the restore, the check, and the whole run took. A loopback target (`localhost`, `127.0.0.1`) may leave out `sslmode`.

`--no-owner` makes the restoring user own every table, and `--no-privileges` restores no grants. To serve from this database, make `open` the restoring user (or `ALTER DATABASE <name> OWNER TO open` and reassign the tables), then create `open_app` and run its grants file, and, only when the off-platform copy is on, create `open_backup` and run the backup grants file, as `docs/runbooks/data-store-access.md`, section 3, describes.

## 3. What `check_restore` checks

`uv run python manage.py check_restore` reads the database `DATABASE_URL` names (the drill script sets it to `RESTORE_DATABASE_URL` and turns pooled mode off). It fails, naming every failed check, unless:

- **migrations**: every migration in the code is applied, and the database records none the code lacks. Check out the commit the backup was taken under if this fails for a newer migration.
- **tables**: every model's table exists, many-to-many tables included.
- **audit triggers**: `audit_auditevent_no_update_delete` and `audit_auditevent_no_truncate` exist on `audit_auditevent`, are enabled, and call `audit_auditevent_append_only` (ADR 0007).
- **nonempty TABLE**: each table named with `--nonempty` has a row.

It prints each table's row count, never a row. Compare the counts with production's, to see that nothing is missing: run `uv run python manage.py check_restore` itself with `DATABASE_URL` set to production's direct connection string as `open` (port 25060, not the pool). The drill script refuses production, so it cannot do this step.

`check_restore` does not decrypt anything, so it cannot tell whether the encrypted fields can be read. To check that, run `reencrypt_fields` against the restored database with the keys of the backup's time (ADR 0046). It decrypts every encrypted value and writes it back with the newest key, which is fine on a throwaway database, and it stops, naming the model and row id, at a value no key decrypts:

```bash
DATABASE_URL='<the same URL as RESTORE_DATABASE_URL>' DIRECT_DATABASE_URL= DATABASE_POOLED= FIELD_ENCRYPTION_KEYS='<the keys of the backup's time, newest first>' uv run python manage.py reencrypt_fields
```

Expect it to finish and print counts. Run it only against a throwaway database, never production.

## 4. Point the app at a restored cluster

Only when production's own cluster is lost or wrong. This changes production: do it with a second maintainer.

1. Stop writes: scale `web`, `worker`, and `beat` to zero in the live spec (docs/deployment.md, "Releases and deploys", says how to change the live spec).
2. On the restored cluster: make `open` own the database and tables, recreate `open_app` and the pool `open-pool` for it, run the app user's grants file, and set the trusted sources (`docs/runbooks/data-store-access.md`, sections 1, 3, and 4). Only when the off-platform copy is on, also recreate `open_backup` and run the backup grants file.
3. In the live spec, point the `pg` database component at the restored cluster (its `cluster_name`), or set the `migrate` job's `DIRECT_DATABASE_URL` to its own connection string. Either way, set the secret `DATABASE_URL` to the restored cluster's pool connection string: it is not bound, so it still names the old pool. Keep `FIELD_ENCRYPTION_KEYS` the keys the backup was taken with. If you changed `cluster_name`, follow [Off-platform backup setup](offsite-backup-setup.md), "When production's cluster changes", for the repository's copy.
4. Only when the MCP server ever had a secret, and before anything serves from the restored database: a backup can bring a revoked secret back, or miss the newest. Add your address to the restored cluster's trusted sources. From a checkout of the release you will deploy, run `mcp_server_secret rotate --no-overlap` with the restored cluster's direct connection string as `open`:

   ```bash
   DATABASE_URL='<the restored cluster, as open, port 25060>' DIRECT_DATABASE_URL= DATABASE_POOLED= uv run python manage.py mcp_server_secret rotate --no-overlap
   ```

   It ends every older secret, and every token made with them. Keep the new one for after the deploy. If it says that a table does not exist, the backup is older than the secrets: none can come back, so run `rotate` after the deploy instead. Then remove your address.
5. Deploy. `migrate` applies any migration newer than the backup. Check `/api/v1/health/ready` and the Operations page.
6. Run again every Account deletion and every removal of a player under 13 made after the restore point (above). Then give the MCP server its new secret ([runbook](../runbook.md#the-mcp-servers-exchange-fails)).
7. Recreate the three Postgres Insights alert rules (CPU, memory, and disk above 80%) for the restored cluster: the old rules are scoped to the old cluster's id and do not cover the new one ([runbook](../runbook.md#5-alerts), Alerts). If its disk has another size, change `OPERATIONS_POSTGRES_DISK_GIB` too.
8. Only when the off-platform copy is on: on the backup Droplet, update `BACKUP_DATABASE_URL` in `/etc/open-backup/backup.env` to the restored cluster, and replace `/etc/open-backup/ca.pem` with the restored cluster's CA certificate (both stay root-only, mode 600). In production's team, not the backup team, add the Droplet's `ip_addr` rule to the restored cluster's trusted sources. Then check the next scheduled backup's heartbeat.
9. Delete the old cluster only once the restored one has served for a while, and never before the next off-platform copy exists.

## 5. The drill

Run the point-in-time recovery drill before the first players (#68, after #62). Run the off-platform drill once the copy is on: right after its first run ([Off-platform backup setup](offsite-backup-setup.md), step 11). The drill refuses a target that looks like production (Production guards, above): if it refuses a throwaway, check its name, its port, and its trusted sources, and never work around it. Then run both every three months, after a Postgres major upgrade, and after any change to the backup job or its grants. There is no staging environment, so each drill restores production's backup into a throwaway cluster and deletes it after.

1. Point-in-time recovery: section 1, to a time an hour ago, then `restore_drill.py check`.
2. The off-platform copy: section 2, with the newest copy, then the check.
3. On one of the two restored databases, run `reencrypt_fields` with the keys of the backup's time (section 3), and expect it to finish.
4. Delete each throwaway cluster, remove your trusted source, and delete the downloaded file.
5. Record on #67, as a comment: the date, which drill, the backup's date, the cluster size, the times the script printed, and whether every check passed. Record no data, no counts that could identify a player, and no connection string. Add a row to the matching recovery-times table below: point-in-time recovery or off-platform.

Recovery times measured:

| Date | Drill | Backup | Cluster size | Fork | Check |
| --- | --- | --- | --- | --- | --- |
| 2026-12-07 | Point-in-time recovery, one hour back | 2026-12-07 02:40 UTC | `db-s-1vcpu-1gb`, about 50 MB | 465 s | 5.1 s |

Off-platform drills, with the times `restore_drill.py restore` prints:

| Date | Backup | Cluster size | Decrypt and restore | Check | Total |
| --- | --- | --- | --- | --- | --- |

Run the check from a checkout of the commit production runs (its release tag), not main: main may hold migrations production has not applied yet, and the migrations check would fail.
