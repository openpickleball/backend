# 0048. Account deletion: what goes, what stays, and how a Player is shown

- Status: Proposed
- Amended by: [ADR 0051](0051-player-data-export.md) (deletion also deletes the data export and the device grants; requesting or downloading an export is acting)
- Amended by: [ADR 0054](0054-organizer-self-service.md) (deletion also deletes the Organizer Invites to the Account's addresses and those it sent, and blanks the verification statements of an Organizer it renames, and since #372 the request's website, event links, platform name, note, and listing check results too; creating, renaming, inviting to, or requesting verification of an Organizer, and accepting an invite, is acting)
- Amended by: [ADR 0055](0055-club-self-service.md) (deletion also deletes the Club Invites to the Account's addresses and those it sent; creating, changing, or inviting to a Club, accepting a Club invite, and changing a Club's admins or grants is acting)
- Amended by: [ADR 0059](0059-moderator-removal-of-an-under-13-player.md) (`delete_account` takes an `action`, so a moderator's removal of an under-13 player runs the same steps and records `player.underage_remove` instead of `account.delete`)
- Amended by: [ADR 0083](0083-interim-platform-player-links.md) (deletion also deletes the Player's platform player links, under the Player lock, with no event of their own; a member who confirmed a link that still exists keeps a cleared Account row)
- Amended by: [ADR 0070](0070-derive-the-legal-name.md) (no legal name is stored, so deletion clears none: it sets the first and last name to NULL, and the derived legal name is then empty)
- Amended by: [ADR 0064](0064-organizer-and-application-vetting.md) (#29: deletion also clears the security contact address and purpose of each Partner Application the Account owns; a moderator who recorded a platform's first approval keeps a cleared Account row, `PartnerApplication.first_approved_by`)
- Amended by: [ADR 0064](0064-organizer-and-application-vetting.md) (#430: deletion also closes each owned Partner Application's open production access request, and clears its name when it was never approved; an approved application, even one revoked since, keeps its name, read from `approved_at` or `is_sandbox` False, which for an application created since #29 only a completed approval sets, since a new application must start in the sandbox; a row from before #29, when `is_sandbox` was an editable admin checkbox, can be read wrongly either way)
- Amended by: [ADR 0109](0109-rating-percentiles.md) (deletion also deletes the Player's stored rating percentiles, under the Player lock)
- Amended by: [ADR 0116](0116-remembered-link-consent.md) (#76: deletion also deletes the Account's remembered Log in with OPEN consents, `partners.LinkConsent`)
- Amended by: [ADR 0128](0128-approved-apps-submit-matches-directly.md), 2026-12-13 (#559: `confirm_match` of an app's trial match also takes the acting Account `FOR KEY SHARE` first and checks it is active, so that confirmation is refused after a deletion instead of failing at commit; see Locks)
- Amended by: [ADR 0135](0135-webhook-events-outbox.md) (#85: deletion also deletes the Player's webhook rating events, under the Player lock)
- Amended by: [ADR 0136](0136-signed-webhook-delivery.md) (#86: those events are kept until 30 days after the change, sent or not, and deletion deletes them in every state, with the record of each try)
- Date: 2026-11-26
- Amended by: [ADR 0139](0139-deleted-and-inactive-player-labels.md) (#659: a match lists a kept Player as "Deleted player" with no code, no longer as a private player)
- Amended by: [ADR 0145](0145-rating-change-emails.md) (#58: deletion also deletes the Player's Rating Notice, under the Player lock, and sets its rating change email setting back to on)
- Amended by: [ADR 0162](0162-store-what-the-engine-reports-for-each-match.md) (#55: the match updates, `ratings.MatchUpdate`, stay after a deletion, like ratings, rating history, and the engine snapshot)
- Amended by: [ADR 0171](0171-players-report-clubs-and-moderators-act-on-them.md) (#888: deletion also closes and deletes the Club Reports the Account filed, without locking a Club)
- Amended by: [ADR 0172](0172-a-club-has-a-picture.md) (#885: deletion also closes and deletes the Club Picture Reports the Account filed, without locking a Club; a Club picture the Account uploaded stays)
- Amended by: [ADR 0173](0173-players-join-clubs.md) (#884: deletion also deletes the Player's Club memberships, under the Player lock and without locking a Club)
- Amended by: [ADR 0185](0185-suspend-an-application-when-its-owner-stops-being-an-admin.md) (deletion also suspends the applications the Account registered for an Organizer it was an admin of)

## Context

ADR 0009's Retention section says deleting an Account removes all of its personal data at once, except the Player with its OPEN Code, Matches, and Ratings, the Audit Events, and a cleared Account row for an Account that has acted. It left the mechanics to #116, and so did ADR 0002 (how a deleted player's Player is shown, and whether new Matches can still name it), the personal data inventory (the Organizer that is one person, the agreement rows, the submitter and voucher links), and ADR 0023 (a player who entered their birth year and month or gender division wrong deletes the Account and signs up again).

Many links to an Account use `PROTECT`: every Audit Event actor (ADR 0007, so an Account that changed a password, ended a session, used MFA, reported an Organizer, acted in the admin, requested or downloaded a data export, or created, renamed, invited to, requested verification of, or closed an Organizer, or accepted an invite, ADR 0054, or created, changed, or invited to a Club, accepted a Club invite, or changed a Club's admins or grants, ADR 0055), the Player (`Player.account`), Match and Submission Batch submitters, vouches, Organizer verification and application approval. A Player in the Ledger is protected by its Match Participants, confirmations, and ratings.

The maintainer decided five questions on #116:

1. An Organizer whose only member is the deleted Account is that person: its name is replaced with a fixed placeholder, with an Audit Event.
2. No new Match names a Player whose Account is inactive, on any path, the first-party create included.
3. `AgreementAcceptance` rows are deleted.
4. An Account that owns a Partner Application is kept, cleared, so the application (which belongs to an Organizer) survives.
5. Staff and superusers cannot delete themselves through the API: 409.

## Decision

This amends [ADR 0002](0002-player-identity.md) (how a deleted Account's Player is shown, and its open question on naming one), [ADR 0009](0009-personal-data.md) (the mechanics its Retention section left to #116), [ADR 0015](0015-first-party-match-endpoints.md) (an inactive Account's Player can no longer be named), [ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md) (Account deletion keeps stored rating formats), [ADR 0026](0026-legal-agreements-at-signup.md) (acceptance rows are deleted).

### The operation

- `DELETE /api/v1/accounts/me` (`delete_current_account`) deletes the signed-in Account's personal data and answers 204. It needs a reauthentication within allauth's `ACCOUNT_REAUTHENTICATION_TIMEOUT` (`auth/reauthenticate` with the password, or `auth/2fa/reauthenticate` with a code), read from the session behind the request's authentication, so it works for both headless clients. A login alone does not count. Without one it answers 403 `reauthentication_required`. A staff or superuser Account gets 409.
- The work is `apps.accounts.deletion.delete_account()`, in one transaction. It refuses only an Account already deleted (gone, or carrying the placeholder email), so a later staff path can also erase an Account staff had deactivated.
- An Account that must have two-factor authentication (an Organizer member, ADR 0043) and has no method gets 403 `mfa_required` here as on every operation, and sets one up first. The MFA rule is not relaxed for deletion.

### What goes

- Every session of the Account (each `UserSession` row and the Django session it names, the app token's session included), and the request's own session. A session made before user sessions were installed has no row and cannot be found without reading every session; the Account is inactive with an unusable password (or gone), so Django refuses it on its next use, and the session sweep (ADR 0047) deletes it when it expires.
- allauth's `EmailAddress` rows, MFA authenticators, `AgreementAcceptance` rows, OAuth tokens and grants issued to the Account (Log in with OPEN grants, device grants included), the security contact address and purpose of each Partner Application it owns (ADR 0064, #29; the applications stay), its data export (ADR 0051), the Organizer Reports it filed (an open one is first closed with an `organizer_report.close` event, rule `reporter_deleted`), the Organizer Invites and Club Invites to any of its addresses or sent by it (ADR 0054, ADR 0055), queued emails to any of its addresses, and Django admin log entries tied to it: its own, and every entry for its Account, Player, privacy row, address, authenticator, session, agreement, membership, role, or report row.
- Organizer memberships and Club Roles, through `apps.audit.access`, so each removal records an Audit Event. An Organizer whose only member is the Account gets the name "Removed organizer" first, with an `organizer.name_remove` event that names the field only, and its Verification Requests' free text is blanked (ADR 0054): the old statement, and since #372 the website, event links, platform name, note, and listing check results. A shared Organizer keeps its name: it is not that person.
- The Player's personal data. A Player nothing protects (no Match, confirmation, or rating) is deleted with its privacy row. Any other Player stays with its OPEN Code: its display name becomes "Deleted player", its legal name, gender division, and city and region are emptied, its birth year and month become NULL (the encrypted fields store NULL, ADR 0046), and every privacy setting is reset to private. The birth year and month columns allow NULL for this only; every new Player still needs them.
- The Account row, when nothing protects it and it owns no Partner Application. Its cascades are recorded first (`record_cascaded_removals`).

### What stays

- A protected Account row, deactivated, with a placeholder email (`deleted-<random hex>@deleted.invalid`, RFC 2606's reserved domain, so no mail goes to it and no one can verify it), an unusable password, no staff or superuser flag, no groups or permissions, and no last login. `date_joined` stays. The links that point to it stay as they are: Audit Event actors, the kept Player, Match and Submission Batch submitters, vouches, `Organizer.verified_by`, `PartnerApplication.approved_by`, `first_approved_by` (ADR 0064, #29), and `user`.
- The Ledger, unchanged (hard rule 3): Matches with their stored match type and rating format, participants, confirmations, vouches, flags, Submission Batches, and Ratings with their history and the engine snapshot, which names players by OPEN Code. A replay gives every player the same ratings as before the deletion.
- Audit Events (ADR 0007). None holds an identifying value.

### Audit

- One `account.delete` event per deletion, targeting the Account, with `after` saying whether the Account and the Player were kept. Every event the deletion records has no actor when the actor is the deleted Account, since an event naming a hard-deleted Account fails the delete at commit. A staff actor (the admin's delete) is recorded as the actor.

### The admin's delete (#317)

- The Account admin's delete page and `delete_selected` run `delete_account()` for each Account, with the staff member as actor, so they leave the same state as `DELETE /api/v1/accounts/me`. Each Account is deleted in its own transaction with its `admin.delete` event (ADR 0045), never a whole selection in one, since the deletion's locks last until its transaction ends. The confirmation pages list only the selected Accounts: Django's cascade never runs, so a protected link does not block them.
- As in the API, no staff or superuser Account is deleted there, by anyone, superusers included. A superuser who means to delete one removes its staff and superuser status first, which the admin audits. Only a superuser deletes an Account that holds a group or a permission (ADR 0045), and an Account a deletion already cleared cannot be deleted again.
- The admin writes no admin log entry for the delete, and its success message names the row id: the entry's text and the message would hold the Account's email, and the deletion deletes the entries tied to the Account. The Audit Events record it.
- Deletion is final: nobody changes an Account a deletion cleared in the Account admin, superusers included (#344). Its change page shows it read-only, and a POST to its change form or its set-password view answers 403. Both saves lock the stored Account row and check it again, so a page loaded before the deletion committed cannot write back the old email, `is_active`, or password, or insert a hard-deleted Account again. Only the deletion writes a placeholder address: sign-up, an added address, and the admin's add and change forms refuse one, since an Account that looked cleared could never be changed or deleted, and its personal data would stay. An Account that already has one but is active (reactivated before #344) keeps the address and can only be saved inactive. Staff may still change an Account that is only deactivated, within the limits of ADR 0045.

### How the Player is shown, and naming it later

- A kept Player's Account is inactive, so the existing rules already hide it: its profile, ratings, and search answer as for an unknown player, and a match lists it as a private player with no code (ADR 0015, ADR 0031).
- No new Match names it. The first-party create, the CSV upload, `record_match()`, and `edit_match()` treat a Player whose Account is inactive as unknown (`unknown_player`); `record_match()` and `edit_match()` check again under the Players' `FOR KEY SHARE` locks, so a submission that waited on a deletion sees it. A correction may keep the players of the Match it corrects, so a match with a deleted player can still be corrected, but cannot add another inactive player. This settles ADR 0002's open question for OPEN Codes; #82's mappings are deleted at Account deletion when they land (ADR 0009).

### Signing up again

The placeholder frees the address, so the same email can sign up again and create a new Player, also when the old Player stays in the Ledger. This is how a player fixes a birth year and month or a gender division entered wrong (ADR 0023): delete the Account, then sign up again with the right values. The old matches and ratings stay with the old, deleted Player; the new Player starts fresh.

### Locks

`delete_account` takes the Account row (`FOR UPDATE`), then the Player row (`FOR UPDATE`), then every Organizer of its memberships and its reports by id (`FOR UPDATE`, the order `unverify_organizer` and `apps.audit.access` use: Organizer before report or membership rows), then those rows. `record_match` and `edit_match` take the acting Account `FOR KEY SHARE` first and check it is still active (`hold_submitting_account`), then lock the Players `FOR KEY SHARE` before checking them; `report_organizer` takes the reporter's Account the same way before it takes the Organizer (`apps.accounts.locks.hold_active_account`); and `create_player` checks `is_active` under its Account lock. So a submission, correction, report, or Player create that waited on a deletion is refused, and a deletion that comes later waits for it to commit and then sees its rows. Other actions racing a deletion (a confirmation, a vouch) may fail at commit on a foreign key and answer 500; nothing is written then. Since 2026-12-13 (#559) the confirmation of an app's trial match does not: it takes the acting Account first, like `edit_match`, so it is refused or the deletion waits for it. A correction by the Event's Organizer keeps the corrected Match's submitter, which may be a deleted, kept Account: that is the Ledger's link, as on the corrected Match.

### Retention task

The scheduled retention task is the session sweep from ADR 0047 (`sweep_sessions`, every 15 minutes), which deletes expired sessions and the user session rows of sessions that ended. ADR 0002 leaves no unclaimed records to age out and ADR 0009 has no inactivity deletion, so it is the only one.

### Outside the live database

- allauth's rate limit cache keys hold the client IP and a SHA-256 of an address for at most an hour, and age out on their own. The new device marker (ADR 0047) lives only in the browser or app.
- Backups age deleted personal data out within 30 days (ADR 0009, #67): a backup taken before a deletion still holds the data until it expires, and is never restored to bring a deleted Account back. [ADR 0089](0089-off-platform-backups-pull-model.md) sets the retention (seven days for managed backups, 29 days for the off-platform copy), and the restore runbook (`docs/runbooks/restore.md`) says a restore to a point before a deletion runs that deletion again.
- Copies held by the email provider follow #35.

## Consequences

- Most players who used OPEN have acted (a password change, an ended session, MFA, a report, a data export request or download, a confirmation that kept their Player), so most deletions keep a cleared Account row. That is expected.
- A correction made after a deletion that keeps the match's two teams keeps its rating format (ADR 0024, #318), so a replay gives the same ratings. A correction that changes a team derives its format again, with the deleted player's empty division, so a gendered or mixed doubles match whose teams change counts in overall doubles. The deletion itself changes no stored Match.
- A self-reported match still waiting for a deleted opponent's team can never be confirmed by them. It waits until `MATCH_CONFIRMATION_EXPIRY_DAYS` (30 days by default, #646) voids it, or until another player of that team confirms it.
- Deleting an Organizer's only member leaves the Organizer with no member and the placeholder name. A verified Organizer stays verified until a moderator unverifies it.
- Accepted limits. A signup hold (ADR 0017) in an anonymous session that never logged in, such as a sign-up on one device and the login on another, has no user session row and is not found: it stays until that session expires. A login that passed its password check just before the deletion commits can still write `last_login` and a session on the kept row; the inactive Account and unusable password make that session useless, and the sweep deletes it when it expires. An Organizer member added in the admin at the same moment as the deletion can deadlock with it, and Postgres aborts one of them.
- Deleting an Account through the Django admin runs the same steps (#317). Since the acting staff Account cannot be deleted there, no admin delete removes its own actor.

## Alternatives considered

- **Always keep the Account row.** Simpler, but ADR 0009 allows deleting an Account nothing protects, and a hard delete leaves less behind.
- **Clear the rating format of the deleted player's matches.** It would change stored Matches (hard rule 3) and other players' ratings.
- **A flag that marks an Organizer as one person.** More accurate, but staff would have to set it for every Organizer; the only-member rule needs nothing new.
- **Refuse deletion while the Account owns a Partner Application.** It would block a player on an Organizer's setup.
