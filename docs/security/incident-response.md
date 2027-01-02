# Incident response plan

This plan says what OPEN does when a security problem is reported or found in the hosted service: who decides, what to do first, how players and partners hear about it, and how fast. The organization [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md) says how to report a problem. This plan starts where that policy ends.

Keep it short. In an incident, read it top to bottom and do the steps in order.

## What counts as an incident

Any of these, confirmed or strongly suspected:

- **Personal data exposed.** Anyone saw, copied, or could reach personal data they should not have: an Account's email, a Player's first and last name, birth year and month, gender division, or city and region, a data export, or anything else listed in `docs/privacy/personal-data-inventory.md`.
- **Unauthorized rating or match changes.** A match was recorded, confirmed, disputed, corrected, or voided by someone without the right to do it, or a rating changed through any path other than the ledger and a replay. This includes bypasses of score confirmation, organizer verification, duplicate detection, or identity linking.
- **Leaked credentials or tokens.** A secret left its store: `DJANGO_SECRET_KEY`, a `FIELD_ENCRYPTION_KEYS` key, `VAPID_PRIVATE_KEY`, database or Valkey credentials, `RESEND_API_KEY`, a partner client secret, the MCP server's secret, an OAuth access or refresh token, a session token, or a staff Account's password or MFA secret.
- **Service compromise.** Someone ran code, read the database, or changed the deployment without permission, on App Platform, in GitHub, or in a dependency.

A bug that could have led to one of these, with no sign that anyone used it, is a vulnerability, not an incident. Fix it through the security policy's private reporting, and use the first steps below only as far as they help.

## Roles

| Role | Who | Backup |
| --- | --- | --- |
| Incident lead: runs the response, assigns the work, keeps the timeline | The interim steward ([governance](https://github.com/openpickleball/.github/blob/main/GOVERNANCE.md)), until the board is seated | Carlo Cirrincione ([@ccirrincione](https://github.com/ccirrincione)), the backup owner ([Backup owner](https://github.com/openpickleball/.github/blob/main/GOVERNANCE.md#backup-owner)) |
| Disclosure decision: what is said, to whom, and when | The interim steward. Once the board is seated, the board, which may delegate it to the lead | The backup lead |

The backup can act only with the access the first steps below need, each with MFA: GitHub organization owner (in place, as the backup owner), App Platform, and the Resend account. Until the backup has all three, a step they can't reach waits for the steward.

If the lead cannot be reached within 4 hours of a confirmed incident, the backup leads. Whoever leads says so in the private incident record (see "Evidence") so there is never doubt about who is in charge.

## First steps

Do these in order. Write down every action, with the time in UTC, as you go.

### 1. Contain

Stop the harm first, even before the cause is clear.

- **Revoke tokens.** End the affected Accounts' sessions and app tokens: setting an Account's password in the admin ends all of its sessions (ADR 0047) and every AI assistant's access to it (ADR 0191), and emails the player that OPEN staff set a new one, unless `is_active` is off or their address is not verified (ADR 0182), and turning off `is_active` makes Django refuse every session it has. To end a partner application's tokens, use the Partner Application admin's "Suspend" or "Revoke" action (below): each ends every token the application holds and blocks new ones. Deleting tokens alone does not stop a partner whose client secret leaked: partners use client credentials, so the secret gets a new token at once.
- **Rotate secrets.** Replace any secret that may have leaked, in the App Platform console:
  - `DJANGO_SECRET_KEY`: it signs emailed verification and reset links, the session auth hash, and the remembered sign-in devices, so rotating it voids pending links, signs everyone out, and sends every returning player a new sign-in email at their next login. Say so in the player notice. It also signs rating card addresses (ADR 0149): with a leaked key, someone can make an address for any application and OPEN Code, which still shows a rating only if that player linked that application. Rotating the key stops every live address until each application's server asks for new ones. Then delete every push subscription with the command under `VAPID_PRIVATE_KEY` below: a subscription is found by a hash keyed with `DJANGO_SECRET_KEY`, so the same browser would otherwise get a second row, and on a shared browser the old Account's pushes would keep reaching it.
  - A `FIELD_ENCRYPTION_KEYS` key: put a new key first, run `manage.py reencrypt_fields`, then remove the leaked key (ADR 0046). Whoever also has a copy of the database can read what the key encrypted, webhook URLs and signing secrets included (ADR 0134), and a new key does not change those. Ask each partner with a webhook endpoint to rotate its signing secret twice, since the first rotation keeps the old secret for `WEBHOOK_SECRET_OVERLAP_HOURS`. Backups taken before the rotation still need it: keep it offline, never in either DigitalOcean team, until they have expired, then destroy it (ADR 0089).
  - `VAPID_PRIVATE_KEY`: a leaked key lets someone push to OPEN's subscribers. Set a newly generated key (see `.env.example`). Every push subscription was made with the old key and no longer works (ADR 0075), so then delete them all with `python manage.py shell -c "from apps.notifications.models import PushSubscription; print(PushSubscription.objects.all().delete()[0])"` in the App Platform console (the `web` component). The app registers each device again when it next opens signed in.
  - Database and Valkey credentials, and `RESEND_API_KEY`.
  - The MCP server's secret (ADR 0189). It is not in the console's settings: OPEN stores its hash in the database. Run `python manage.py mcp_server_secret revoke` on production, then suspend each approved AI assistant, because `revoke` does not end the players' tokens that assistants hold. The [runbook](../runbook.md#the-mcp-servers-exchange-fails) has all steps.
  - The off-platform backup's secrets (ADR 0089), on the backup Droplet in the backup team (`/etc/open-backup/backup.env`, root-only). Replace each one that may have leaked, and make the old one useless: `open_backup`'s password (set a new one on production's cluster, then only in `BACKUP_DATABASE_URL` there); the backup bucket's Spaces key (make a new key, set it as `BACKUP_S3_ACCESS_KEY_ID` and `BACKUP_S3_SECRET_ACCESS_KEY`, then delete the old one); and the Healthchecks.io URLs, since whoever has the success URL can hide a backup that stopped (make a new check, set its URLs as `BACKUP_HEARTBEAT_URL` and `BACKUP_HEARTBEAT_FAIL_URL`, then delete the old check). If the age identity may have leaked, make a new key pair and set the new public key as `BACKUP_AGE_RECIPIENT` ([Off-platform backup setup](../runbooks/offsite-backup-setup.md), "Replacing the key"), and keep the old identity offline until the copies it encrypted have expired: they stay readable to whoever holds it until then.
  - The DigitalOcean login. It holds both production's team and the backup team (ADR 0089), so a stolen login is an incident for both. Secure the login first (a new password, two-factor authentication, every other session ended), then check each team's members, tokens, and Spaces keys, and replace what is left. Whoever had the login could also delete the off-platform copies and get root on the backup Droplet. So the backup team counts as compromised too: do the next step as well.
  - If the backup team itself may be compromised, cut it off from production first: remove the backup Droplet's `ip_addr` rule from Postgres's trusted sources and revoke `open_backup`'s login as `doadmin` (`ALTER ROLE open_backup NOLOGIN;`). Whoever was in that team can get root on the Droplet. There they can read `open_backup`'s password, and with it production's data. They can also put their own public key in `BACKUP_AGE_RECIPIENT`: every later copy would pass all checks, and only they could read it. So do not trust the old Droplet. Save its evidence (step 2), then destroy it. Replace every secret that was on it, and make the old one useless: set a new password for `open_backup` (`docs/runbooks/data-store-access.md`), make a new bucket key and delete the old one, which can still delete copies, and make a new Healthchecks.io check (step 7 of the setup runbook) and delete the old one. Build a new Droplet with steps 4, 5, and 8 of [Off-platform backup setup](../runbooks/offsite-backup-setup.md). Take the public key from a stick (`age-keygen -y`, step 8 there has the command), never from the old Droplet. Allow the new Droplet's address (step 6 there) and let the user log in again (`ALTER ROLE open_backup LOGIN;`). Then do steps 9 to 11. Only the restore drill shows that the owner can read the new copies.
- **Disable affected applications or webhooks.** A partner client secret is stored hashed in the database, and the admin cannot replace a saved one. The owner can: with two-factor authentication and a recent two-factor step, `rotate_partner_client_secret` gives a new secret, and `revoke_previous_partner_client_secret` then ends the old one and every token at once (ADR 0113). For a partner application that is misused or whose secret leaked, a moderator uses the Partner Application admin, with a reason: "Suspend selected" ends every token at once and blocks new ones until a moderator unsuspends it, and "Revoke selected for good" does the same permanently (#29). Each records an Audit Event. Revoking also voids, in the background, the application's trial matches with no Event that still wait for confirmation (#559, ADR 0128). Its other matches stay, and so do its batches and vouches. A suspended application's owner can rotate its secret and revoke the previous one before a moderator unsuspends it. The owner of an Organizer's application can do neither once they are no longer an admin of that Organizer, and the application is suspended when they stop being one (ADR 0185). A revoked application cannot rotate: the partner registers a new one. When `PARTNER_CLIENT_SECRET_OVERLAP_HOURS` is 0 there is no previous secret to revoke, so suspend the application to end its tokens. A suspended or revoked application also gets no webhook events: OPEN writes none for it, and drops the ones that wait at their next try (ADR 0136). If only a webhook signing secret leaked, the application itself rotates it twice, which ends the leaked one at once (`docs/partners/webhooks.md`).
- **Recover an Engine Dataset.** A lost or shared copy of the de-identified matches (`docs/runbooks/engine-dataset.md`) is exposed personal data. Tell the volunteer to delete every copy and to say who else may have one, and make no new copy until the cause is known. The `engine_dataset.export` Audit Event says who a copy was made for and when.
- **Recover an Evaluation Export.** The maintainer's files for the evaluation (`docs/runbooks/evaluation-export.md`) hold OPEN Codes and real dates, and for scoring the estimated ratings players gave at signup, so a lost or shared one identifies players. Account for both copies, the encrypted disk and the offline backup, and make no new export until the cause is known. The `evaluation.export` Audit Event whose `matches_sha256` (or `estimates_sha256`, for `estimates.csv` alone) is the file's says when it was made and how many matches it holds. If the key of the `S-` codes leaked with it, the row ids of the Accounts and applications behind those codes can be worked out: make a new key.
- **Stop bad submissions.** A moderator can void a submission batch, or every match one submitter recorded on or after a given day (UTC), in the match admin (ADR 0032). Organizer verification can be removed in the admin, with a reason.
- **Take the service down** (scale to zero, or roll back the deploy) only if nothing narrower stops the harm. A short outage is better than continued exposure.

### 2. Preserve evidence

Before deleting or rebuilding anything, keep what shows what happened.

- **Audit log (#17).** `audit.AuditEvent` rows are append-only and cannot be changed or deleted. They record admin actions, match and rating changes, MFA changes, and access to personal data. Save the rows for the incident window, with a read-only query on the `audit_auditevent` table or from the admin's audit event list (it has no export action).
- **Error reports (#65).** When `SENTRY_DSN` is set, save the related Sentry events and the `worker-heartbeat` check-ins before its retention removes them. They hold no personal data (docs/deployment.md, "Error monitoring").
- **Sentry logs (#956).** When `SENTRY_ENABLE_LOGS` is on, export the logs of the window from Sentry (Explore, Logs) within 7 days. Later they may no longer be searchable. They are not complete: see the runbook, [Turn on Sentry logs](../runbook.md#turn-on-sentry-logs).
- **Platform logs.** Save App Platform's deploy and runtime logs for the window. Save the runtime logs before any deploy, rollback, or change of a setting: each of them removes the earlier ones. Also save the GitHub organization's audit log if the repository or CI may be involved.
- Keep the incident record private (a GitHub security advisory draft on the affected repository works well). Never copy personal data into it, an issue, a pull request, or a chat. Refer to players by OPEN Code.

### 3. Fix

- Fix the cause on a private branch or in the security advisory's private fork, with review by a second maintainer when one is available.
- Add a test that fails without the fix.
- Deploy, then confirm the containment steps can be undone safely (for example, the partner rotates its client secret, or registers a new application).

## Rating repair

Ratings that changed because of an incident are repaired only through the match ledger, which is append-only:

- Void or correct the bad matches with new records that reference the old ones, through the match workflow or the moderator bulk voids. Never edit or delete a counted match, a rating row, or a rating history row in place, not even from a database shell.
- Each void or correction requests a replay on its own (ADR 0028). The replay rebuilds every rating from the corrected ledger and records its provenance, so the repaired ratings can be reproduced. Check that the Celery `ratings` worker and beat are running, and that a new `ratings.RatingReplay` row appeared after the last void.
- Say which matches were voided, and why, in the incident record, by OPEN Code.

## Notifying players and partners

Notify every player whose personal data was exposed or whose rating changed because of the incident, and every partner whose application, tokens, or players were affected. Send player notices to the Account's login email through OPEN's email outbox. Keep each message plain: what happened, what it means for them, what we did, and what they should do. OPEN keeps no list of who is in an Engine Dataset, so when one is exposed, treat every player in a match that counted at the time of its export as affected.

### Template: players

> Subject: A security problem affected your OPEN account
>
> Hi,
>
> On [date], we found [a short, plain description of what happened]. It affected your OPEN account: [what was exposed or changed, for example "your email address and display name" or "two of your matches were changed without your confirmation"].
>
> What we have done: [for example: closed the problem on [date], ended all sign-in sessions, voided the changed matches and recalculated ratings].
>
> What you should do: [for example: sign in again, check your recent matches, and change your password if you use it on any other site]. [Or: you do not need to do anything.]
>
> We are sorry this happened. If you have questions, reply to this email or write to security@openpb.org.
>
> The OPEN team

### Template: partners

> Subject: OPEN security incident affecting [application name]
>
> Hello,
>
> On [date and time, UTC], we found [a short description]. It affected [your application / players who use your application / data your application received].
>
> Scope: [what data or actions, the time window, and the number of affected players, without naming them].
>
> What we have done: [for example: revoked all access and refresh tokens for your application on [date and time, UTC]].
>
> What you need to do: [for example: rotate your client secret with `rotate_partner_client_secret`, then end the old one and its tokens with `revoke_previous_partner_client_secret`, request new tokens, and tell us if you see unexpected activity].
>
> We will send an update by [date] and a summary when the investigation closes. Your contact for this incident is [name and address].
>
> The OPEN team

## Target timelines

Times run from when a report arrives or a maintainer first notices the problem.

| Step | Target |
| --- | --- |
| Acknowledge a report | Within 5 business days, as the security policy promises. Sooner for anything that looks like a live incident |
| Start containment | Within 24 hours of confirming an incident |
| Notify affected players and partners | Within 72 hours of confirming an incident, even when the investigation is still open, then update as facts change |
| Publish a summary | Within 30 days after the fix is deployed |

The summary is public, in plain language, and names no one: what happened, who was affected (as counts), what we changed so it does not happen again, and credit for the reporter unless they prefer to stay anonymous. Governance publishes security matters in summary only.

## Legal notification duties: open items

These are questions to check with counsel before launch. This plan does not answer them, and nothing here is legal advice.

- [ ] Which data breach notification laws apply to OPEN, given where players live (each US state's breach law, and any non-US players).
- [ ] Whether any law sets a deadline to notify a regulator or players that is shorter than the targets above, and who the regulator is.
- [ ] What counts as notifiable personal data under those laws, compared with the inventory in `docs/privacy/personal-data-inventory.md`.
- [ ] Extra duties for players aged 13 to 17, and for notifying a parent or guardian.
- [ ] Duties owed to partners under the partner terms, once those terms exist.
- [ ] Whether the notification templates above need wording that a law requires.
- [ ] Who in the project signs a regulator notification while there is no legal entity.

## After an incident

- Within two weeks of the fix, hold a short review: what happened, what went well, and what to change. Change this plan if a step was wrong or missing.
- File follow-up work as issues, without details that would help an attacker before the fix is out.

## Tabletop exercise

Before launch, a maintainer reads this plan through against a made-up incident (for example, "a partner's client secret was posted publicly") and records the result, and anything to change, on issue #105.
