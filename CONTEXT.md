# OPEN backend: domain language

The shared vocabulary for this repository. Use these terms in models, endpoints, fields, tests, and docs. Where a term comes from the reference engine, the engine name is given in `code` so the two stay aligned. If the engine renames something, update this file.

## People and accounts

**Player**:
A person who plays matches and has ratings. Every Player is created by one Account and belongs to it. Deleting the Account keeps a Player that played, with its OPEN Code and Matches and its personal data cleared, and no new Match can name it (ADR 0048). Once Ratings are published, the display name of a Player whose Account is active is always visible to every signed-in Account. So are their current Ratings, rating history, and confirmed matches, players aged 13 to 17 included, with the Category Stats only while the gender division setting shows the division (ADR 0097, ADR 0103). Authenticated partner applications see them too, for players aged 13 to 17 as for adults, but no partner operation returns the display name today (ADR 0123). A Linked App with `ratings:read` can also show the player's Rating Card on its Card Origins, to whoever it lets see them (ADR 0149). There are no unclaimed Player records, and no Submission creates a Player (ADR 0002). Engine: `Player`. Backend: `players.Player`.
_Avoid_: user, member, athlete.

**Account**:
A registered OPEN login. An Account creates its own Player, and has at most one. The engine allows a Player with no Account, but the backend never creates one. Deleting an Account removes its personal data: a Player in the Ledger stays with its OPEN Code and its personal data cleared, and an Account row that something points at stays deactivated, with a placeholder email, so the address can sign up again (ADR 0048). Engine: `Player.account_user_id`, `RatingEngine.link_account`. Backend: `accounts.User`, keyed on email.
_Avoid_: profile (a profile is the view of a Player that others see behind authentication).

**Display Name**:
The name a Player shows to others. As ADR 0002 sets out, once Ratings are published, the Display Name of a Player whose Account is active is visible to every signed-in Account. No partner operation returns it today. If one ever does, it treats a player aged 13 to 17 like an adult, and such a player's default `name_format` shows "First L." (ADR 0123). While a Player's Account is inactive, match responses show "Deleted player" in place of the Display Name when the Account was deleted, else "Inactive player", and no OPEN Code (ADR 0015, ADR 0139). Signed-in Accounts can find a Player whose Account is active by the start of a word in their Display Name, or by region and city while the player shows them, before Ratings are published too, unless the player left search with its Privacy Setting; a player aged 13 to 17 starts out of search and cannot join it before 18 (ADR 0018).
_Avoid_: username, nickname.

**First and Last Name**:
The two names a Player gives at signup, private, used for identity checks and Organizer verification, and the source of the Display Name. Stored encrypted (ADR 0046), set once (ADR 0062), and never returned to Partners (ADR 0009). OPEN keeps no separate legal name, stored or derived (ADR 0070, ADR 0119): where the full name is needed, it is the two joined.
_Avoid_: legal name, real name.

**Age**:
A Player's age in whole years, worked out from their birth year and month when it is read and never stored (ADR 0132). OPEN stores birth year and month, never the day, and counts every player as born on the last day of their birth month (ADR 0009). A profile shows it to others while the player's Privacy Setting allows it, and to nobody while the player is under 18. A Partner reads it, players aged 13 to 17 included, only with the player's own Log in with OPEN token, to check event eligibility. It is never in a search result, a Ranking, or any other list. Backend: `apps.players.age`.
_Avoid_: birthdate, date of birth.

**Age Group**:
`50+`, for a Player aged 50 or older with no upper limit. It is the only one: a younger player has none (ADR 0132). Shown on a profile beside the Age, under the same Privacy Setting.
_Avoid_: age band, age bracket.

**Profile Picture**:
A square picture of the player that the player chooses to show on their profile (ADR 0107). Only the player sets it, from 18; the player removes it at any time, and a moderator removes it after a Picture Report. OPEN keeps two small WebP copies with no location or camera details, never the file as sent. Its Privacy Setting decides who sees it; it is never on match views, search, Rankings, or anything a Partner gets. Backend: `players.Player.picture_key`, `apps.players.pictures`.

**Picture Report**:
An Account's report of a player's Profile Picture to OPEN Moderators, with one reason from a fixed list and no free text (ADR 0107). An Account has at most one open report per player. A moderator removes the picture (optionally blocking further uploads) or closes the report; a replace or the player's own removal leaves open reports open, so a moderator still acts on the new picture. The player never learns who reported them. Backend: `players.PictureReport`.

**Privacy Setting**:
A Player's choice of who sees one of their other profile details (city and region, stats, their Clubs with the home club, gender division, Age with its Age Group, Profile Picture): every active signed-in Account, or only the player. While the player's own Account is inactive, nobody sees them. These settings govern OPEN's own app: a Partner the player allowed to read their Age and Gender Division through Log in with OPEN gets both whatever they say (ADR 0132). Confirmed matches, rating history, current Ratings, and Peak Ratings have no setting of their own: every active signed-in Account sees them while the player's Account is active, players aged 13 to 17 included, except the Category Stats (men's, women's, and mixed doubles), which follow the gender division setting (ADR 0097, ADR 0103). A Club's list of the Matches played there is narrower: the Clubs setting of every player in a Match decides whether it is there (ADR 0176). One setting hides no detail: the search setting decides whether the player appears in player search at all ("only the player" leaves them out for everyone; they can still be named in a Match by OPEN Code). A search by region and city also needs the city and region setting to show them. A player aged 13 to 17 starts out of search and cannot widen the search or the city and region setting before 18 (ADR 0018), nor the Profile Picture setting (ADR 0107). Two more hide no detail either: the ranking settings decide which Rankings the player appears in (any Ranking, and area Rankings; a Club's Ranking also needs the Clubs and the search setting to show the player, ADR 0175); leaving one changes no Rating and hides no Match (ADR 0077). Leaving every Ranking also leaves the Community Stats about players (ADR 0153), and hiding the age or the gender division leaves the one by that detail. The old men's and women's doubles ranking setting is deprecated: no such Ranking exists any more (ADR 0103). Display Name has no Privacy Setting (ADR 0002). Nor does the Rating Card: linking an app shows it, and removing the app stops it (ADR 0149). Backend: the `*_visibility` fields of `players.PlayerPrivacy`.
_Avoid_: visibility flag, opt-out.

**Gender Division**:
The gender division a Player enters for divisions and gender-specific Rating Formats: men's or women's. Every new Player has one, chosen at signup, or when the Player is created if neither the stored signup hold nor the signup session holds it (ADR 0019, ADR 0094). A create body with profile fields replaces a stored signup hold (ADR 0094). The player cannot change it after that (ADR 0023). OPEN stores no other gender data (ADR 0009).
_Avoid_: gender, sex.

**Organizer**:
A person or body that runs events and submits their results. A verified Organizer is OPEN's trusted submitter for its Events (ADR 0021); a Partner Application with Direct Authority is the other trusted submitter, for its own Direct Matches (ADR 0128). An Organizer is unverified until an Account with permission to verify organizers verifies it, and a verified Organizer's submission counts as confirmed once its Organizer Trial has ended (ADR 0064). A club that runs its own leagues or ladders becomes, or works through, an Organizer. A person who organizes alone is an Organizer with one Organizer Member. An Account may create an Organizer itself and is then its admin member; it stays unverified until a moderator verifies it (ADR 0054). An admin member may close an Organizer that is not in use: it loses its name, members, invites, and grants, and nobody opens it again (ADR 0054, #889). Backend: `clubs.Organizer`.

**Organizer Listing**:
The public list of Organizers on openpb.org (ADR 0124). An admin member aged 18 or older lists a verified Organizer, and any admin member takes it off. An unverify takes it off too, so a new verification needs a new listing, and so does losing its last admin to Account deletion. It shows each listed Organizer's name and OPEN Code while it is verified, in name order, and nothing else: no ranking, tier, or featured place. Backend: `clubs.Organizer.listed`.

**Organizer Trial**:
The time after each verification of an Organizer during which its matches do not count on its word (ADR 0064). A match recorded for one of its Events in that time is a trial match: pending until a player on each team confirms it, or a moderator releases it. The Organizer cannot confirm, settle, or vouch for its trial matches. While the trial lasts it cannot settle or vouch for its other Event matches either, so a hold on a match recorded before this verification ends only by a void or the hold period. The trial ends when enough trial matches are confirmed, enough days have passed, and no dispute or duplicate hold is open on its matches. It applies to every new Organizer the same way, so it is not a penalty. Backend: `clubs.Organizer.trial_ended_at`, `matches.Match.organizer_trial`.

**Release**:
A moderator's confirmation of pending trial matches in bulk, with a reason: those of one upload or bulk request, of one trial Organizer since a date (ADR 0064), or of one Partner Application's Direct Matches since a date (ADR 0128, #557). A moderator never releases a match they played in or submitted, one of an Organizer they are a member of, or one from a Partner Application they own or whose owning Organizer they are a member of. An application's are released only while it has Direct Authority, and one that names a Club only while that Club gives the application a Club Application Grant. Not the release of a Flagged Match's hold.

**Organizer Member**:
An Account that acts for an Organizer, with a role: admin or match manager. While the Organizer is verified, the member's Account has two-factor authentication (ADR 0043), and no New Member Hold applies, a member with either role may create, change, and delete its Events, and submit matches for its Events and change them; a match or Event that names a Club also needs that Club's Club Organizer Grant to the Organizer. This is the only way an Account submits matches other than its own (ADR 0021). An admin member makes and removes the Organizer's Organizer Application Grants. While an Organizer is verified, the Account that verified it cannot be its member. Backend: `clubs.OrganizerMember`.

**Organizer Invite**:
An admin member's invite of an email address to act for an Organizer, as admin or match manager (ADR 0054). It is emailed as a link that works once and expires; the invitee accepts while signed in with that address, verified, and with a Player. The answer to the admin never says whether the address has an Account. Every admin sees and can cancel the open ones, without the address, and an Account removed from the Organizer cannot accept one that was open then (ADR 0186). Backend: `clubs.OrganizerInvite`.

**New Member Hold**:
The wait after an Account joins a verified Organizer by accepting an Organizer Invite, before it may act for the Organizer (ADR 0057). Until it ends the member has no authority as a member or as an admin; the Organizer's other admins are told of the new member. A moderator may end it early. Not the hold of a Flagged Match, which keeps Matches from counting. Backend: `clubs.OrganizerMember.hold_ends_at`.
_Avoid_: invitation code, join request.

**Club Invite**:
A Club admin's invite of an email address to become an admin of the Club (ADR 0055). It follows the Organizer Invite rules, with the admin role only. Backend: `clubs.ClubInvite`.
_Avoid_: invitation code, join request.

**Verification Request**:
An admin member's request that OPEN Moderators verify an Organizer (ADR 0054), on a structured form: a website, public event listings, expected volume, how it will submit, the Clubs it runs events for, a note, and attestations (ADR 0064, #372). It changes nothing by itself: a moderator verifies the Organizer on the Evidence Level the request meets, which closes the request, or closes it without verifying. It also closes when a Moderator Question about it goes unanswered for a set number of days (#394), or when an admin member withdraws it (#687). An Organizer has at most one open request, and a verify needs one. Backend: `clubs.OrganizerVerificationRequest`.
_Avoid_: application, verification ticket.

**Moderator Question**:
A moderator's question to an Organizer about its open Verification Request (#394, ADR 0064), with a note only moderators and the Organizer's admins read. The admins answer by updating the request's form. A request whose question goes unanswered for a set number of days closes; a request no moderator asked about never closes on its own. A request has at most one open question. Backend: `clubs.OrganizerVerificationQuestion`.
_Avoid_: ticket, information request, reply.

**Re-review**:
A verified Organizer back in the moderators' review queue (#394, ADR 0064), opened when an admin member is added through self-service or its unusual submission flags reach a threshold (a first matches flag does not count: the trial already holds those matches). It changes nothing by itself: a moderator clears it with a reason, or unverifies the Organizer, which closes it. OPEN emails the moderators who may act on it once, and once more when flags reach the threshold on one that an added admin opened. It never tells the Organizer (ADR 0184). An Organizer has at most one open re-review. Backend: `clubs.OrganizerRereview`.
_Avoid_: review flag, suspension, probation.

**Evidence Level**:
What a moderator accepted to verify an Organizer (ADR 0064): **strong** (proved domain or website control, plus basic) or **basic** (a public event listing and a grant from a Club the request names). Only these two exist. Basic gets a longer trial. Backend: `clubs.EvidenceLevel`, stored on the Organizer, in the verify Audit Event, and on the closed request.
_Avoid_: trust level, verification tier.

**Organizer Report**:
A player's report of a verified Organizer to OPEN Moderators, with one reason from a fixed list and no free text (ADR 0037). An Account has at most one open report per Organizer. A moderator closes a report, or an unverify of the Organizer closes all of them. A report changes nothing by itself: moderators decide only whether the Organizer stays verified, and may void its matches in bulk. The Organizer never learns who reported it. Backend: `clubs.OrganizerReport`.

**Club**:
A place or group where players play, with a name and an optional city and region. A Club is never verified and is not a trusted submitter: it decides only who may name it: Organizers, through Club Organizer Grants (ADR 0021), and Partner Applications on their Direct Matches, through Club Application Grants (ADR 0128). An Account with a verified login address creates a Club and becomes its admin (ADR 0055). A moderator can rename it or take it down (ADR 0171). Backend: `clubs.Club`.
_Avoid_: venue, team.

**Club Membership**:
A Player's own word that they belong to a Club (ADR 0173). A Player is in at most 10, and their home club is always one of them. Nobody approves it, and it gives no right over a match. A **member** of a Club is a Player with one. The Club's member list, its search, and its member count hold only the members who show their Clubs, are in player search, and have an active Account. The Club's Ranking holds only those of them whom a Ranking may list. The Club's list of Matches is not about members: it holds the confirmed Matches in which every player shows their Clubs and is 18 or older, whether or not they are members (ADR 0176). They are the Matches that name the Club, and those that name no Club and whose Event the Club's list of Events shows (ADR 0177). Backend: `players.ClubMembership`, `apps.players.memberships`; the Matches: `apps.matches.club_matches`.
_Avoid_: Club Role (an Account that manages the Club), Organizer Member.

**Club Report**:
A player's report of a Club to OPEN Moderators, with one reason from a fixed list and no free text (ADR 0171). An Account has at most one open report per Club. A moderator closes a report, or taking the Club down closes all of them. A report changes nothing by itself, and nothing tells the Club's admins about one. Backend: `clubs.ClubReport`.

**Club Picture**:
A square picture that a Club's admins choose for it: a logo or a photo of the place (ADR 0172). Only an admin with MFA sets it; an admin removes it at any time, and a moderator removes it after a Club Picture Report. Every signed-in Account that can read the Club sees it. It belongs to the Club, so it stays when the admin who uploaded it leaves OPEN. It is never in anything a Partner gets. Backend: `clubs.Club.picture_key`, `apps.clubs.club_pictures`.
_Avoid_: logo, banner, Profile Picture (that one is a player's).

**Club Picture Report**:
A player's report of a Club Picture to OPEN Moderators, with one reason from a fixed list and no free text (ADR 0172). An Account has at most one open report per Club. A moderator removes the picture (optionally blocking further uploads) or closes the report; a replace, an admin's removal, or taking the Club down leaves it open. Nothing tells the Club's admins about one. Backend: `clubs.ClubPictureReport`.

**Taken Down Club**:
A Club whose page an OPEN moderator took down, with a reason, until a moderator puts it back (ADR 0171). To everyone but its own admins it looks like a Club that does not exist: it is no one's home club, its grants give no consent, and no new Event or match names it. Recorded matches keep naming it, and what is stored stays. Backend: `clubs.Club.taken_down_at`, `apps.clubs.visibility`.
_Avoid_: closed (that is an Organizer), deleted, suspended (that is a Partner Application).

**Club Role**:
An Account's role at a Club. The only Club Role is admin (ADR 0021). A Club admin manages the Club's profile, its other admins (by Club Invite), its Club Organizer Grants, and its Club Application Grants. A Club Role gives no authority to submit, confirm, or change a match. Backend: `clubs.ClubRole`.

**Event**:
A tournament, league, or verified rec play that an Organizer runs, optionally at a Club, from a start date to an end date. A new Event may be over already, but not by more than 30 days (ADR 0133). An Event names a Club only when that Club granted its Organizer a Club Organizer Grant (ADR 0021). Every match an Organizer stands behind has an Event; a Direct Match has none. Its kind is the Match Type its matches are recorded with: `tournament`, `league`, or `rec_verified`. The kind may change later, which changes only matches recorded after it (a Correction keeps the type of the Match it corrects). The Organizer and the Club cannot change once the Event has a match (ADR 0035). Self-reported matches and Direct Matches have no Event. An Event has no weight of its own: a match's weight comes from its Match Type alone. Backend: `events.Event`.
_Avoid_: competition.

**Partner**:
An app, league platform, club, or tournament that integrates with OPEN through the APIs. Partners use OPEN for free.
_Avoid_: customer, client, vendor.

**Partner Application**:
What a Partner registers to reach OPEN's APIs through OAuth. An Account with a verified login address registers one itself (#430), up to a limit per Account, and gets its client secret once. It starts unapproved; its owner asks for production access with MFA, and a moderator approves it, with a reason, only while that request is open (#29, ADR 0064). An Organizer-owned one needs its owner to still administer that Organizer, at the request and at approval. It is suspended when its owner stops being an admin there (ADR 0185). Its owner cannot edit its registration data after registration, except its Card Origins. It may belong to an Organizer. One with no owning Organizer is a platform, and needs two different moderators to approve it. The approver is never its owner Account or a member of its owning Organizer. A moderator may suspend it, which can be undone, or revoke it, which is permanent; either ends every token at once and blocks new ones. Once approved, it may submit matches for the Events of each verified Organizer that owns it or granted it an Organizer Application Grant (ADR 0021). A match that also names a Club needs that Club's Club Organizer Grant to the Event's Organizer. It submits a match with no Event only with Direct Authority (a Direct Match), and it may change only the matches it submitted. Only an approved application that is not suspended or revoked gets access tokens or uses them, and each token holds only scopes from its Scope Set (ADR 0068), or, for a player who allowed it, the scopes Log in with OPEN gives (ADR 0115). Backend: `partners.PartnerApplication`.
_Avoid_: client, app (alone), integration.

**Assistant**:
A Partner Application that is an AI assistant a player connects to OPEN (ADR 0180). A moderator says so before any approval. It cannot change while a first approval is pending, or once the application is approved or revoked. It is a public client: it signs in with no client secret. It has no Scope Set and may hold only `players:read`, always for a player who allowed it. It needs both approvals, production and Log in with OPEN, like any other application. No other application can hold `players:read`. Its tokens are for OPEN's MCP server only, and it asks the player every time it connects (ADR 0188). Its client id may be a web address, whose document a moderator reads. Backend: `partners.PartnerApplication.is_assistant`.
_Avoid_: bot, agent, AI app.

**Assistant API Token**:
What OPEN's MCP server gets for a player's token, so that it can read OPEN as that player (ADR 0189). It lives 60 seconds at most and ends with the player's token it came from, so also when the password changes or the **Assistant Connection** ends, or with the MCP Server Secret that was used. An Assistant never sees it. Only a fixed list of reads takes it, and each answers what that player sees in the app (ADR 0192). Backend: `partners.AssistantApiToken`.
_Avoid_: access token (that is the player's token, which the Assistant holds), session.

**MCP Server Secret**:
What OPEN's own MCP server proves itself with when it asks for an Assistant API Token (ADR 0189). One is current, and the one before it can work for another hour. Alone it opens no player's data. Backend: `partners.McpServerSecret`.
_Avoid_: client secret (that belongs to a Partner Application).

**Scope Set**:
The named set of OAuth scopes an approved Partner Application may hold: read only (`ratings:read`, `webhooks:manage`), results only (`matches:write`, `matches:read`), or submitter (each scope it names in `SCOPE_SETS`, today every one but `players:read`, which no set holds). A new scope joins a set only when the set names it (#678). An application has none until it is approved, and approval sets it to the set the application requested or a narrower one (#29). Widening it goes back to review (two moderators for a platform); a moderator narrows it, with a reason, by setting the Scope Set. Revocation clears it. A token request may name only scopes in the set, and each partner operation checks the set again (ADR 0068). Backend: `partners.PartnerApplication.scope_set`, `apps.partners.scopes.ScopeSet`.
_Avoid_: access level, plan, tier.

**Direct Authority**:
An approved Partner Application's separate approval to record matches with no Event (ADR 0128). Two different moderators approve it, with a reason, for every application, platform or Organizer-owned (#554). It acts only while the application is approved, not suspended or revoked, and holds `matches:write` in its Scope Set. Suspension and revocation keep it recorded; a moderator's withdrawal ends it, and so does narrowing the Scope Set to one without `matches:write`, after which two moderators must approve it again. The application's name is shown on its direct matches to every signed-in player who may see the match, so the approval refuses a name with invisible or text direction characters, and the admin keeps the name read-only while a direct approval or a pending first one exists. With it, the application records Direct Matches (#555), and, out of its Application Trial, corrects and voids its own while it lasts (#558). Backend: `partners.PartnerApplication.direct_approved_at`, `apps.matches.permissions.has_direct_authority`.
_Avoid_: direct access, trusted app, Event authority (that is the authority an Organizer gives).

**Application Trial**:
The time after each direct submission approval of a Partner Application during which its Direct Matches do not count on its word (ADR 0128, #557). It works as the **Organizer Trial** does, with its own settings. A Direct Match recorded in that time is a trial match: pending until a player on each team confirms it, or a moderator releases it. A Correction of it is pending too, but no moderator releases that one. The application never confirms it, and changes none of its Direct Matches during the trial (#558). The trial ends on its own when enough trial matches are confirmed, enough days have passed, and no dispute or duplicate hold is open on the application's Direct Matches, and only while it has Direct Authority. A suspension keeps it, in trial or ended. Once the approval is withdrawn or cleared by a narrower Scope Set, a new approval starts a new trial. It applies to every application the same way, so it is not a penalty. It does not touch matches the application submits for an Event. Backend: `partners.PartnerApplication.direct_trial_ended_at`, `matches.Match.application_trial`.
_Avoid_: probation, partner trial, sandbox (that is the local partner sandbox).

**App Review**:
A Partner Application back in the moderators' review queue (#560, ADR 0128), opened by a check every 15 minutes when the unusual submission flags on its Direct Matches reach a threshold (a first matches flag does not count, and neither does a flag on a match it sent for an Event, which counts toward the Organizer's Re-review). It is the application's counterpart of a **Re-review**. It changes nothing by itself: a moderator clears it with a reason. Revoking the application closes it, and so does ending its direct submission approval. OPEN emails the moderators who may act on it once (ADR 0184). An application has at most one open App Review, and its owner is never told. Backend: `partners.ApplicationReview`.
_Avoid_: re-review (that is an Organizer's), approval (that is how an application gets its authority), suspension.

**Webhook Endpoint**:
An https URL (in the partner sandbox, also one on the partner's own machine) that a Partner Application registers to hear from OPEN, with the events it asks for and a signing secret (#84, ADR 0134). It belongs to that one application, which alone sees and changes it, up to a limit per application. The secret is shown once, when the endpoint is created or its secret is rotated; after a rotation the old secret stays valid for a short overlap. After a failure that can pass, such as no answer or a 5xx, it rests for a while and its events wait (#86, ADR 0136). OPEN turns it off when it has taken nothing for three days and lost several events, on three different days, and emails the owner of the application (#87, ADR 0137). The application turns it on again. Backend: `webhooks.WebhookEndpoint`.
_Avoid_: hook, callback, subscription (that is a browser's push subscription).

**Webhook Event**:
One message for one Webhook Endpoint about a rating or match change, stored with the change and sent after it (#85, ADR 0135). It holds no more than its Partner Application could read through the API. The endpoints of one application share its event ID. It is pending until it is delivered, fails for good, or is too old to send. Backend: `webhooks.WebhookEvent`, its types `WebhookEventType`, its state `WebhookEventStatus`.
_Avoid_: Event on its own (that is a competition), notification (that is the in-app list).

**Webhook Test Event**:
A Webhook Event with made-up data that a Partner Application asks for, to try its receiver (#88, ADR 0138). It exists only in the partner sandbox. It is signed, sent, and tried again like any other, and its body says `"test": true`. Its OPEN Codes belong to no record. Backend: `webhooks.WebhookEvent.is_test`.
_Avoid_: test Event (an Event is a competition), ping, sample webhook.

**Webhook Delivery**:
One try to send one Webhook Event to its Webhook Endpoint, with the time, the number of the try, and the status code or the kind of error (#86, ADR 0136). After a failure that can pass, the event is tried again with the same event ID, up to a limit. A redirect or a refusal (most 4xx) ends the event. It holds no body, URL, or answer text. Backend: `webhooks.WebhookDelivery`.
_Avoid_: attempt or retry on its own, webhook log.

**Organizer Application Grant**:
An Organizer's permission for one Partner Application to act for it: once the application is approved and while the Organizer is verified, the application may submit and confirm matches for the Organizer's Events, and correct or void the ones it submitted (ADR 0090), as an application the Organizer owns may. During the Organizer's trial, the matches it submits wait for the players or a moderator's Release, and it never confirms a trial match (ADR 0064). A platform that serves many Organizers holds one grant from each. Backend: `partners.OrganizerApplicationGrant`.
_Avoid_: authorization, Club Application Grant (another grant, below), consent (that is a **Link Consent**, a player's approval of a linked app).

**Club Organizer Grant**:
A Club's consent for one Organizer to name it on its Events and matches (ADR 0021). It gives consent, not trust: the Organizer must still be verified. A Club that removes a grant stops new matches and Events under its name; matches already recorded stay in the Ledger. Backend: `clubs.ClubOrganizerGrant`.
_Avoid_: club authority.

**Club Application Grant**:
A Club's consent for one Partner Application to name it on its Direct Matches (ADR 0128, #556). A Club admin gives it only to an application with Direct Authority. It gives consent, not trust: it confirms nothing, changes no Application Trial, lets the application read only the granting Club's OPEN Code and name (`GET /api/v1/partner/clubs`, #654), and does nothing for a match with an Event. A Club that removes a grant stops new Direct Matches under its name, and Corrections, vouches by the application, and Releases of recorded ones; the recorded Matches stay in the Ledger, and the application may still void its own once its Application Trial has ended, while it has Direct Authority. The grant of the same name that ADR 0021 removed let an application submit trusted matches; this one does not. Backend: `partners.ClubApplicationGrant`.
_Avoid_: club authority, Club Organizer Grant (that one is for an Organizer).

**External ID**:
A Player's identifier in another system, keyed by source. Used for identity matching, never as the OPEN primary key. Not the same as a Match's `external_id` (see Match). Engine: `Player.external_ids`.

**Platform Player Link**:
A Partner Application's own ID for one Player, so the application can name that Player in a Submission (ADR 0002). Two kinds exist. A player's own link comes from Log in with OPEN: the player approves the link, and the application then records its ID with the player's token (#75, ADR 0115); it counts for every Organizer the application acts for. An Organizer's link is made and confirmed by a member of a verified Organizer that owns or granted the application, and counts only for the Events of the Organizer that made it, or in a rating lookup that names that Organizer, which must own or grant the application (ADR 0086). Nothing matches players by name or email. Only a confirmed link counts. When the two kinds give one ID to different Players, the player's own link wins and the Organizer's link is superseded: kept, but never counted. Each Organizer keeps its own links: one per application, Organizer, and platform player ID, and one per application, Organizer, and Player (an OAuth link from #75 is one per application). Removing one changes no Match. The platform player ID is identifying personal data (ADR 0009). Backend: `platform_links.PlatformPlayerLink`.
_Avoid_: mapping (in code), external ID (that is another system's ID for a Player, keyed by source).

**Link Consent**:
A player's approval of one Partner Application for Log in with OPEN, with the scopes the player allowed it (#76, ADR 0116). While it holds every scope an application asks for, and was given since the application's latest linking approval, the player is not asked again. A new scope, or a new linking approval, asks again. Denying never changes it. A consent page for a request made before the application's latest linking approval records none. It ends when the player removes the app (a **Linked App**), when the Account or the application is deleted, and when the application is suspended or revoked or a moderator withdraws its linking approval. For an AI assistant it approves nothing by itself: the player is asked every time, and it is deleted 90 days after the player last allowed it, or when the player removes the assistant or a change to how they sign in ends its access. An assistant that revokes its own token, or a replayed refresh token that ends a connection, leaves it until the 90 days (#944). Backend: `partners.LinkConsent`.
_Avoid_: grant (an OAuth authorization code), authorization, permission.

**Linked App**:
A Partner Application a player linked through Log in with OPEN, as the player's connected apps page shows it (#77, ADR 0117): one the player has a **Link Consent** for, a live token or an unexchanged code from, or their own **Platform Player Link** with. An AI assistant counts only while it has a live token or an unexchanged code. The player sees only their own and may remove one, which ends its tokens and codes for the player, deletes the Link Consent, and removes the player's own link. Backend: `apps.partners.linked_apps`.
_Avoid_: connected app (that is the page's name), integration, authorization.

**Assistant Connection**:
One sign-in of one AI assistant by one player (#944, ADR 0191). It ends 90 days after the player allowed it, however often the assistant refreshes its tokens. It ends sooner when the player removes the assistant, when the password is changed or reset, when the player turns on two-factor, and with everything that ends a **Linked App**'s tokens. OPEN emails the player about each one. Backend: `partners.AssistantConnection`.
_Avoid_: session (that is a signed-in browser or app), link, grant.

**Notification**:
An in-app notice to one Account about one match event (a confirmation request, a dispute, a hold, a recorded match, a void, a Void Dispute) or a ready data export (ADR 0075). A match notification is made when its notice is stored for the **Notice Digest** (ADR 0127), for the same Accounts, one per match, before the digest email goes out; a recorded match's is made even when the player turned off recorded match emails (#303). It holds only a kind and a pointer: the app builds the wording. Security notices, invites, and account emails get none. Backend: `notifications.Notification`.
_Avoid_: message, alert, feed item.

**Notice Digest**:
The one email an Account gets each hour for its waiting match notices (#37, ADR 0127). Each notice is stored as a digest entry (one per Account, kind, and match) and checked again when the digest is sent; a notice that no longer holds is dropped. It is the notice's own email when only one kind waits and that email can list them. Digests wait for the next day once the day's share of the email budget is used. Backend: `matches.NoticeDigestEntry`, `apps.matches.digest`.
_Avoid_: newsletter, summary, batch email.

**Rating Notice**:
What a player has not been told yet about their ratings (#58, ADR 0145): for each official rating (singles, doubles), the first change from their own matches that no email has covered. Once a day it becomes one email, with the rating before the first change and after the last. Only a change in the number of matches behind a rating, or a first rating, makes one. A doubles category never does. Backend: `ratings.RatingNotice`, `apps.ratings.notices`.
_Avoid_: rating alert, rating notification (a **Notification** is in-app).

**Push Subscription**:
One browser's permission to receive web push for an Account, registered after the player allowed notifications on that device (ADR 0075). A push carries only a notice kind and an app link. Signing out of that device deletes it. Backend: `notifications.PushSubscription`.
_Avoid_: device token, device registration.

**OPEN Code**:
The public identifier OPEN issues to a Player, Club, Event, Organizer, Match, Results File, or Webhook Endpoint, such as `P-7K3M-QX9H`. A type prefix, random characters, and a check character. It never changes and is never issued again. APIs, exports, and URLs use it; row ids never appear in the API. An External ID comes from another system and is only used for matching; an OPEN Code is OPEN's own. Backend: `public_code`, `public_ids.PublicCodeModel` (ADR 0008).
_Avoid_: OPEN ID, player ID, row id.

## Matches and results

**Match**:
One completed contest between two teams, with one or more game scores. Singles teams have one player; doubles teams have two. The engine needs a `match_id` unique to its source, used for duplicate protection; the backend sends the Match's OPEN Code, so a Correction gets a new one (ADR 0024). A Partner Application's own identifier for a Match is the Match's `external_id`, unique per application among Matches that are not voided (a Correction keeps it); a Match an Account submitted has none. Engine: `Match`. Backend: `matches.Match`, with its players in `matches.MatchParticipant`.
_Avoid_: game (a game is one scored unit inside a Match), result.

**Game**:
One scored unit inside a Match, such as 11-8. Must be valid for the Match's Game Format. A Match has 1 to 5 Games. Engine: `Match.games`. Backend: `matches.Game`.

**Game Format**:
How each game is scored: side-out or rally scoring, points to win, win-by margin, and an optional cap. Recorded on every Match. The backend stores the scoring type (`scoring_type`, side-out by default), points to win (`game_target`: 11, 15, or 21), the win-by margin (`win_by`: 1 or 2, 2 by default), and the score cap (`score_cap`: a score above the target where a game ends whatever the margin, none by default, #564); every game in a Match uses the same ones (decision F15). Engine: `GameFormat`.

**Match Type**:
Where the result came from, which affects its weight: `tournament`, `league`, `rec_verified`, or `self_reported`. Stored on each Match when it is recorded and never changed (ADR 0035): an Event match has its Event's kind at that time (a Correction copies the type of the Match it corrects), a Club match with no Event is `rec_verified` (none can be submitted since ADR 0021, so only one already in the Ledger or its correction), a Direct Match has the label its application sent (`tournament`, `league`, or `rec_verified`, never `self_reported`; ADR 0128), and any other match with neither is `self_reported` (ADR 0024). Engine: `MatchType`.

**Direct Match**:
A Match with no Event that a Partner Application with Direct Authority submitted (ADR 0128, #555). The application labels it with a Match Type: `tournament`, `league`, or `rec_verified`. It names a Club only while that Club gives its application a Club Application Grant (#556). During its application's Application Trial it is pending when recorded, and counts once at least one player on each team confirms it or a moderator releases it. After the trial it is confirmed when recorded (#557), unless it repeats an earlier Match that rests on its players, one the application sent or a player's report it confirmed: then it is pending, as a trial match (#558). No submission, by the application or anyone else, confirms a pending one. Its players vouch for it when a possible duplicate holds it, and so does its application out of the trial, except for a trial match. A Dispute on it ends by withdrawal, by expiry, or, out of the trial, by the application's void or Correction, never by a confirmation. A player cannot correct it. The application reads it always, and corrects or voids it only while it has Direct Authority and is out of its trial; a Correction keeps its Match Type, and is pending when the corrected Match was pending or disputed, is a trial match, or the Correction repeats such a Match. Match reads show the application's name ("Sent by"), whatever its approval is now; notices and emails never do. A platform player ID finds a player for it only through the player's own Linked App link, never an Organizer's. Backend: `apps.matches.models.direct_match_q`, `DirectMatchType`.
_Avoid_: app match, Event-less match, trusted match.

**Confirmation**:
Agreement that a reported score is correct. A self-reported Match stays pending until at least one player from each team confirms it (a player's own submission counts as their team's confirmation), or a submitter with event authority (a member, with two-factor authentication, of a verified Organizer, or a Partner Application acting for one) or a Partner Application with Direct Authority out of its trial, unless its submission repeats a Match that rests on its players (ADR 0128, #558), submits the same Match (same teams, date, and scores) on its own, not in a Submission Batch (ADR 0036), and with no external ID (so, a member's single Match: any other is recorded beside the players' report, ADR 0148), except during that Organizer's trial (ADR 0064), and except a member who plays in the Match when a Dispute on it, or on a Match in its correction chain, was settled or ended by a Correction (ADR 0130), or a Void Dispute on one of them was settled (ADR 0131), and except any application's direct submission when a Dispute in that chain was settled or ended by a Correction (ADR 0128). A Match such a submitter submits for an Event is confirmed when it is created (decision F4, ADR 0021), and so is a Direct Match its application records (ADR 0128), except during the Organizer's or the application's trial: then it is a trial match, pending until a player on each team confirms it or a moderator releases it, and no duplicate confirms it (ADR 0064, ADR 0128). A Direct Match that repeats one that rests on its players is pending after the trial too, and no moderator releases it (#558). A Club gives no confirmation. Only a confirmed Match can count. A pending Match nobody confirms is voided after 30 days by default (ADR 0013). Engine: `Match.confirmed_by`. Backend: `matches.MatchConfirmation`, one row per player's decision, and `Match.status` (ADR 0013). Moderators do not confirm a single Match (ADR 0034). Their only confirmation is a Release of pending trial matches, a trial Organizer's (ADR 0064) or those a Partner Application recorded in its trial, its Corrections left out (ADR 0128).

**Dispute**:
A participant's statement that a Match's score is wrong. A disputed Match stops counting until it is resolved or corrected, or every open dispute is withdrawn. The participant who disputed can withdraw the dispute. The Match stays disputed while any other dispute is open. After the last withdrawal it is confirmed again when it was confirmed before, and pending otherwise (ADR 0034). A withdrawn dispute still counts as that player's one dispute. For a self-reported Match, the players settle it: by withdrawal, or by a participant's Correction. For a Match with an Event, the Event's verified Organizer settles it (a member whose Player is not in the Match's correction chain or the correction, or the approved Partner Application that submitted the Match while it still acts for that Organizer), with a required reason (ADR 0034). During the Organizer's trial, and for a trial match afterwards, the Organizer does not settle it: the dispute ends by withdrawal or expiry (ADR 0064). For a Direct Match, its application, out of its trial, can end it with a required reason, by a void or by a Correction that stays pending until the players confirm it (ADR 0128, #558). Moderators do not resolve disputes (ADR 0034). A dispute nobody resolves within the dispute period (30 days by default, from the first dispute still open since the last resolution) voids the Match (ADR 0034). Each player disputes a Match at most once. Backend: `matches.MatchConfirmation` with decision `dispute`, and `withdraw` for a withdrawal.

**Void Dispute**:
A participant's statement that the Event's Organizer was wrong to void their Match (ADR 0131, #586). Only a void a member made directly, of one Match or of a whole Results File (#761), and that did not settle a Dispute, can be disputed, for 30 days, once per player. The Match stays voided meanwhile. Several players join one case. A member who may settle a Dispute on that Match settles the case, with a required reason: the void is upheld, or a new confirmed Match that corrects the voided one brings the result back, as it was (restored) or changed (corrected). A player can withdraw. A case nobody settles expires after the dispute period, and the void stands. Nobody settles the case of a trial match (ADR 0064), so it ends by withdrawal or expiry. Backend: `matches.VoidDispute`.
_Avoid_: appeal, un-void, reopen

**Correction**:
The new Match that replaces a wrong one. The wrong Match is voided, never edited, and the Correction points to it (`Match.corrects`), so the Ledger keeps both. A void with no replacement removes a Match from counting the same way. A participant can correct a pending or disputed self-reported Match, keeping the same two teams: the Correction is pending, with the corrector's confirmation, until a player on the other team confirms it. The correcting player is its submitter. A confirmed self-reported Match must be disputed first (ADR 0034). The Partner Application that submitted a Match corrects or voids it while the Event's verified Organizer still owns or grants it; the Correction keeps the application as its submitter (ADR 0090). A Correction may always keep the date played. It may change it only to a date that was within 30 days when the first Match of its correction chain was recorded (ADR 0133).
_Avoid_: delete. The backend calls making a Correction an edit (`edit_match`, `match.edit`); it never changes the stored Match.

**Submission**:
A request to add a Match through the Results API. A Submission becomes a Match in the Ledger only after it passes the submitter's permission check, validation, duplicate checks, and Confirmation. A Match played more than 30 days before OPEN received it is refused, whoever sends it and whatever its Event's dates (ADR 0133). A partner's Submission uses the open submission format (`docs/partners/match-payload.md`).
_Avoid_: upload (an upload is a batch of Submissions).

**Submission Batch**:
The Submissions one submitter sent together in one CSV upload or one bulk request. Each Match it created links to it, so a moderator, or for a Results File a member of the Event's Organizer (ADR 0154), can void the batch's Matches in one action. A Correction does not join its Match's batch. Backend: `matches.SubmissionBatch` and `Match.submission_batch` (ADR 0032).
_Avoid_: upload, import (as names for the record).

**Results File**:
A CSV results file an Organizer sent for one Event, and its report of every row: recorded, a duplicate, or failed, with the reason. Only the rows that pass are recorded, as one Submission Batch. A batch Submission never confirms a pending Match. The file itself is kept only until it is processed; the report stays. An Organizer can preview a file first: OPEN answers with the report it would give now and keeps nothing, so a preview is no Results File (ADR 0155). Backend: `matches.ResultsFile` (ADR 0036).
_Avoid_: upload, import (as names for the record).

**Flagged Match**:
A Match marked for review because it looks like a possible duplicate or an unusual submission. The same two teams can play more than once on one day, and one sender can say so: an application by two external IDs, an Organizer by two match numbers or, when their scores differ, by listing both in one Results File, a player by naming the earlier report. Then neither holds the other (ADR 0148). Nobody's word does that while one of them is disputed, or for a score that a Dispute took away. An unusual submission flag is a signal only: it holds nothing, and the Match counts as before. It marks a trusted submitter's Match that is among an Organizer's first matches since it was verified (or an application's first since it was approved), came in a large upload, or is past the submitter's daily number (ADR 0049), or takes one of its players past a daily number of matches on its date played (ADR 0052), or has the same teams, date, and scores as another Match of the same sender (ADR 0148), and names the rule that fired. The Organizer will see these flags in its flag feed (#213); moderators see only their counts in the Organizer's review and, for OPEN as a whole, on the Operations pages (#813), and enough of them, first matches flags left out, put a verified Organizer into a Re-review (ADR 0064 as amended on #394), or, on an application's Direct Matches, open an App Review (#560). A possible duplicate flag holds both Matches from counting, the flagged one and the earlier one it may repeat, until the flag is resolved or one of the two is voided. One exception: a player's report never holds a Match an Organizer or an application sent while the report is not confirmed, or when the two have the same scores: then the report is told again, one Match told twice. It never counts, holds no other Match, and cannot be vouched for against that one, until no such Match is left that is not voided (ADR 0148). A possible duplicate flag still open after the hold period (14 days by default) voids the newer Match when the earlier one is confirmed. The newer Match is usually the flagged one, but a Correction keeps its original's place while its chain keeps the same teams and date: each side counts as recorded when the first Match of its own same-teams-and-date correction chain was, so a Correction of such a Match recorded before the other one is the earlier Match. A Correction that moved a Match onto other teams or another date ranks as recorded when it was made. A Match that a confirmed player's report told first takes that report's place. A player's report that is not confirmed is not voided this way beside a trusted Match with other scores; one with the same scores is the Match voided, confirmed or not, while the trusted Match counts (ADR 0148). That ends its hold on the earlier Match, which counts again unless another open flag still holds it (ADR 0034). A hold against a pending or disputed earlier Match never ends this way. The parties end a possible duplicate hold by vouching: each Match of the flag is vouched for at its own level, a Match with an Event by its Event's verified Organizer (the actors and conflict rule that settle a Dispute), and a self-reported Match, a trial match, or a Direct Match by one player of each team (ADR 0064, ADR 0128). A Direct Match that is not a trial match can be vouched for by its application instead, out of its trial (#558). While its Organizer is in its trial, an Event Match that is not a trial match has no vouching level. Once both Matches are vouched for, the flag is resolved as approved. It is resolved too when the sender of one of them turns out to have sent both (ADR 0148). A vouch covers only the flags open when it was made, and cannot be undone. A legacy Match with a Club and no Event that no app sent directly has no vouching level (ADR 0034). Moderators do not resolve flags (ADR 0034). A resolved flag holds nothing and stays on record. Backend: `matches.MatchFlag`, one row per flag (with its `rule` for an unusual submission), so review never edits the Match, and `matches.MatchVouch`, one append-only row per vouch.

**Ledger**:
The append-only, ordered record of every counted Match. Order is date, time, sequence, then `match_id`. The Ledger is the source of truth for ratings. Engine: `ledger_order`. Backend: `played_on`, `played_at` with `played_at_utc_offset`, and `sequence` on `matches.Match`.
_Avoid_: history table, log.

## Ratings

**Rating**:
A number for one Player in one Rating Format, as the engine gives it, up to 8.0. The lowest is 0.0 under parameter set `v2`, the one OPEN uses, where a new Player starts at 3.0. Under `v1`, the set before it, it was 2.0. Ratings from two sets are in different units and are never compared (ADR 0178). OPEN stores it and calculates with it, and sends the Shown Rating made from it. Engine: `RatingState.rating`, `PlayerSummary.rating`. Backend: `ratings.RatingState`, one row per Player and Rating Format.

**Shown Rating**:
The number OPEN sends for a Rating: never below 2.0. From 2.5 up it is the Rating itself. Below 2.5 it is compressed, so players keep their order. A Rating calculated under parameter set `v1` is sent as it is. OPEN never stores it as a Rating or gives it to the engine. A Shown Change is the Shown Rating after minus the one before, each at two decimals (ADR 0170). Engine: `shown_rating`. Backend: `apps/ratings/shown.py`.
_Avoid_: display rating, adjusted rating, real rating (say Rating for the stored one).

**Rating Format**:
The kind of play a rating covers: `singles`, `doubles`, `mixed_doubles`, `doubles_men`, `doubles_women`. Only `singles` and `doubles` are Official Ratings; the other three are category formats, whose values are Category Stats. A Match in a category format also updates the overall `doubles` Official Rating. The engine computes every format (ADR 0103). Engine: `RatingFormat`.

**Official Rating**:
One of the two OPEN ratings: `singles` and overall `doubles` (ADR 0103). Only Official Ratings have Rankings. Every rating item the API returns says whether it is one (`official`). Backend: `apps.matches.models.OfficialRatingFormat`, `OFFICIAL_RATING_FORMATS`.
_Avoid_: main rating, primary rating.

**Category Stat**:
A player's value in `mixed_doubles`, `doubles_men`, or `doubles_women`. The engine computes it like a Rating, and the backend stores and shows it the same way, but it is a stat, not an Official Rating: it has no Ranking, and the API marks it `official: false` (ADR 0103). It names the player's gender division, so another Account sees it only while the gender division Privacy Setting shows the division, and a Partner never sees it (ADR 0097, ADR 0086).
_Avoid_: category rating, division rating.

**RD (rating deviation)**:
How uncertain a Rating is. Grows with inactivity and shrinks with play. Engine: `RatingState.rd`. Backend: `rd` on `ratings.RatingState` and `ratings.RatingHistory`.

**Reliability**:
A 0 to 100% score shown with every Rating, earned through OPEN matches, opponent and partner variety, and recent play. Confirmed self-reported Matches count toward it at a lower weight than the other Match Types (openpickleball/.github#14 as amended). A Player with only self-reported Matches stays below 60, however many they play: 60 or more needs at least 3 tournament, league, or rec verified Matches in the same Rating Format (ADR 0161). A value stored before this rule started can show more. A Rating that is not Established never has the Reliability Level `reliable`. It cannot be chosen or converted from another system. Engine: `reliability()`, `PlayerSummary.reliability`. Backend: `reliability` on `ratings.RatingState` and `ratings.RatingHistory`.

**Reliability Level**:
The level an app shows for a Rating's Reliability: `new` below 30, `building` from 30, and `reliable` at 60 or more once the Rating is Established, so a Rating that is not Established is never `reliable`. It labels the engine's stored Reliability and Established flag, comparing the stored value as is (ADR 0110). Backend: `reliability_level` on every rating and rating history item the API serves (a Peak Rating has none), from `apps.ratings.reliability.reliability_level`.
_Avoid_: provisional or established for a level (both mean something else).

**Reliability Path**:
The engine's estimate of what would raise a Rating's Reliability to the threshold for an Established Rating: how many more verified Matches, and about how many Matches with new people or with the same people. The counts assume that every Match is like one the engine describes (the assumed match), so an app shows them as estimates. All are 0 for an Established Rating, and either match count is null when it would take more than 1,000 such Matches or cannot be reached that way. It is guidance about the current Rating, not a value of it, so the Rating History does not have it (ADR 0163). Engine: `RatingEngine.reliability_path`. Backend: `reliability_path` on `ratings.RatingState` and on every current rating the API serves, except in a Ranking.

**Established**:
The engine's label for a Rating whose Reliability has reached the engine's threshold and whose Player has enough Matches of Match Type `tournament`, `league`, or `rec_verified` in the Rating Format. Self-reported Matches never make a Rating established on their own. Every Rating is shown with it, except a Peak Rating, and a Rating that is not established never has the Reliability Level `reliable`. The API still sends `established` and `provisional`, but OPEN's rating card and rating change email don't say "Provisional" (ADR 0167). Only established Ratings appear in a Ranking. Engine: `PlayerSummary.established`. Backend: `established` on `ratings.RatingState` and `ratings.RatingHistory`.

**Ranking**:
A list of the established current Ratings in one Official Rating (`singles` or `doubles`), best first, optionally in one region and city or of one Club's members, shown to signed-in Accounts with each player's OPEN Code, Display Name, and Reliability (ADR 0074). Ranks count only the players shown. There is no Ranking of a Category Stat (ADR 0103). A player appears only while they have not left that kind of Ranking with its Privacy Setting (ADR 0077); a player aged 13 to 17 starts out of every Ranking and cannot join one before 18, so never appears (ADR 0097). A Club's Ranking lists only players in the Club's member list (ADR 0175). It sorts the engine's stored values and computes nothing. Backend: `GET /api/v1/rankings`, `GET /api/v1/clubs/{code}/rankings`, `apps.ratings.rankings`.
_Avoid_: leaderboard, ladder, standings.

**Rating Card**:
A small page that OPEN hosts and a Partner's website can show in a frame: one Player's OPEN Code and Official Ratings, each with its Reliability level and pilot label, and when they were last updated. The visitor needs no OPEN sign-in. It shows a Player, aged 13 to 17 as well as an adult, only while the Partner Application is their **Linked App** with `ratings:read`, and only on that application's **Card Origins**. Everyone else gets one neutral card, "Rating not available" (ADR 0149). It shows Shown Ratings and computes nothing. The Partner's server asks for a signed address, good for one hour, and the page shows it with OPEN's script (ADR 0141) or an iframe. Backend: `POST /api/v1/rating-cards`, `GET /embed/v2/cards/{token}`, and `GET /embed/v2/card.js`, `apps.embed`. The first version (`/embed/v1/`) shows no rating.
_Avoid_: widget, badge, public card.

**Pilot Rating**:
The name readers see for a Rating while no OPEN rating is live: in the rating change email, on the Rating Card, in the notes of a Match Prediction and a Score Simulation, and in the app. It is any Rating the API marks `demonstration: true`. That field keeps its name because partner apps read it. It is true today and becomes false once OPEN ratings are live. A Pilot Rating can change. Confirmed Matches will count for official Ratings, which are calculated again from the whole Ledger, so the Pilot Rating itself never carries over.
_Avoid_: OPEN rating, official rating, demonstration rating (in words for readers).

**Card Origin**:
A website, as an exact origin (scheme, host, and port), that a Partner Application lists as a place its Rating Cards may show (ADR 0149). Its owner sets up to 10, with no review. Browsers refuse the card anywhere else. Backend: `partners.PartnerApplication.card_origins`.
_Avoid_: domain, allowed origin (that is CORS).

**Percentile**:
The share of the other players in an Official Rating's Ranking population whose current Rating is lower, a whole number from 0 to 100 (ADR 0109). The population is the players who could appear in that Ranking, with no area, whose Rating is not provisional, and it needs at least 20 players. A player outside it (a player not in Rankings, which includes every player aged 13 to 17 while the ranking setting is locked before 18, or a Rating that is not established or is provisional) has none, and no Category Stat has one. It is a stat, not a Rating: it counts the engine's stored values and computes nothing, and it never shows a rank or a position. Backend: `ratings.RatingPercentile`, `apps.ratings.percentiles`, `percentile` in the rating lookup.
_Avoid_: rank, position, standing.

**Community Stats**:
Charts about OPEN as a whole, shown to signed-in Accounts: how Ratings are spread, how players in each age band and each gender division are rated, how many Matches are played, and later groups by US state (ADR 0153; only the Rating spread, #723, the Ratings by age and by division, #733, each for singles and for doubles, the charts of Matches by month, weekday, and format, #722, and how often predictions came true and how often the team with the lower chance won, #735, are served yet). A chart about players counts only the players a Percentile counts, and one by age, division, or state only those who also show that detail. It never counts a player under 18. A chart about Matches counts every counted Match. Small groups are merged or hidden, counts are rounded, and a chart is released once a week or once a month, never live. The two charts about predictions can wait longer: they are released again only after 20 more Matches (ADR 0164). It is a set of stats, not Ratings, and it names nobody. The public network stats (ADR 0143) are separate. Backend: `apps/insights/disclosure.py`, the one module that turns raw counts into published charts, and `apps/insights/community.py`, which releases, withdraws, and reads them.
_Avoid_: aggregate stats, demographics.

**Group Standing**:
Where a signed-in player's own Rating in one Official Rating stands among the counted players of their age group, or of their Gender Division: top 25 percent, top half, or around or below the middle (ADR 0168). It compares the player's Shown Rating with the last released Community Stats chart by that detail, and counts nobody. It needs a group of at least 50 players, and the player must count by that chart's rules now. Only the player sees it. It is a stat, not a Rating. Backend: `apps/insights/group_standing.py`.
_Avoid_: Percentile (that one is among all players in Rankings, and an exact number), rank, position.

**Match Prediction**:
The chance that a signed-in player's team wins a match they would play in, singles or doubles, side-out scoring, as a whole percent from 1 to 99 (ADR 0146). No Match record is involved: it is asked for with OPEN Codes and a game format. The engine works it out from the players' stored current Ratings, in a small engine that holds only those players, each time it is asked; the backend computes no rating and stores nothing. It answers only when every player is one whose Ratings the player can already see, and gives the same 404 as an unknown OPEN Code otherwise. When a player has no Rating in the format, there is no percent and that player is named. When every player has a Rating but one of them comes from another engine or config than the loaded one, it answers 503. It is an estimate from ratings that are not final, not a promise. Engine: `RatingEngine.predict_win_probability`. Backend: `GET /api/v1/me/match-prediction`, `apps.ratings.predictions`.
_Avoid_: forecast.

**Score Simulation**:
What one finished score would do to a signed-in player's own singles or doubles Rating, side-out scoring, asked for with OPEN Codes, a Match Type, and the score of each game (ADR 0160). No Match record is involved. The engine records the made-up match on a copy of the Engine Snapshot that is thrown away; the backend computes no rating and stores nothing. It gives only that player's change, and a win can lower it. It answers only when every player is one whose Ratings the player can already see, and gives the same 404 as an unknown OPEN Code otherwise. There is no change when a player has no Rating in the format, or when the match would not count. It is an estimate from ratings that are not final, not a promise. Engine: `RatingEngine.from_snapshot`, `RatingEngine.record`. Backend: `GET /api/v1/me/rating-simulation`, `apps.ratings.simulations`.
_Avoid_: what-if, projection.

**Seed**:
A Player's starting Rating before any OPEN matches: the engine's default in singles and doubles, never a rating from another system (ADR 0150). A Category Stat starts from the Player's doubles Rating when they have one.

**Estimated Rating**:
What a Player thinks their own rating is, from 2.00 to 8.00, asked once at signup and optional (ADR 0150, #862). The Player may remove it later, never change it. It is not a Rating and never a Seed: nothing that rates, ranks, or replays reads it. Only the Player sees it, except that the maintainer has it in the private files of a scoring Evaluation Export.
_Avoid_: self-rating, seed, external rating.

**Replay**:
Rebuilding all Ratings from Seeds plus the full Ledger as of a date. Same Ledger, Seeds, config, and date always give the same result. Replays run on a published schedule and produce the authoritative Ratings. The backend replays the whole Ledger when what counts changes (a void, correction, dispute, hold, or release of a Match, or a Match a Live Update cannot apply), and quick successive changes share one Replay. A Player left with no counted Match in a Rating Format loses that Rating. Engine: `replay()`. Backend: `apps.ratings.services.replay_ratings`, asked for through `ratings.RatingReplayRequest` (ADR 0028). `manage.py recompute_ratings` runs the same Replay on demand, with a dry run (ADR 0058). The backend also runs the scheduled Replay on the engine's published schedule when it is due, so inactive Players' Reliability moves forward: `apps.ratings.services.decay_reliability` (ADR 0060).

**Replay Info**:
The provenance stored with every Replay: as-of date, config version, config fingerprint, and match counts. Engine: `ReplayInfo`. Backend: `ratings.RatingReplay`, with the engine and spec versions.

**Live Update**:
A rating change applied when a Match arrives, between Replays. Live Updates are provisional and labeled with how many have occurred since the last Replay. Engine: `RatingEngine.record`, `RatingState.live_updates_since_replay`, `PlayerSummary.live_updates_since_recalculation`. Backend: `live_updates_since_recalculation` and the `provisional` property on `ratings.RatingState`; the `apps.ratings.tasks.update_ratings_for_match` task applies one when a Match is confirmed (ADR 0027). A Match played before a player's last match is late: it is not applied live and waits for a Replay.

**Match Update**:
What the engine reported for one Match in one Rating Format: the share of the points it expected team A to win, the share it rated team A on, team A's chance to win, and each Player's Rating before and after. A category doubles Match usually has two, its own and overall doubles. OPEN keeps them for the current Ledger only: every Replay replaces them all, and a Live Update adds those of its Match, provisional until the next Replay. They are worked out from the Ledger and are not part of it. A signed-in player sees their own results against what their Rating predicted, in singles or doubles and with each named doubles partner, their Upsets, their best wins, their results by Rating Gap, their Match Map, and how each of their own Matches changed their Rating and why from them. Other players see only the change from the Live Update, from the Rating History (ADR 0166). Engine: `MatchUpdate`, `replay_with_updates`. Peak Ratings come from them too, and so do the live predictions and the upset rate in Community Stats, which name nobody. Backend: `ratings.MatchUpdate`, `apps.ratings.own_matches`, `apps.ratings.match_changes`, `apps.ratings.explanations`, `apps.ratings.peaks` (ADR 0162).
_Avoid_: rating change (one Player's `delta`), Rating History (what OPEN showed over time).

**Engine Snapshot**:
The rating engine's whole state, saved after each Live Update that changes a Rating and after each Replay, so the next Live Update continues from it. A Score Simulation reads it and never changes it. It holds every rated Player's state by OPEN Code, the processed match ids, and the history the engine's own rules need. One per parameter set. Engine: `RatingEngine.to_snapshot`, `RatingEngine.from_snapshot`. Backend: `ratings.EngineSnapshot` (ADR 0027).
_Avoid_: checkpoint (a Replay's saved state may use the same row, but the term is Engine Snapshot), cache.

**Engine Dataset**:
A de-identified copy of the counted Matches, made for one approved volunteer to test and improve the rating engine or the Rating Spec. Each Player is a random code made for that copy, and every date is moved by the same secret number of days. It is still personal data, is never published, and is deleted within 90 days. Backend: `apps.ratings.engine_dataset`, written by `manage.py export_engine_dataset` (ADR 0144).
_Avoid_: anonymous data, public dataset, data export (a player's copy of their own data), Evaluation Export (the maintainer's own, with OPEN Codes).

**Evaluation Export**:
The maintainer's private files of the counted Matches (without those of a Player removed for being under 13), with OPEN Codes and real dates, that `openpickleball/evaluation` reads to check how well ratings predict Matches. An export for scoring also holds those Players' Estimated Ratings. It is identifiable personal data, is never shared or published, and is kept at most 18 months. Backend: `apps.ratings.evaluation_export`, written by `manage.py export_evaluation_data` (ADR 0157).
_Avoid_: Engine Dataset (a volunteer's de-identified copy), data export.

**Rating History**:
The append-only record of every change to a Player's Rating in one Rating Format, with what caused it: a Live Update from one Match, or a Replay. A Replay that no longer produces a Rating removes it, with a `removed` row that keeps the removed values. Each other row holds the Rating's values after the change and the engine and spec versions that produced them. Backend: `ratings.RatingHistory`.
_Avoid_: audit log (each change also records an Audit Event, a different thing).

**Peak Rating**:
A Player's highest Rating in one Rating Format right after a counted Match that left them with a Reliability of 60 or more, with the Reliability it had then. With no such Match there is no Peak Rating: not enough reliable Matches yet, not a low Rating. The window peak is from the Matches played in the last 12 months, and is the one OPEN recommends to organizers who check divisions. The Lifetime High is from such a Match of any date, a stat for a profile. Only a Replay's Match Updates count, so a new Match can set one only after the next Replay, and nothing of a voided or corrected Match stays in one. OPEN applies no division rule. Backend: `apps.ratings.peaks`, with the minimum as `minimum_reliability` (ADR 0079).
_Avoid_: best rating, calling a window peak a lifetime high.

**Player Stats**:
A Player's record in each Rating Format, from the Matches that count: matches, wins, losses, games, and points, and in doubles formats the mean Shown Rating of their partners and opponents now. Plain counts and means of stored scores and Ratings, never engine math. Shown to others by the stats Privacy Setting, and to them only in singles and overall doubles (ADR 0073). A Player's partner records (matches, wins, and losses with each doubles partner) and head-to-head record against one opponent (overall, singles, and overall doubles) are part of their stats too, never split by doubles category, and shown to others only when the stats Privacy Setting shows them (for a head-to-head, both players' settings, ADR 0097). The two players of a head-to-head always see it, whatever either one's settings, while the other's Account is active (ADR 0078). Here a partner is a doubles teammate, not a Partner. Backend: `apps.ratings.stats.player_stats`, `apps.ratings.records`.
_Avoid_: rating breakdown (stats do not explain the engine's calculation).

**Personal Insights**:
What a signed-in player sees about their own counted Matches, and nobody else's: the matches played on each day, and in singles or doubles their close games (games won by 1 or 2 points), comebacks (best of 3 or 5 Matches won after losing game 1), deciding games (the last game of a best of 3 or 5, level before it), points won and lost, streaks (runs of wins or losses in the Ledger's order; a Match with equal games won ends a run), and how many different partners and opponents they played (#725, #726, #784), a Season Recap (#737), a Month Recap or an Event Recap (#782), their Milestones (#785), their Frequent Opponents (#783), their Upsets, best wins, and results by Rating Gap (#731), and their Match Map (#786). Their Group Standings (#738) compare their own Shown Rating with a released chart. The others are plain counts of stored results and scores, worked out on request and never stored; no Rating is read, except the stored ones a Season Recap or a Month Recap shows and the Match Updates behind Upsets, best wins, Rating Gaps, and the Match Map. Each of these shows plain counts until it reaches its minimum, except Frequent Opponents, which lists nobody until then. Backend: `apps/insights`.
_Avoid_: clutch (close games measure results, not nerve), analytics.

**Season Recap**:
A signed-in player's own counted Matches of one calendar year, singles and doubles together, by the date played: matches, days played, longest run of wins, close games, and how often they played with their most frequent partner, who is never named. From 5 Matches it also shows their singles and doubles Shown Ratings before and after the year, with no difference worked out between them (#737). Backend: `apps/insights/recap.py`, `apps/ratings/year_ratings.py`.
_Avoid_: rating change for the year (it shows two Ratings).

**Month Recap**:
A Season Recap's numbers for one calendar month, by the date played. From 3 Matches it also shows the player's singles and doubles Shown Ratings before and after the month (#782). Backend: `apps/insights/recap.py`, `apps/ratings/year_ratings.py`.
_Avoid_: rating change for the month (it shows two Ratings).

**Event Recap**:
A signed-in player's own counted Matches recorded under one Event, whatever their dates, with a Season Recap's counts and the Event's name. It never shows a Rating. An Event with no counted Match of the player is answered like one that does not exist (#782). Backend: `apps/insights/recap.py`.
_Avoid_: event results, standings (it covers one player's own Matches).

**Milestone**:
A fixed step a signed-in player reached in their own counted Matches, singles and doubles together: a number of matches, wins in a row, different partners, or different opponents. Its date is the date played of the Match that reached it, in the Ledger's order. Worked out on request and never stored, so it goes away, or moves to a later Match, when a Match it rested on stops counting. Shown to that player only, and never names anyone else (#785). Backend: `apps/insights/milestones.py`.
_Avoid_: badge, achievement, level, points (nothing is awarded or ranked).

**Frequent Opponent**:
A player a signed-in player met on the other team in at least 3 of their own counted Matches, singles and doubles together, among the 10 they met most. Shown to that player only, with the same head-to-head record the stats give and the date they last met, and ordered by matches, never by wins. Opponents whose Account is inactive or deleted are merged into one item with no name of their own (ADR 0078, ADR 0139, #783). Backend: `apps/insights/opponents.py`.
_Avoid_: rival, nemesis, toughest opponent (nothing is judged or ranked).

**Upset**:
A counted Match won by the team that had under a 40 percent chance to win, by the chance in its Match Update. Exactly 40 percent is not one. A signed-in player sees those their own team won and lost (#731). Backend: `apps/insights/highlights.py`.
_Avoid_: surprise, lucky win (the engine says how likely it was, not why it happened).

**Rating Gap**:
The other team's Rating minus the player's own team's, both just before a counted Match, from its Match Update. It uses the stored Ratings, not the Shown Ratings. A doubles team's Rating is the plain mean of its two players'. It sorts a signed-in player's own Matches into five fixed groups, from much lower to much higher (#731). Backend: `apps/insights/highlights.py`.
_Avoid_: win chance (the engine gives that, and it is not worked out from the gap).

**Match Map**:
A signed-in player's newest counted Matches in singles or doubles, at most 200, each with its date, its result, and the other team's Shown Rating just before the Match, from its Match Update. For a doubles team it is the plain mean of its two players'. It does not hold the player's own Ratings, lists nothing under 5 Matches, and never names anyone else (#786). Backend: `apps/insights/match_map.py`.
_Avoid_: location map (it shows no place), Rating History (how the player's own Rating changed).

**Frozen**:
The engine's label for a player in a Match dated on or before an external rating they started from. OPEN takes no external rating, so no player is Frozen (ADR 0150). Engine: `MatchResult.frozen`.

**Clamped**:
A player whose change was cut short by the rating floor or ceiling. Engine: `MatchResult.clamped`.

**Shadow Mode**:
Running the engine on real results without publishing or relying on its Ratings. OPEN is in shadow mode until validation results are published and the governing board is seated.

## Records

**Audit Event**:
One recorded sensitive action: who did it (an Account, a Partner Application, both, or nobody), what it changed (the target), the values before and after (for an identifying personal data field, only its name, ADR 0009), and a reason. Audit Events are append-only. They record moderation, manual edits, every Match status change (confirmation, dispute, dispute withdrawal, void, expiry, and correction), account security changes, privacy changes, a player's own profile changes, Organizer verification, Event creates, changes, and deletes, changes to Organizer Members, Club Roles, and the three kinds of grant, and partner application requests and decisions; they are not part of the Ledger and never feed ratings. Backend: `audit.AuditEvent`.
_Avoid_: log entry (Django's admin `LogEntry` is a different thing), history.

## Governance terms

**Rating Spec**:
The published, versioned definition of how OPEN ratings are calculated. Only the governing board changes the official spec.

**Pilot Spec**:
The published, exact method behind the pilot ratings, such as `pilot-1`: the engine version, the parameter set, which Matches count, and the shown rating. It is not an official Rating Spec, and the governing board has not approved it. It never changes once published: a new method gets a new Pilot Spec. Each one is a tag in `openpickleball/rating-spec`. Backend: `OPEN_RATING_SPEC_VERSION`, sent as `spec_version` (ADR 0181).
_Avoid_: draft spec, release candidate, version 1.0.

**Conformance**:
Meeting the board's published requirements for showing an OPEN rating. Only conforming tools may display one.
