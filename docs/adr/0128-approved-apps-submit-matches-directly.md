# 0128. Approved apps submit matches directly

- Status: Proposed
- Date: 2026-12-11
- Amended: 2026-12-13, by issue #559 (see Suspension and revocation)
- Amended: 2026-12-13, by issue #558 (see What an app may settle)
- Amended: 2026-12-14, by issue #556 (see Clubs)
- Amended: 2026-12-14, by issue #560 (see App review)
- Amends: [ADR 0012](0012-match-submission-permissions.md) (an app with direct authority submits a match with no Event, with or without a Club, so a match with no Event and no Club is no longer only a player's self-submission), [ADR 0013](0013-match-confirmation-and-changes.md) (out of its trial, an app's direct match is confirmed on creation with no Event, and the app's identical direct submission confirms a pending self-reported match through the duplicate path, with no Event authority), [ADR 0021](0021-organizers-are-the-trusted-submitters.md) (an approved app with direct authority is a second trusted submitter: it records matches with no Event, so not every trusted match has an Event; a direct match names a Club only with that Club's grant to the app; out of its trial its identical submission confirms a pending self-reported match), [ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md) (a direct match's type is the app's label, `tournament`, `league`, or `rec_verified`, with or without a Club; an app with direct authority, out of its trial, also confirms a player's pending match through the duplicate path, and that match stays `self_reported`; an app also corrects its own direct match with no Event (while the Club it names, if any, grants the app, #556), which is not a moderator action, and the match is not `self_reported`), [ADR 0034](0034-lowest-level-resolution.md) (out of its trial, an app vouches at the Organizer's level on duplicate holds on its own direct matches, and never resolves a dispute as confirmed; a dispute on a direct match has no moderator level and ends by withdrawal, the app's correction or void, or expiry), [ADR 0035](0035-stored-match-type-and-event-changes.md) (a direct match has no Event and stores the app's label, `tournament`, `league`, or `rec_verified`, with or without a Club; `self_reported` stays for player submissions only), [ADR 0041](0041-recorded-match-notices.md) (a direct match created confirmed gets the recorded-match notice, and a trial direct match's notice asks the players to confirm it; notices name no app), [ADR 0049](0049-flag-unusual-submissions.md) (the unusual submission rules also run on a new direct match, and their counts take an app's direct matches; a direct match's counts take all of the app's new submissions, and an Event match's only its Event matches, except the count per player, which takes every match that is not voided, #560), [ADR 0053](0053-match-shows-event-organizer-and-club.md) (a direct match shows the name of the app that sent it where an Event match shows its Event and Organizer), [ADR 0064](0064-organizer-and-application-vetting.md) (direct authority is a separate approval stage by two different moderators; an app's trial starts at its direct authority approval, has its own settings, and is kept across unsuspension; revoking voids its trial matches still pending; flags on its direct matches open an app review; direct authority lets an approved app submit without a verified Organizer), [ADR 0083](0083-interim-platform-player-links.md) (`organizer_confirmed` links do not resolve on a direct match; only OPEN Codes and the app's own `oauth_linked` links do), [ADR 0085](0085-partner-match-submission-and-reads.md) (a submission with no Event is checked against the app's direct authority in place of Event authority; the reads cover the app's direct matches), [ADR 0090](0090-partner-match-correction-and-void.md) (an app corrects or voids its own direct match while it has direct authority, not Event authority), [ADR 0118](0118-organizer-application-grants-self-service.md) (a Club may also grant an app, for direct matches that name the Club; see Clubs), [ADR 0125](0125-bulk-void-in-the-background.md) (#559: revoking an app stores a bulk void run with its own scope, with no match moderator check), [ADR 0048](0048-account-deletion.md) (#559: confirming an app's trial match takes the acting Account's lock first)
- Amended by: [ADR 0148](0148-repeat-matches-on-one-day.md) (issue #712: an application's match is recorded beside a player's unconfirmed report and no longer confirms it)
- Amended by: [ADR 0184](0184-email-moderators-when-a-review-opens.md) (#977: the flags are counted every 15 minutes, and moderators get an email about each open app review)

This answers issue #553, part of epic #552. It records the project owner's decisions of 2026-12-08. It also touches, with no amendment: [ADR 0032](0032-submission-batches-and-bulk-void.md) (the bulk void still applies), [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (who sees the app's name), and [ADR 0115](0115-log-in-with-open.md) (`oauth_linked` links).

## Context

OPEN's moderators are volunteers. Today an app may submit matches only for the Events of a verified Organizer that owns it or granted it (ADR 0021, ADR 0118). A platform app serving many groups needs each group verified by a moderator, each with its own trial (ADR 0064). The first partners expected at launch are small apps (ladders, leagues, club tools), each bringing several small groups with weak evidence: no domain, and event listings on the app's own site. That is a moderator queue volunteers cannot keep up with.

The project owner decided on 2026-12-08 to move trust for app submissions to the app itself. Moderators review an app once. The app decides which of its users may submit. OPEN removes an app that lets bad data through. A trial protects ratings while an app is new.

## Decision

### Direct authority

- An app with direct authority may record a match with no Event and no Organizer (a direct match). The app decides which of its own users may submit. OPEN does not check that per person.
- A submission with no Event is checked against the app's direct authority in place of Event authority. The app reads its own direct matches, as it reads the matches it submitted for Events (ADR 0085), and corrects or voids one (ADR 0090) only while it has direct authority (#555, #558).
- Direct authority is its own approval stage, beside the Scope Set. Two different moderators approve it, with a reason and an Audit Event. `matches:write` alone is not enough. Apps approved before this change have no direct authority until they are approved this way (#554).
- The local partner sandbox's seeded application has a completed direct approval with no review, as it has its production approval (ADR 0114), so a partner can try a direct match (#561). It acts only in a sandbox deployment.
- At that approval, moderators refuse an app name that is a person's name, because players see the name (see What players see).
- The approval also refuses, with fixed text, a name with a character the moderators cannot see: a control, zero width, or text direction character, or a line or paragraph separator (#561). Such a name would show players something other than what the moderators read. It is an approval-time rule, so it never ends an approval in force, and registration does not have it, because some scripts and joined emoji need these characters. Whether a visible name misleads, for example by looking like OPEN's own, stays the moderators' judgment.

### Match type

- The app labels each direct match's type, and OPEN trusts the label. There is no per-app allow list of types.
- The allowed types are `tournament`, `league`, and `rec_verified`, with or without a Club. `self_reported` is refused, because the engine needs player confirmations for it (ADR 0024).
- This amends ADR 0035's rule and check constraint, which tie a match with no Event to `rec_verified` (with a Club) or `self_reported` (with neither). A direct match stores the app's label (#555).

### Clubs

- A direct match may name a Club only if that Club has granted the app (#556).
- This brings back a grant from a Club to an application, for this path only. ADR 0021's removal of the Club Application Grant still holds for the Organizer path. As with a Club Organizer Grant, the Club's grant gives consent, not trust.

Amended 2026-12-14 (#556), how the grant works. The grant is the Club Application Grant (`partners.ClubApplicationGrant`).

- **What is different from the grant ADR 0021 removed.** That grant gave trust: an application a Club granted recorded confirmed matches, though no moderator had reviewed the Club or stood behind the match. This one gives an application one thing, the right to name the Club on its direct matches. The trust comes from the direct submission approval by two moderators, and the trial still applies. The grant confirms nothing, ends no trial, lets the application read nothing about the Club (amended below by #654: its code and name), and does nothing for a match with an Event, which still needs the Club Organizer Grant.
- **Who grants and removes.** A Club admin with two-factor authentication and a recent two-factor step, both checked before any lookup, as for an Organizer's grant (ADR 0118). Anyone else gets the same 404 as for an unknown Club. The grant belongs to the Club, so it stays when the admin who made it leaves or deletes their Account. Staff can add or remove one in the admin, where the next rule is not checked, as for an Organizer's grant; a grant to an application without direct authority does nothing.
- **What can be granted.** A Club admin can grant only an application with direct authority now, out of the sandbox. Without direct authority the grant would do nothing, and moderators have checked the name of one that has it, which the Club's admins then see. Any other `client_id` gets one fixed 422 that never says why, except one the Club already grants, which gets 409.
- **When the application loses its authority.** A suspension, a revocation, a withdrawal, or a narrowed Scope Set ends what the grant allows at once, and the grant stays, listed with the application's status. It works again if the application gets direct authority again, as an Organizer's grant does.
- **The refusal says nothing.** A direct match that names a Club with no grant gets the same 403 `forbidden` whether the Club exists or not, whether its code is well formed or not, and whether the application has direct authority or not. It comes before any player, Club, or platform player ID is looked up.
- **After a removal, nothing new under the Club's name.** New direct matches that name the Club are refused. So is a correction of a recorded one, because it records a new match that names the Club. So is the application's vouch for one that is held, and a moderator's release of one from the trial, because either would make it count. The players can still confirm, vouch for, and dispute these matches. Recorded matches stay as they are (hard rule 3).
- **A void stays possible.** The application may still void its recorded match, also to end a dispute, while it has direct authority and is out of its trial. A void files nothing under the Club's name, and refusing it would keep a wrong result. An Event match works the same way after a Club removes an Organizer's grant.
- **A hold may still end.** A possible duplicate hold also ends when the other match is voided or corrected to another result. If the application does that to its own other match, its held match that names the Club counts again, also after the Club removed the grant. This is accepted: that match was recorded while the Club granted the application, and a hold is about duplicates, not about the Club. A vouch given before the removal also stays, as every vouch does.
- **Races.** A new match, a correction, the application's vouch, and a moderator's release check the grant again under locks: the Club's row, then the application's, then the grant's. So a removal that commits first refuses the step, and one that starts later waits for it.
- **Alternative considered:** use the Club Organizer Grant of the Organizer that owns the application. Rejected: a direct match has no Organizer, and a platform may have none.

Amended 2026-12-15 (#654), what the application may read. The grant now lets the application read one thing about the Club: its OPEN Code and name, through `GET /api/v1/partner/clubs` (`list_partner_clubs`). The list holds only the Clubs that grant the calling application, with the grant time, never the Club's admins, city, region, or other grants. A token with `matches:write` or `matches:read` may read it, as for the Organizers an application acts for (ADR 0118). Without it, an application could learn which Clubs grant it only by sending a match.

- **Grants are listed while the application has no direct authority.** The grant is the Club's and stays, and it works again when authority returns. Hiding it would make the list change with the application's approval state. The docs say a grant works only while the application is approved to submit directly.
- **It is paged from the start** (`limit` and `offset`, as for the partner match list), so the answer's shape never has to change as a platform's Clubs grow.

### Players

- Players on a direct match resolve by OPEN Code or by the app's own `oauth_linked` links (ADR 0115).
- `organizer_confirmed` links do not resolve on this path (ADR 0083), because no Organizer stands behind the match.

### The app trial

- Every new app has a trial. An app's trial starts at its direct authority approval, so an app approved before this change has one when it gets direct authority. Its direct matches are created pending. One counts once at least one player on each team confirms it, or a moderator releases it. The app cannot confirm its own trial match.
- The trial ends when the app has 25 direct matches confirmed by players or released, and 30 days have passed since its direct authority approval, with no open dispute and no open duplicate hold on its direct matches.
- These settings are separate from the Organizer trial's (ADR 0064). Unsuspending an app keeps its trial state (#557).

### Out of its trial

- Out of its trial, an app's direct match is created confirmed and counts when it is recorded, as an Organizer's match does out of its trial. "What an app may settle" lists the exceptions to this and the next rule (#558).
- Out of its trial, an app acts at the Organizer level for its own direct matches. An identical direct submission confirms a player's pending self-reported match (ADR 0013's duplicate path). The app may vouch on duplicate holds on its own direct matches (ADR 0034).
- The app never resolves a dispute as confirmed.

### Disputes

- Disputes on a direct match follow ADR 0034 with no moderator level. A dispute ends by withdrawal, by the app's correction or void (ADR 0090), or by expiry (#558).

### What an app may settle

Amended 2026-12-13 (#558). The first two rules are the project owner's decisions of 2026-12-11 and 2026-12-13.

- **In its trial, an app changes nothing.** It does not correct, void, or settle a dispute on its trial matches, the rule of a trial Organizer (ADR 0064). A dispute on one ends by withdrawal or expiry. The same holds for every direct match of an app in a new trial, those of an earlier period included.
- **A trial match keeps needing its players after the trial.** A correction of one stays pending until the players confirm it. The app may void one, but sending the same result again is pending too, not confirmed at once.
- **What counts as the same result again.** A new direct match of the app, or a correction, repeats an earlier match of that app when it has the same players on the same date, in any teams and with any scores, or the same two teams and scores on a date at most 30 days away. It is then recorded pending, as a trial match. The earlier match is one that rests on its players: a trial match in any status, a match that is disputed, or one that was voided after a player disputed it and did not withdraw, whoever voided it. It is one the app sent, or a player's report that any submission of the app confirmed, with or without an Event. Any status counts, because an app could otherwise send a near copy first and void the trial match afterward. A new `external_id`, a batch, or a repeated void does not change the answer.
- **A match that changes a player, or both the date and the scores, is another match.** The app is trusted for new matches by then. The players are told and can dispute it. A wider rule would leave the ordinary matches of players who meet often pending.
- **What the rule leaves out.** A near copy that was recorded before anyone disputed the first match stands. Its players were told of both and can dispute both. A disputed report the app never touched does not count either: a pending answer would tell the app about a dispute it has no part in. The same goes for a player's correction of a disputed report: an exact copy of it is refused, but a copy on another date is a new match. A match sent for an Event is judged by its Organizer's rules, also when it repeats a direct match: the Organizer stands behind it.
- **A moderator releases only what was recorded in the trial.** The bulk release refuses a repeat and a correction. They wait for the players because of a trial match or a dispute, and moderators do not settle disputes (ADR 0034). A match an app sends while it is in a trial can be released, like any match of that trial, also when it repeats an earlier one.
- **An app ends a dispute by void or correction, with a reason** (ADR 0090). It never confirms a disputed match, so its correction of one is pending, even when the match had counted before the dispute. Otherwise a correction with the same scores would confirm it.
- **Confirming a player's report.** Only a single submission, for a pending self-reported match. Not when the submission repeats a match that rests on its players, and not when the report replaced a disputed one, since that would settle the dispute. The players get ADR 0041's notice, which claims no organizer. It stays `self_reported`, so it is rated only once a player on each team has confirmed it (ADR 0024), and its notice says so. The report stays confirmed if the app is revoked later, like any match that counted.
- **Vouching.** An app vouches for its own direct match that is not a trial match, through one partner operation. One vouch is enough for that match's side, and its players' vouches still count. A trial match's hold stays with its players, also after the trial. The operation does not cover Event matches.
- **Players do not correct a direct match.** They dispute it.
- **When a hold ends.** When both matches are vouched for, or either is voided. After the hold period the newer match is voided if the earlier one is confirmed (ADR 0034). While the earlier one is pending, the hold period voids nothing. The hold then waits until that match is confirmed, voided, or expires, and a pending match expires after `MATCH_CONFIRMATION_EXPIRY_DAYS`, 30 days by default (#646).
- Each rule is checked again under the application row's share lock.

### Suspension and revocation

- Suspending an app stops new submissions.
- Revoking an app voids its trial matches still waiting for confirmation, later repeats and corrections included. Matches that already counted stay. Moderators can still use the bulk void (ADR 0032, ADR 0125, #559).

Amended 2026-12-13 (#559), how the voids work:

- The revocation voids each trial match of the app that is pending, and each disputed one that was pending when its current dispute began, since withdrawing that dispute would make it pending again. A match that was confirmed stays, also while it is disputed or held as a possible duplicate. Event matches are not touched.
- The revocation stores a `BulkVoidRun` (ADR 0125) with the scope `revocation` in the revocation's own transaction, and queues it when that transaction commits. With no pending or disputed trial match, it stores none. So any number of matches is voided, and a revocation that rolls back voids nothing.
- From the moment the revocation commits, no trial match of the app that still waits for confirmation can be confirmed. `confirm_match` reads the app's row under a share lock and refuses a pending trial match of a revoked app. The other ways to confirm one already refused.
- A confirmed trial match on hold is left alone, and it counts if its hold ends. Players on both teams confirmed it, or a moderator released it, so it does not rest on the app's word. The revocation's own run can end that hold, when the match holding it is one the run voids.
- The voids follow from the revocation, not from a moderator's judgment of each match. So the run goes on when the moderator who revoked the app loses a role, and it voids a match that moderator played in. None of these matches was confirmed.
- Voiding a trial match ends its hold on another match, even one the revoking moderator plays in. The bulk void refuses that (#326). It is accepted here: that other match counts only if it is confirmed on its own, the revocation is permanent and audited, and refusing would leave a bad app's match holding a real one.
- Each void records one `match.void` event with that moderator, the revocation's reason, and `after.rule` `application_revoked`. The players get no notice, as for an app's own void (ADR 0126).
- While an app is only suspended, its trial matches stay pending and its players can still confirm them.

### App review

- A count of unusual submission flags (ADR 0049) on an app's direct matches opens an app review for moderators, like an Organizer's Re-review (ADR 0064, #394). It changes nothing on its own (#560).

Amended 2026-12-14 (#560), how the review works. It follows the Organizer's Re-review where nothing below says otherwise. Only the flag count opens one.

- **What counts.** Each unusual submission flag on a direct match of the app, `first_matches` left out, so two flags on one match count twice, and a flag on a match voided later still counts. Nothing resolves such a flag, so there is no resolved one to leave out. The flag must be in the review window (`ORGANIZER_REVIEW_WINDOW_DAYS`, the same window as an Organizer's), and no older than the app's current direct submission approval and the close of its last review. So a cleared review does not open again on the same flags.
- **Event matches are left out.** A flag on a match the app sent for an Event counts toward that Organizer's Re-review only.
- **Which matches get a flag does not change.** A direct match's daily number takes all of the app's new submissions that day, Event matches included, because the app is one submitter. An Event match's number leaves the direct matches out, so an app's direct volume does not flag an Organizer's matches. The one exception is the daily number of matches per player (ADR 0052), which takes every match of that player that is not voided, so a direct match can help flag an Event match.
- **When one opens.** The task that opens Re-reviews, every 15 minutes (daily before #977), also opens an app review at `PARTNER_REVIEW_FLAG_COUNT` flags (default 3), only for an app with direct authority. An app has at most one open review.
- **Clearing.** A moderator clears it with a reason, under the rules of every application review action: the permission to review applications, two-factor authentication, and never the app's owner or a member of its owning Organizer.
- **What closes it.** Revoking the app, and whatever ends its direct submission approval (a withdrawal, or a Scope Set without `matches:write`), since nothing is left to review. A new approval counts new flags only.
- **What leaves it open.** A suspension, since it can be undone. A suspended app gets no new review. Deleting the owner's Account changes nothing either.
- **Who knows.** Staff only. Each moderator who may act on the review gets one email about it, with the number of flags and no name or `client_id` of the app (#977, ADR 0184). The partner is not told, by email, webhook, or API. A review would tell a bad app which submissions to spread out. The admin hides it from the app's owner and the members of its owning Organizer. The Operations page counts every open review, as it does for Re-reviews, so staff tied to an app may guess from the number that one is open. This is accepted.

### What players see

- A match page shows "Sent by [app name]" where it shows the Event and Organizer today. Anyone who may read the match (ADR 0097) sees it. The API field is `sent_by_app` on `MatchOut`, an object with one key, `name` (#561, ADR 0053). It holds the app's current name, whatever the app's approval is now, and is null for every match that is not a direct match. It never holds the `client_id`.
- Players get ADR 0041's notice for a direct match created confirmed. A trial direct match's notice asks them to confirm it, as for an Organizer's trial match (ADR 0064).
- Notices and emails name no app, as they name no Organizer today (ADR 0041) (#561, frontend#548).
- A direct match's recorded notice offers the dispute only, and leaves out the sentence about reporting the Organizer (#561). There is nothing to report: no Organizer stands behind the match, and OPEN has no "report an app" flow. Bad data is handled by disputes, the app review (#560), suspension, and revocation. Since #557, a direct match created confirmed, and a trial one a moderator releases, gets that notice. The dispute and hold notices a direct match does get offer no report today.

### The Organizer path is unchanged

- A match that names an Event goes through today's rules: Event authority, the Organizer trial, CSV files, and grants.

## Consequences

- Moderators review an app once, instead of each group it serves.
- A bad app's damage is bounded by its trial, player notices and disputes, the app review, suspension, revocation, and the bulk void.
- A match with no Event can now be confirmed when it is recorded (after the app's trial). This ends ADR 0021's rule that every trusted match has an Event.
- Who may submit stays a security-sensitive area (hard rule 8), so every new approval, grant, and revocation records an Audit Event.
- The app's name becomes visible to players, hence the refusal of a person's name at approval.
- The code, `CONTEXT.md`, `CLAUDE.md`, the personal data inventory, and the published submission format change in the issues that build this (#554 to #561). Nothing is built by this record.
- The two questions this record left to #558 are answered in What an app may settle: players do not correct a direct match, and a self-reported match an app confirms gets ADR 0041's notice.

## Alternatives considered

- A hidden stand-in Organizer, with Events, for each app. Rejected: fake records in reports and match pages, and the frontend would say "organized by" an app.
- Apps vouching for Organizers that then get verified. Replaced by this simpler model.
- Each app owning one Organizer. Rejected: it does not fit how apps serve their users.
