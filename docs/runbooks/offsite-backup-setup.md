# Off-platform backup setup

How to turn on the off-platform backup, from nothing to a daily encrypted copy and a first restore drill (issue #67, ADR 0089). Start before the pilot opens, or as soon as the first real player signs up if that comes first.

Do the steps in order. Each ends with a "Check:" line: do not go on until it passes. None of these steps has been run against a real account yet, so a step that does not match what DigitalOcean or Healthchecks.io shows is a finding: note it on #67 and fix this runbook.

Never paste a password, a key, a connection string, an address, or an id into an issue, a pull request, or a chat. This runbook holds none, and the commands below use placeholders in angle brackets. Each command is one line.

## What it costs

| Resource | Where | Per month |
| --- | --- | --- |
| Backup team | DigitalOcean, under the login that holds production's team | $0.00 |
| Spaces bucket | backup team, subscription with 250 GiB included | $5.00 |
| age key pair | offline, on two USB sticks the owners keep | $0.00 |
| Droplet `s-1vcpu-512mb-10gb` | backup team | $4.00 |
| Cloud firewall | backup team | $0.00 |
| `open_backup` user and its trusted source | production's Postgres | $0.00 |
| Cron monitor | Healthchecks.io, free plan (20 checks) | $0.00 |
| Total | | $9.00 |

With production's app at about $45 a month, all hosting comes to about $54 a month. Prices are from docs/deployment.md, "Monthly cost". The backup does not use Sentry for its monitor: production's `worker-heartbeat` takes the one cron monitor in Sentry's free plan (ADR 0169). The throwaway cluster for the drill (step 11) is billed by the hour while it exists, a few cents for a drill of a few hours; delete it when the drill is done.

## 1. The backup team

Create a second DigitalOcean team for backups, under the login you already use:

1. In the control panel, open the profile menu and choose to create a team.
2. Name it, for example `OPEN backups`, and give a contact email the maintainers read.
3. Turn on "Require a secure sign-in method".
4. If it asks for a payment method, add one. It may use the one you already have.
5. Invite no one, except a person who also runs backups.

Production's tokens, and anything that runs in production's team, never get a place in this team.

What this protects against: someone who gets a token or a credential of production's team cannot delete the copies. What it does not (accepted for now): whoever takes over your DigitalOcean login reaches both teams, production and the copies, and if that login is lost or locked, both are out of reach. So protect the login itself with two-factor authentication. [ADR 0089](../adr/0089-off-platform-backups-pull-model.md) records the choice, which is looked at again when real players arrive.

Check: the profile menu lists both teams. Switch to the backup team: it has no app and no database.

Then check that a token reaches only its own team, which DigitalOcean's page on teams does not say. In the backup team, make a personal access token with read access only and a short expiry, and give it to `doctl` when this asks for it:

```bash
doctl auth init --context open-backup
```

Check: this prints nothing, so the backup team's token sees none of production's apps or databases:

```bash
doctl --context open-backup apps list --no-header && doctl --context open-backup databases list --no-header
```

Then delete the token in the control panel, and remove it from `doctl`:

```bash
doctl auth remove --context open-backup
```

Check: `doctl auth list` no longer shows `open-backup`. Step 4 checks the other direction.

## 2. The bucket and its key

In the backup team, create a Spaces bucket in one region. Make it private (file listing restricted). Add a lifecycle rule that expires every object 29 days after it was written:

```bash
s3cmd expire --expiry-days=29 --expiry-prefix= s3://<backup-bucket>
```

ADR 0009 allows 30 days, and the rule is set one day short. Leave versioning off: Spaces documents no expiry of old versions. Create a per-bucket access key with Read/Write/Delete on this bucket only (DigitalOcean shows no write-only level). Keep its secret only for step 8.

Check: `s3cmd getlifecycle s3://<backup-bucket>` shows one rule of 29 days, the bucket's settings show versioning off, and the key's page names this bucket only.

Check again a month after the first run (step 10): the oldest copy in the bucket is 29 or 30 days old. It is the only check of how soon Spaces deletes an expired object, and ADR 0009 allows 30 days. Record the result on #67.

## 3. The age key pair

Each copy is encrypted to a public key and can only be read with its private key. The key is a post-quantum one, so a copy stolen today stays unreadable even if quantum computers later break today's usual keys. The backup refuses the older kind.

**The private key lives on two USB sticks, in two places you control, and nowhere else. It never goes on the Droplet, in the repository, in an issue or a chat, on a cloud drive, or in either DigitalOcean team. Whoever holds a stick can read every copy. If both sticks are lost, no copy can ever be restored.** The public key is not secret.

Do steps 3a to 3e in one sitting, on a Linux machine you control, with an encrypted disk. Never use a Droplet. You need two USB sticks. If the backup already has a key, start with "Replacing the key" below. Each command can be run again: it does its work, or it refuses and loses nothing.

### 3a. Install age

You need age 1.3.0 or later: older ones cannot make or use this kind of key, and the packages of Debian and Ubuntu may be older. This installs 1.4.0 on Linux on an Intel or AMD processor. For another machine, take the file from [age's release page](https://github.com/FiloSottile/age/releases).

```bash
d="$(mktemp -d)" && cd "$d" && curl -fsSLO https://github.com/FiloSottile/age/releases/download/v1.4.0/age-v1.4.0-linux-amd64.tar.gz && echo "63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd  age-v1.4.0-linux-amd64.tar.gz" | sha256sum -c - && tar -xzf age-v1.4.0-linux-amd64.tar.gz && sudo install -m 755 age/age age/age-keygen /usr/local/bin/ && cd && rm -r "$d"
```

Check: this prints `v1.4.0` twice. If it prints an older version, open a new terminal and try again.

```bash
age --version && age-keygen --version
```

### 3b. Make the key pair

The key is made in `/dev/shm`, which is memory, not a file on the disk. A computer that is low on memory can still move it to swap, so the encrypted disk must include the swap. Do not log out or restart before step 3e: a restart deletes the key, and logging out usually does. Step 3e is what removes it for sure. If the key is gone before both sticks pass their check, start again here.

```bash
mkdir -p -m 700 /dev/shm/open-backup-key && age-keygen -pq -o /dev/shm/open-backup-key/identity.txt
```

It prints the public key, which is very long (1,959 characters). It does not print the private key. Never open `identity.txt` or print it.

If it says that the file exists, a key from an earlier try is still there, and nothing was changed. Go on with that key from the check below. To start over with a new key instead, delete it first. **This deletes the key for good: do it only if the backup does not use that key, or if both sticks printed `same key` for it in step 3d.**

```bash
rm -rf /dev/shm/open-backup-key
```

Check: this prints `age1pq1`, then `1960` (the key and the end of its line):

```bash
age-keygen -y /dev/shm/open-backup-key/identity.txt | cut -c 1-7 && age-keygen -y /dev/shm/open-backup-key/identity.txt | wc -c
```

### 3c. Save the public key

Save it in a file, so that no one has to copy it by hand. Step 8 uses this file.

```bash
age-keygen -y /dev/shm/open-backup-key/identity.txt > ~/open-backup-recipient.txt.new && mv ~/open-backup-recipient.txt.new ~/open-backup-recipient.txt
```

Check: this encrypts a made-up line to the public key, decrypts it with the private key, and prints `made-up text`:

```bash
echo "made-up text" | age -R ~/open-backup-recipient.txt | age --decrypt -i /dev/shm/open-backup-key/identity.txt
```

### 3d. Copy the private key to two USB sticks

Do this once for each stick. Plug it in and put its name in place of `<usb-name>`. The path is the one Ubuntu and Debian desktops use; if yours differs, use the one your file manager shows.

```bash
if [ -e "/media/$USER/<usb-name>/open-backup-identity.txt" ]; then echo "NOT COPIED: this stick already holds a key"; else cp /dev/shm/open-backup-key/identity.txt "/media/$USER/<usb-name>/open-backup-identity.txt" && sync && echo "copied"; fi
```

It prints `copied`. If it prints `NOT COPIED`, the key on the stick was left alone. If the backup uses that key, go to "Replacing the key" below. If it is from a first try that you did not finish, delete it with the `rm` command below, and copy again.

Eject the stick, unplug it, and plug it in again, so that the check reads the stick itself.

Check, for each stick: this prints `same key`:

```bash
age-keygen -y "/media/$USER/<usb-name>/open-backup-identity.txt" | cmp - ~/open-backup-recipient.txt && echo "same key"
```

If the stick said `copied` and this prints anything else, the copy is bad. Delete it, then copy again or use another stick:

```bash
rm -i "/media/$USER/<usb-name>/open-backup-identity.txt"
```

It asks first. **Answer `y` only for a bad copy you just made, or a key from a first try that no backup ever used.**

### 3e. Delete the working copy

Only after both sticks printed `same key`:

```bash
rm -r /dev/shm/open-backup-key
```

Check: this says there is no such file or directory:

```bash
ls /dev/shm/open-backup-key
```

Then take the sticks to their two places.

## 4. The Droplet and its firewall

In the backup team, create a Droplet: Basic, `s-1vcpu-512mb-10gb`, image `debian-13-x64`, with an SSH key and no password. Put a DigitalOcean cloud firewall in front of it with no inbound rule at all. Outbound stays open: the job reaches Postgres, Spaces, and Healthchecks.io, and the setup reaches Debian's archive, GitHub, and Docker Hub.

For a task that needs a shell, add one inbound SSH rule from your own current address only. Add it now for steps 5 to 11, and remove it in step 12. The Droplet Console connects from DigitalOcean's own addresses, not yours, so this rule may not let it in (unchecked): use SSH. The Recovery Console works without the rule, but needs a root password login, and the Droplet has none: using it means resetting the root password from the control panel first, which restarts the Droplet. Keep it for recovery, and lock the root password again after (`passwd -l root`).

Check: the firewall lists the Droplet, and its only inbound rule is SSH from your address. Then, with the `doctl` login you use for production, `doctl compute droplet list` does not show this Droplet: production's token does not reach the backup team. If it does show it, stop and note it on #67.

## 5. Run setup.sh

Log in as root and run, from a checkout of this public repository:

```bash
apt-get update && apt-get install -y git && git clone https://github.com/openpickleball/backend.git /opt/open-backend && sh /opt/open-backend/backup/droplet/setup.sh
```

It installs docker, AppArmor, daily security updates with a reboot at 06:00 UTC, `ufw` (SSH only), key-only SSH, and a journal kept 30 days at most. It builds the image `open-backup:current` and turns on the timer. It writes no setting and no secret.

Check: `systemctl list-timers open-backup.timer` shows the next run at 03:17 UTC, and `docker image ls open-backup` shows `current`.

## 6. The backup user on production's Postgres

In production's team, on production's Postgres cluster, follow [Data store access](data-store-access.md), section 3, "Then set up the backup user":

1. Create `open_backup` with `doctl`. Keep its password only for step 8.
2. As `doadmin`, set its role settings: `default_transaction_read_only` on and a connection limit of 2.
3. As `open`, run `docs/runbooks/backup-user-grants.sql`.

Then add the Droplet's public IPv4 address to Postgres's trusted sources as one `ip_addr` rule ([Data store access](data-store-access.md), section 1). Valkey's trusted sources do not change.

Check: every query in [Data store access](data-store-access.md), section 4, gives the expected result for `open_backup`, and `doctl databases firewalls list <pg-cluster-id>` shows the app's rule and the Droplet's `ip_addr` rule.

## 7. The cron monitor

[Healthchecks.io](https://healthchecks.io) watches that the backup runs. The job calls one URL after a good run and another after a failed one. When the failed one is called, or no call comes in time, Healthchecks.io sends an email. Nothing else alerts on a failed run.

1. Create a free account with an address the maintainers read, and add a check named `open-backup`.
2. Set its schedule to Cron, `17 3 * * *`, time zone UTC, with a grace time of 3 hours. The Droplet stops a run that takes more than 2 hours.
3. Turn on its email notification to the maintainers.
4. Note its ping URL for step 8: `https://hc-ping.com/<uuid>`. That is the success URL. The failure URL is the same with `/fail` at the end. Whoever has the URL can make a failed backup look fine, so never post it.

Check, in this order:

1. Open the success URL in a browser: the check turns to up.
2. Open the failure URL: the check turns to down, and the email arrives.
3. Open the success URL again. Set the schedule to a time a few minutes from now, in UTC, and the grace time to 1 minute, and wait: the check turns to down with no call at all, and the email arrives.
4. Set the schedule back to `17 3 * * *`, UTC, and the grace time back to 3 hours. Then pause the check, so that it does not alert before the first run. The first call from the job (step 10) starts it again.

## 8. The settings files

On the Droplet, make the settings file from its example, readable by root only. If the file is already there, this leaves it alone and says so:

```bash
if [ -e /etc/open-backup/backup.env ]; then echo "KEPT: backup.env is already there"; else install -m 600 -o root -g root /opt/open-backend/backup/droplet/backup.env.example /etc/open-backup/backup.env; fi
```

From your own machine, copy the public key file of step 3c to the Droplet. Copy only this file, never the private key:

```bash
scp ~/open-backup-recipient.txt root@<droplet-ip>:/root/open-backup-recipient.txt
```

If you no longer have `~/open-backup-recipient.txt`, or are not sure of it, make it from a stick first, never from the Droplet:

```bash
age-keygen -y "/media/$USER/<usb-name>/open-backup-identity.txt" > ~/open-backup-recipient.txt.new && mv ~/open-backup-recipient.txt.new ~/open-backup-recipient.txt
```

On the Droplet, put the key on its line. It prints `key set`. If it does not, the key is not in the file. Run the `scp` command again, and check that the file has a line that starts with `BACKUP_AGE_RECIPIENT=`. If that line is missing, add it in an editor, then run this again.

```bash
key="$(grep "^age1pq1" /root/open-backup-recipient.txt)" && sed -i "s|^BACKUP_AGE_RECIPIENT=.*|BACKUP_AGE_RECIPIENT=$key|" /etc/open-backup/backup.env && grep -qxF "BACKUP_AGE_RECIPIENT=$key" /etc/open-backup/backup.env && echo "key set"
```

Then open `/etc/open-backup/backup.env` in an editor on the Droplet and fill in every other value. Type them there, never on a command line, so none lands in the shell history. `BACKUP_DATABASE_URL` connects as `open_backup` straight to the database on port 25060, never through the pool. The two `BACKUP_HEARTBEAT` lines take the URLs of step 7. One `NAME=value` per line, with no quotes: docker keeps quotes as part of the value.

Put production's cluster CA certificate (PEM, from the cluster's Overview page, Download CA certificate) in `/etc/open-backup/ca.pem`. Make both files root-only:

```bash
chown root:root /etc/open-backup/backup.env /etc/open-backup/ca.pem && chmod 600 /etc/open-backup/backup.env /etc/open-backup/ca.pem
```

Check: `ls -l /etc/open-backup` shows both files owned by root with mode `-rw-------`, and `head -c 27 /etc/open-backup/ca.pem` prints `-----BEGIN CERTIFICATE-----`.

Check the key too, after the editor is closed. On the Droplet:

```bash
sed -n 's/^BACKUP_AGE_RECIPIENT=//p' /etc/open-backup/backup.env | sha256sum
```

On your own machine:

```bash
sha256sum < ~/open-backup-recipient.txt
```

Both print the same line. If they differ, run the `scp` and `sed` commands again.

## 9. Check the settings

```bash
open-backup-run --check
```

It reads the same settings as a backup run and refuses a missing or bad one by name, an age key of the older kind included. Then it connects as `open_backup` the way `pg_dump` will, with `sslmode=verify-full` against `ca.pem`, and asks whether the session is read-only. It dumps nothing, uploads nothing, and sends no check-in, so it never marks the monitor ok and never alerts. Do not run it while a backup runs: both use the container name `open-backup`, so docker refuses the second. Do not run it near 03:17 UTC either: the timer's run first removes any container named `open-backup`, which ends a check in progress.

Check: it prints `check ok: settings` and `check ok: the backup user's session is read-only`, and `echo $?` prints `0`. On a failure, the script's own `check failed` line names the step or the setting, never a value. psql's own error, printed above it, can name the database's host, its IP address, the port, and the user: use it to find the cause, but never paste it into an issue; summarize it instead. Fix the cause and run the check again.

## 10. The first run, by hand

```bash
systemctl start open-backup.service && journalctl -u open-backup.service -n 20 --no-pager
```

This also shows what DigitalOcean's documentation leaves open: that the Droplet's traffic leaves from its public address, that the trusted source accepts it, and that the upload works. It is the first test of Spaces with the job's path-style requests, its `x-amz-acl: private` header, and its single PUT. The run uploads one small dump, so it does not show that Spaces takes a single PUT near the job's 5 GiB limit: that stays unchecked until a dump grows near it.

Check: the journal shows `uploaded open/...`, `s3cmd ls -r s3://<backup-bucket>/open/` shows one `.dump.age` object, and the check on Healthchecks.io is up, with a call at the time of the run.

## 11. The first restore drill

Follow [Restore](restore.md), section 2, with the copy from step 10, on a machine of yours, not the Droplet. Restore into a new, empty cluster named `open-restore-<yyyymmdd>`, with only your address in its trusted sources, using `scripts/restore_drill.py restore`. Then do section 5, steps 3 and 4, and delete the throwaway cluster and the downloaded file.

The drill refuses a target that looks like production, before it restores or checks anything: a host named after a cluster in `.do/production.yaml`, a host with a label part `production` or `prod` (split on `.`, `-`, and `_`), the connection pool's port 25061, and a database with sessions from `open_app` or `open_backup`, among others (a URL with more than one host, and a production spec that cannot be read or names no cluster; [Restore](restore.md), "Production guards", lists them all). So never put `prod` in the throwaway's name.

Check: the drill exits 0 and prints the restore, check, and total times, and the throwaway cluster no longer exists.

## 12. Record it and close SSH

Record on #67, as a comment: the date, that this was the first off-platform drill, the backup's date, the cluster size, the times the drill printed, and whether every check passed. Add a row to the off-platform drills table in [Restore](restore.md), section 5, with the decrypt and restore, check, and total times. Record no data, no counts that could identify a player, and no connection string. Then remove the inbound SSH rule from the Droplet's cloud firewall.

Check: the comment is on #67, and the cloud firewall has no inbound rule.

## Turning the backup off

To stop the copy, or to roll it back:

1. On the Droplet: `systemctl disable --now open-backup.timer`. If a run is in progress (`systemctl is-active open-backup.service` prints `active`), wait for it to end, or stop it with `systemctl stop open-backup.service`, before the revokes below.
2. In production's team: remove the Droplet's `ip_addr` rule from Postgres's trusted sources (`doctl databases firewalls remove <pg-cluster-id> --uuid <rule-uuid>`).
3. Remove the backup user's grants, or the user cannot be deleted while it holds them. Run the revokes in database `open` itself, not `defaultdb`, as `open`, from a machine in the trusted sources, the way [Data store access](data-store-access.md), section 3, runs the grants files:

   ```bash
   psql "<the database's own connection string, as open>" -v ON_ERROR_STOP=1
   ```

   Then, at the prompt:

   ```sql
   REVOKE ALL ON ALL TABLES IN SCHEMA public FROM open_backup;
   REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM open_backup;
   ALTER DEFAULT PRIVILEGES FOR ROLE open IN SCHEMA public REVOKE ALL ON TABLES FROM open_backup;
   ALTER DEFAULT PRIVILEGES FOR ROLE open IN SCHEMA public REVOKE ALL ON SEQUENCES FROM open_backup;
   REVOKE USAGE ON SCHEMA public FROM open_backup;
   REVOKE CONNECT ON DATABASE open FROM open_backup;
   ```

   Then delete the user: `doctl databases user delete <pg-cluster-id> open_backup`. Whether doctl's delete needs more than these revokes is unchecked: if it fails, note why on #67.
4. In the backup team: destroy the Droplet. Its address is released for good.
5. On Healthchecks.io: pause the check, or it alerts on the next missed run.

The bucket keeps the copies already written until the lifecycle rule deletes them, 29 days after each was written. Keep the bucket and the private key until then, so those copies can still be restored. To delete them sooner, delete the objects by hand. Then delete the bucket once it is empty, or at once if no copy needs keeping. Deleting the last bucket may not end the Spaces subscription ($5.00 a month): cancel the Spaces subscription in the backup team's control panel, and check the next invoice.

## When production's cluster changes

When production moves to a new cluster (a restore, a recreation, or a new cluster name), redo for the new cluster:

1. Step 6: `open_backup`, its role settings, its grants, and the Droplet's `ip_addr` rule.
2. Step 8: change `BACKUP_DATABASE_URL` in the `backup.env` that is there, and replace `ca.pem`, both still root-only, mode 600. The age key does not change. Step 8's first command leaves a `backup.env` that is there alone.
3. Step 9: `open-backup-run --check`.
4. Watch for the next scheduled run on Healthchecks.io.

[Restore](restore.md), section 4, step 8, does the same after a restore. If the new cluster has a new `cluster_name`, change it in one pull request in `.do/production.yaml`, in `config/tests/test_app_spec.py`, which pins it, and in every doc that names the old one (`git grep open-production-pg`). The drill reads production's cluster names from `.do/production.yaml` in the checkout it runs in, a checkout of production's release tag ([Restore](restore.md), section 5). So until a release tag carries the change, only the drill's session check stops it at the new cluster.

## Replacing the key

Do this when the private key may have leaked, or when a stick is lost. Old keys are set aside on the sticks, and no command here deletes one from a stick. If you have to start over, start at 1 again.

1. On each old stick you still have, set the old private key aside under a name with the date and time. Step 3d needs the usual name to be free.

   ```bash
   mv -n "/media/$USER/<usb-name>/open-backup-identity.txt" "/media/$USER/<usb-name>/open-backup-identity-old-$(date +%Y%m%d-%H%M%S).txt"
   ```

   Check: this lists the old key under its new name, and no `open-backup-identity.txt`:

   ```bash
   ls -l "/media/$USER/<usb-name>/"
   ```

2. Only after that check, delete any working copy left in memory. If step 3e was missed, the old key is still there, and step 3b would go on with it instead of making a new one.

   ```bash
   rm -rf /dev/shm/open-backup-key
   ```

3. Do step 3 again, from step 3b. Step 3c replaces `~/open-backup-recipient.txt`.

   Check, for each old key file on a stick: this prints `new key`. If it prints `SAME KEY`, the old key would stay in use: stop, and start at 1 again.

   ```bash
   old="$(age-keygen -y "/media/$USER/<usb-name>/<old-key-file>")" && if [ "$old" = "$(cat ~/open-backup-recipient.txt)" ]; then echo "SAME KEY"; else echo "new key"; fi
   ```

4. Open SSH (step 4). In step 8, do the `scp` and `sed` commands and the check of the key. Step 8's first command leaves the filled-in settings file alone, so running it again does no harm.
5. Do steps 9 and 10, then close SSH. Write down the date: from here on, every copy uses the new key.

Keep every `open-backup-identity-old-` file for 30 days after that date. The copies made before it need one of them, and the last of those copies is gone after 29 days. If you replace the key again in that time, the 30 days start again. Then delete those files from each stick. Until then, whoever has an old key can read the copies it encrypted. If a key leaked, also follow [Incident response](../security/incident-response.md).

Check: [Restore](restore.md), section 2, works with the new private key and the copy of step 10.

## Rebuilding the image

Unattended upgrades patch the Droplet, not the image. After any merged change to `backup/Dockerfile` (a Dependabot update, or a new age version), `scripts/offsite_backup.py`, or `backup/droplet/`, open SSH (step 4), then:

```bash
git -C /opt/open-backend pull && sh /opt/open-backend/backup/droplet/setup.sh && open-backup-run --check
```

Close SSH again when it passes.

Dependabot does not watch age's version. Raise it by hand when age's release page lists a security fix, in one pull request: `AGE_VERSION` and both checksums in `backup/Dockerfile`, and the command in step 3a. A test checks that the two agree. Once it is merged, rebuild the image as above.
