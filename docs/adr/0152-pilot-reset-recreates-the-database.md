# 0152. The pilot reset recreates the database on the same cluster

- Status: Superseded on 2026-12-28 by the owner's decision on #711 to skip the reset
- Date: 2026-12-21

This answered issue #711. **It was never carried out.** On 2026-12-28 the owner decided to skip the reset: "I don't think it is necessary. There are no users or matches logged." On 2026-12-29 the owner read the Matches page of the production admin: 0 matches, of any status. So the statement below that production holds made-up matches from #62 was wrong. Accounts stay, and matches recorded now are permanent, as the pilot notice says (`PILOT.md` in openpickleball/.github).

The rest of this record is kept as history. Its runbook, with the steps, was deleted on 2026-12-29 and stays in git history.

## Context

On 2026-12-19 it was decided that pilot matches become permanent the day the pilot opens, and that everything recorded before that is erased, accounts included. The pilot notice says so in public (openpickleball/.github#69).

Production still holds made-up Accounts, Players, and matches from #62. The Ledger is append-only (hard rule 3), so nothing can delete those matches later, and the first official ratings will be calculated from the whole Ledger (#548). Voiding them is not enough: a voided match stays in the Ledger. So production's database has to be recreated once, after the comment period on openpickleball/.github#63 ends and before the opening date is posted.

Privacy Policy version 25 and Terms version 8 (openpickleball/frontend#785) describe the reset. They promise that backups, server logs, and error reports from before the reset are gone within 30 days after it. Today, the wording says accounts will be erased, which is no longer true for someone who signs up after the reset, so it changes before new players sign up (openpickleball/frontend#778).

Constraints:

- No extra hosting budget. Production costs about $45 a month, and the off-platform backup (#67) adds about $9.
- Managed backups are daily and kept seven days, with point-in-time recovery inside that window (ADR 0089).
- The off-platform backup is not on yet (ADR 0089). It is meant to start right after the reset, so every copy holds only real records.
- The users `open`, `open_app`, and the planned `open_backup`, the pool, the trusted sources, the CA certificate, and the Insights alert rules (docs/runbook.md, "Alerts") are all set up by hand. Users, the pool, and trusted sources belong to the cluster. Grants and default privileges belong to the database.
- A frontend release redeploys the whole app and runs `migrate`, and a backend Deploy run changes the live spec, so both are frozen during the reset.

## Decision

1. Drop and recreate database `open` on the existing cluster `open-production-pg`. Keep the cluster, its users and their passwords, its trusted sources, its CA certificate, the spec's `cluster_name`, and the Insights alert rules. Recreate the pool `open-pool` for `open_app` (it names the dropped database), make `open` the new database's owner, and run `docs/runbooks/app-user-grants.sql` twice, before and after the first `migrate`, as for a new database. Set `DATABASE_URL` again from the recreated pool.
2. Keep writes out by archiving the app: set `maintenance.archive` to true in the live spec, from before the drop until the recreated database passes its checks. Archiving stops every running component and serves an offline page (DigitalOcean's documentation). While it is archived, the owner runs `migrate` as `open` from a checkout of the release tag, the second grants run, the backup user's setup, and `check_restore`. Then the app is restored by setting `archive` to false, and that deployment's `migrate` job finds nothing to apply. The runbook checks on the day that the archive stopped `worker` and `beat`, since that is not checked on this app yet.
3. Keep the promise of ADR 0008 that an OPEN Code is never issued twice: copy the codes and times in `public_ids_issuedcode` out before the drop, and load them into the recreated database before the app is restored. They are not personal data.
4. Clear what sits outside Postgres and points at the old records while nothing runs: every key in Valkey (the cache and the queued tasks share one database), and every object in the profile pictures Space `open-storage`. Keep the Space itself.
5. Rollback, until the first real record, is point-in-time recovery to T0 (the time writes stopped) into a throwaway fork of the cluster, then a dump of database `open` from the fork and a restore into the recreated `open`. After the first real record, the old data never comes back: fix forward.
6. Create `open_backup` during the reset, after `migrate` and the second grants run, with its role settings and `docs/runbooks/backup-user-grants.sql`. Set up the rest of the off-platform backup (`docs/runbooks/offsite-backup-setup.md`) right after the reset, with its first restore drill, before other backlog work (#67, 2026-12-19).

## Consequences

- No cluster setting has to be done again: trusted sources, the CA certificate, `cluster_name` and the test that pins it, the Insights alert rules, and Valkey's settings all stay as they are.
- The managed backups taken before the reset stay on the same cluster and age out within seven days of T0. That is inside the 30 days the policy promises, and it is also the rollback window. The runbook checks, eight days after the drop, that none is left.
- `DATABASE_URL` is set again, since the pool is recreated. That is always safe, whether or not its value changed.
- The app is offline for the reset, the PWA included, for about two hours. Nobody can sign up or send a match during that time.
- Staff Accounts, their two-factor sign-in, their agreements, and Moderator group membership are set up again by hand. Test Partner Applications, Organizers, Clubs, Events, webhook endpoints, sessions, and push subscriptions are gone, and partners register again.
- Between the restoring deployment and the release of the new policy wording, a sign-up sees wording that says accounts will be erased. The opening date is not posted yet, so few people will. The runbook ships the wording release the same day.
- From the reset on, the Ledger is never reset again.

## Alternatives considered

- **A new cluster.** It gives a clean start, but it has a new id: its trusted sources, its three Insights alert rules, the CA certificate on the backup Droplet, and `DATABASE_URL` all have to be set again. A new `cluster_name` changes `.do/production.yaml`, the test that pins it, and every doc that names it. Both clusters are billed while both exist, and what happens to a deleted cluster's backups is not documented, which matters for the 30-day promise. The runbook keeps the extra steps in case the same cluster cannot be used.
- **Scaling `web`, `worker`, and `beat` to zero.** Whether App Platform accepts zero instances for a service is unchecked. [Restore](../runbooks/restore.md), section 4, also scales to zero, and is just as unchecked. The static site would stay up and send sign-ups to an API that does not answer.
- **Maintenance mode alone (`maintenance.enabled`).** DigitalOcean's documentation does not say it stops workers and jobs, so beat and the worker could still write.
- **Keeping the made-up data and voiding it.** The Ledger keeps every voided match, and the first official replay would read it. It also keeps made-up Accounts and Players, which the policy says are erased.
