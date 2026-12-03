# Restore

How to get production's database back, and how to drill it (issue #67, ADR 0089). There are two kinds of backup:

- **Managed backups and point-in-time recovery**, kept by DigitalOcean in production's own team. DigitalOcean's documentation says backups are taken daily and kept seven days, and that point-in-time recovery reaches any moment in that window. A restore always creates a new cluster. It never writes over the live one.
- **The off-platform copy**, taken daily at 03:17 UTC by the `offsite-backup` job in the separate backup account (`backup/app.yaml`). Each copy is a `pg_dump` custom-format dump, encrypted with age, at `open/YYYY/MM/DD/open-YYYYMMDDTHHMMSSZ.dump.age` in the backup bucket, and is deleted 29 days after it was written. Use it when the managed backups are gone or out of reach (a lost team, a deleted cluster), or for a point older than seven days.

Never restore over the live database. Every restore below goes to a new cluster or a new, empty database, and the drill script refuses a database that already has tables.

Never paste a password, a connection string, the age identity, or any row of data into an issue, a pull request, or a chat. Restored data is production's personal data: keep it in the throwaway cluster, and delete that cluster when the drill or the recovery is done.

## Deleted Accounts

A backup is never restored to bring a deleted Account back (ADR 0048). A restore to a point before an Account deletion brings that Account's personal data back, so after any restore that becomes production, run every deletion made after the restore point again. The audit log of the database that is being replaced lists them (`account.delete` events). A backup taken before a deletion still holds the data until it ages out: seven days for managed backups, 29 days for the off-platform copy (ADR 0009).

## What a restore needs

- A machine in production's trusted sources (`docs/runbooks/data-store-access.md`, section 1), with `doctl`, `psql`, and a `pg_restore` at least as new as the backup image's `pg_dump` (18). Add your address as a trusted source for the task, and remove it after.
- A checkout of this repository at the commit production runs, with `uv sync` done, for `check_restore`.
- For the off-platform copy: the age identity (the private key), which the owner keeps offline, apart from both DigitalOcean accounts, and read access to the backup bucket.
- To serve from the restored database: the `FIELD_ENCRYPTION_KEYS` in use when the backup was taken (ADR 0046). Encrypted fields stay encrypted in every backup.

## 1. Point-in-time recovery or the latest managed backup

List the backups:

```bash
doctl databases backups list <pg-cluster-id>
```

Fork the cluster to a new one, at a time inside the last seven days (UTC), or leave out `--restore-from-timestamp` for the latest backup:

```bash
doctl databases fork open-restore-<yyyymmdd> --restore-from-cluster-id <pg-cluster-id> --restore-from-timestamp "2026-12-03 02:00:00 +0000 UTC" --wait
```

DigitalOcean does not document whether the new cluster keeps the users (`open_app`, `open_backup`), the pool (`open-pool`), and the trusted sources. Check each with `doctl databases user list`, `doctl databases pool list`, and `doctl databases firewalls list` on the new cluster, and recreate what is missing as `docs/runbooks/data-store-access.md` describes. A restored cluster has new passwords only for users it recreates.

Then check it, from the checkout, with the new cluster's connection string as `open`:

```bash
RESTORE_DATABASE_URL='<the new cluster's connection string, as open>' uv run python scripts/restore_drill.py check --nonempty accounts_user --nonempty audit_auditevent
```

## 2. The off-platform copy

Download a copy from the backup bucket with any S3 client, for example `s3cmd get s3://<backup-bucket>/open/2026/12/03/open-20261203T031700Z.dump.age`, using a key for the backup bucket. Keep it in a directory only you can read (`umask 077`). It stays encrypted on disk.

Create a new, empty cluster (a size that fits the dump), or a new database on a throwaway cluster, and add your address as its trusted source. Then restore and check:

```bash
RESTORE_DATABASE_URL='<the empty database's connection string, as its owner>' uv run python scripts/restore_drill.py restore --identity <age identity file> --nonempty accounts_user --nonempty audit_auditevent open-20261203T031700Z.dump.age
```

The script refuses a database that already has a table in schema `public`. It pipes `age --decrypt` into `pg_restore --no-owner --no-privileges --exit-on-error --single-transaction`, so the plain dump never touches disk, then runs `manage.py check_restore` against the database. It prints how long the restore, the check, and the whole run took.

`--no-owner` makes the restoring user own every table, and `--no-privileges` restores no grants. To serve from this database, make `open` the restoring user (or `ALTER DATABASE <name> OWNER TO open` and reassign the tables), then create `open_app` and `open_backup` and run both grants files, as `docs/runbooks/data-store-access.md`, section 3, describes.

## 3. What `check_restore` checks

`uv run python manage.py check_restore` reads the database `DATABASE_URL` names (the drill script sets it to `RESTORE_DATABASE_URL` and turns pooled mode off). It fails, naming every failed check, unless:

- **migrations**: every migration in the code is applied, and the database records none the code lacks. Check out the commit the backup was taken under if this fails for a newer migration.
- **tables**: every model's table exists, many-to-many tables included.
- **audit triggers**: `audit_auditevent_no_update_delete` and `audit_auditevent_no_truncate` exist on `audit_auditevent`, are enabled, and call `audit_auditevent_append_only` (ADR 0007).
- **nonempty TABLE**: each table named with `--nonempty` has a row.

It prints each table's row count, never a row. Compare the counts with the same command run against production as `open`, to see that nothing is missing.

## 4. Point the app at a restored cluster

Only when production's own cluster is lost or wrong. This changes production: do it with a second maintainer.

1. Stop writes: scale `web`, `worker`, and `beat` to zero in the live spec (README, "Releases and deploys", says how to change the live spec).
2. On the restored cluster: make `open` own the database and tables, recreate `open_app`, the pool `open-pool` for it, and `open_backup`, run both grants files, and set the trusted sources (`docs/runbooks/data-store-access.md`, sections 1, 3, and 4).
3. In the live spec, point the `pg` database component at the restored cluster (its `cluster_name`), or set `DATABASE_URL` and `DIRECT_DATABASE_URL` to its pool and its own connection string. Keep `FIELD_ENCRYPTION_KEYS` the keys the backup was taken with.
4. Deploy. `migrate` applies any migration newer than the backup. Check `/api/v1/health/ready` and the Operations page.
5. Run again every Account deletion made after the restore point (above).
6. Update the backup user's URL and the trusted sources in the backup account, and check the next scheduled backup's heartbeat.
7. Delete the old cluster only once the restored one has served for a while, and never before the next off-platform copy exists.

## 5. The drill

Run both drills before the first players (#68), and again every three months, after a Postgres major upgrade, and after any change to the backup job or its grants. There is no staging environment, so each drill restores production's backup into a throwaway cluster and deletes it after.

1. Point-in-time recovery: section 1, to a time an hour ago, then `restore_drill.py check`.
2. The off-platform copy: section 2, with the newest copy, then the check.
3. Delete each throwaway cluster, remove your trusted source, and delete the downloaded file.
4. Record on #67, as a comment: the date, which drill, the backup's date, the cluster size, the times the script printed, and whether every check passed. Record no data, no counts that could identify a player, and no connection string.

Recovery times measured: none yet. The first drill records them here.
