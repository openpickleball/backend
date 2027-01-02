# 0064. Vetting Organizers and Partner Applications

- Status: Proposed
- Date: 2026-11-28
- Amended: 2026-11-28, by the maintainer's decisions on #372 (see Organizer verification)
- Amended: 2026-11-28, by the maintainer's decisions on #373 (see Automated checks)
- Amended: 2026-11-29, by the maintainer's decisions on #394 (see Stale requests and re-review)
- Amended: 2026-11-30, by the owner's decisions on #29 (see Partner Application approval)
- Amended: 2026-12-01, by the owner's decisions on #430 (see Partner Application approval)
- Amended by: [ADR 0180](0180-ai-assistants-are-their-own-kind-of-application.md) (#942: an AI assistant is approved with no Scope Set, and only a moderator, before the first approval, says that an application is one)
- Amended: 2026-12-18, by the owner's decision on #674 (the form asks for two attestations, no longer for one about players under 13; see Organizer verification)
- Amended: 2026-12-19, by issue #687 (an Organizer admin can withdraw an open request, and a verify after that names the request the moderator read; see Withdrawing a request)
- Amended: 2026-12-27, by issue #889 (an admin can close an Organizer, so requests and evidence checks are also limited per Account; see Withdrawing a request)
- Amended by: [ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md), amendment for issue #678 (a third Scope Set, `results_only`, and how an application moves between two sets that do not hold each other)
- Amended by: [ADR 0114](0114-where-the-partner-sandbox-runs.md) (#74: the sandbox check gate is deferred until the sandbox is hosted; until then a local check's report is advisory)
- Amended by: [ADR 0102](0102-stable-409-codes-and-the-verification-request-form.md) (#470: the Organizer's admin members with MFA read the open request's form, whether it names a website, and the website host)
- Amended by: [ADR 0128](0128-approved-apps-submit-matches-directly.md) (#553: direct authority is a separate approval stage by two different moderators; an app's trial starts at its direct authority approval, has its own settings, and is kept across unsuspension; revoking voids its trial matches still pending; flags on its direct matches open an app review; direct authority lets an approved app submit without a verified Organizer)
- Amended by: [ADR 0132](0132-a-players-age-and-what-partners-see.md) (#563: the partner sharing rules say OPEN shares a player's age and gender division only when that player allowed it through Log in with OPEN)
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: the owner can change an application's `card_origins`, the sites that may show its rating cards, after registration, with MFA and no review)
- Amended by: [ADR 0184](0184-email-moderators-when-a-review-opens.md) (#977: the flags are counted every 15 minutes, and moderators get an email about each open Re-review)
- Amended by: [ADR 0185](0185-suspend-an-application-when-its-owner-stops-being-an-admin.md) (an application is suspended, with no moderator, when its owner stops being an admin of the owning Organizer)

This amends [ADR 0010](0010-partner-application-model.md) (approval review rules), [ADR 0013](0013-match-confirmation-and-changes.md) and [ADR 0021](0021-organizers-are-the-trusted-submitters.md) (a new Organizer's matches are created pending during its trial), [ADR 0041](0041-recorded-match-notices.md) (a trial match's notice asks the players to confirm it), [ADR 0049](0049-flag-unusual-submissions.md) (the trial is the hold that the `first_matches` rule does not apply), and [ADR 0054](0054-organizer-self-service.md) (the Verification Request becomes a structured form).

## Context

A verified Organizer is OPEN's only trusted submitter (ADR 0021). Its matches count as soon as they are recorded, whether a member uploads a CSV file (ADR 0036) or an approved Partner Application submits them for it. So who gets verified decides who may move ratings (hard rule 8).

Today an Organizer's admin asks for verification with one free-text statement (ADR 0054), and a moderator decides from that. A newly verified Organizer's matches count at once. If the verification was wrong, the Organizer can record fake results between real players, whose OPEN player IDs are easy to find. The players get a notice (ADR 0041) and can dispute, and a moderator can void the matches in bulk, but only after the ratings moved. The `first_matches` rule (ADR 0049) sees a new Organizer's first matches and holds nothing, because a flag that holds would be a penalty with no appeal.

Partner Application approval (#29) has no written review rules yet. Some applications belong to one Organizer. Others are platforms that serve many Organizers through Organizer Application Grants (#231).

## Decision

### Two gates

- **Organizer verification** asks whether this is a real group that runs real events, and who answers for its results. Every Organizer passes it before it may record a trusted match, whether it uploads CSV files, uses a platform, or builds its own integration.
- **Partner Application approval** (#29) is a technical review of software that acts for verified Organizers. It never replaces Organizer verification.
- A platform serving many Organizers has no submission authority of its own. It submits only for verified Organizers that granted it (ADR 0021, #231). Each of those Organizers passes the first gate.

### Organizer verification (#372)

- The Verification Request becomes a structured form: a public website or social page, one or more public event listings, expected events and matches a month, how the Organizer will submit, the Clubs it runs events for, a short note, and attestations (honest results, no players under 13, OPEN may void its results and unverify it).
- The form never asks for a phone number, a street address, an ID document, or payment (ADR 0009, the charter). OPEN uses no third-party identity checks.
- Two evidence levels. **Strong:** the Organizer proves it controls a domain or website, and gives a public event listing. **Basic:** a public event listing and Club grants only. A moderator may verify on either. Basic evidence gets a longer trial, because the trial, not the form, is what protects ratings.
- A moderator verifies, with a reason, and is never a member of the Organizer (already the rule). The verification records which evidence level the moderator accepted.
- Amendment (#372, the maintainer's decisions and correction): evidence comes only from an open Verification Request, and a verify with none is refused, staff included. Strong also meets basic, so it too needs a public event listing and a current grant from a Club the request names. Strong is accepted only with a passed domain or website control check, which #373 adds, so until then only basic can be accepted. A basic verification's trial is at least `ORGANIZER_TRIAL_DAYS_BASIC` days (default 90), and the match count is the same for both levels.
- Amendment (#674, the owner's decision): the form asks for two attestations: honest results, and that OPEN may void the Organizer's results and unverify it. The one about players under 13 is gone.
  - It protected nothing. An Organizer can name only existing Players, and every path that creates a Player refuses anyone under 13 (ADR 0017). A player under 13 can appear in results only after giving a false birth year and month at signup, and a moderator's removal of their personal data handles that (ADR 0059). The checkbox also read as if OPEN expects Organizers to check players' ages, which it does not. The age checks and the removal do not change.
  - The API still accepts `attests_no_players_under_13` in the request body and ignores it, whatever its value, so an app that sends it keeps working. It is optional and marked deprecated in the OpenAPI document, and it is stored and returned nowhere. A later change drops it, once the app no longer sends it. Any other unknown key is still a 422.
  - The column is dropped with its stored values, which nothing reads any more. `migrate` runs while the old release still serves, so until the new release takes over, every query of the old one that loads or adds a verification request fails: the request operations, its admin, a moderator's question, a verify, the evidence checks, the data export of an Account that submitted one, and the daily close of unanswered requests (which tries again the next day). A rollback to an earlier release fails the same way unless the migration is reversed, and reversing it sets the attestation to false on every request, so an earlier release then refuses to verify on them. Accepted: OPEN has no real players yet, requests are rare, and the window is minutes.

### Automated checks (#373)

- A program gathers evidence for the moderator: domain or website control through a token published as a DNS TXT record or a file under `/.well-known/`, whether each event listing answers and is on the Organizer's domain, earlier Organizers with the same domain or members that were refused, unverified, or reported, and which named Clubs have granted the Organizer.
- Stale requests close after a set number of days. A verified Organizer goes back into the review queue when it adds an admin member or its unusual submission flags pass a threshold. (Not part of #373: the amendment below moves both to a follow-up issue, #394; see Stale requests and re-review.)
- No check verifies, refuses, unverifies, or closes a request for a reason of its own judgment. A person makes every approve, reject, and revoke decision, with a reason and an Audit Event.
- Amendment (#373, the maintainer's decisions):
  - The checks run when a request is made and when an Organizer admin asks again, limited per Organizer per hour. There is no schedule. An admin reads the request's token and the check states through the API.
  - The domain is the host of the request's website. No website means no domain check, so only basic evidence. Domain control needs that exact host, with no public suffix list. The TXT record is `_open-verification.<host>` and the file is `/.well-known/open-verification.txt`, each holding `open-verification=<token>`. An event listing is on the Organizer's domain when its host is that host or a subdomain of it.
  - The TXT lookup uses dnspython from PyPI, with the system resolver only and a fixed timeout and lifetime from settings, never a resolver named by input.
  - The shared outbound client stays `https` only with no redirects (ADR 0065). An `http` link or a redirect is a failed result with a plain reason, and a redirect target's host is shown only when it is public.
  - The submitting admin's verified primary address on the website host is shown to the moderator as information only. It never sets the domain check.
  - Repeat applicants are information only. "Refused" is a request closed by a moderator, "reported" is any Organizer Report ever, "unverified" is any unverify, "same members" are current members plus past members the Audit Events record, and "same domain" is matched against other requests' website and event link hosts.
  - A check run records one `organizer_verification_request.check` Audit Event (no actor, only the two check states), besides the request's `.create` and `.close` from ADR 0054. A run that checks nothing records none.
  - Stale request closing and re-review are not part of #373. They move to a follow-up issue, which first adds a way for a moderator to ask for information.

### Stale requests and re-review (#394)

The maintainer's decisions on #394, and the details the implementation set:

- A moderator asks an open request's Organizer a question (a Moderator Question): a note of 1 to 1000 characters, by the request note's rules. The moderator is never a member of the Organizer. A request has at most one open question. The question records an Audit Event with the times only, never the note. Each active admin gets an email that a question was asked, with the answer-by date and time in UTC and no quote of the note (an email quotes no text another person wrote). The admins read the note through the API.
- An admin answers only by updating the request's form, through a new update operation. It needs the step-up second factor (ADR 0057), counts the existing hourly check limit per Organizer, and is allowed only while a question is open. Any accepted update answers the question. There is no free-text answer. A new website or new event links reset the check states, so a passed domain check never carries over to a new website, and the checks run again. The update records the changed field names, never their values, and the two check states before and after when it reset them.
- A request closes on its own only when its open question went unanswered for `ORGANIZER_VERIFICATION_REQUEST_DAYS` days (default 14), counted from the question. The close has no actor and rule `unanswered`, and each admin gets an email. A request no moderator asked about never closes on its own.
- A verified Organizer, trial included, gets a Re-review when an admin member is added through self-service (an accepted admin invite, or a promotion to admin), or when the flag check, every 15 minutes (daily before #977), counts `ORGANIZER_REREVIEW_FLAG_COUNT` signal flags (default 3, `first_matches` flags left out) on its Events' matches within `ORGANIZER_REVIEW_WINDOW_DAYS`. Flags count only since its current verification and since its last re-review closed, so a cleared re-review does not open again on the same flags. A staff change in the admin opens none: staff are trusted (a known limit).
- At most one re-review is open per Organizer. A trigger while one is open opens no second. Flags that reach the threshold while one for an added admin is open are stored on it, once, and told (#977, ADR 0184). Any other trigger while one is open does nothing. A moderator clears one with a required reason, and unverifying the Organizer closes it in the same transaction with the unverify's reason. Opening one sends nothing. The next flag check emails the moderators who may act on it, and the Organizer is not told (#977, ADR 0184). A re-review changes nothing else: no Organizer, Match, flag, or rating field, and no authority.
- One daily scheduled task closes stale requests, and another counts the flags every 15 minutes (#977). Each change is checked again under its lock, so both are safe to run twice. Every status change records an Audit Event, and none holds a value of a field that may name a person.
- The Operations page counts open questions, overdue questions, and open re-reviews. The request admin's checklist shows the open question, and the Organizer page's review section shows the open re-review.
- This amends [ADR 0049](0049-flag-unusual-submissions.md): the signal flag count also opens a Re-review. It also adds the update operation to the step-up list of [ADR 0057](0057-organizer-and-club-admin-security.md).
- Known limit: the data export shows each request the Account submitted, as it stands now. Edits another admin made to answer a question appear there, and that admin's own export does not list the request.
- The count leaves out `first_matches` flags (the maintainer's decision). The decision counts unusual submission flags, and a `first_matches` flag marks each of a new Organizer's first matches since verification, which the trial already holds. It is a trial marker, not an unusual submission. Counting it would open a Re-review for every new Organizer after its third match.

### Withdrawing a request (#687)

Before this, an admin who sent a request by mistake, or with a mistake in it, had to wait for a moderator to close it.

- Any admin member with MFA can withdraw the open request, not only the one who sent it, with the same step-up as sending one (ADR 0057). It works with or without an open question. A question left open needs no answer and sends no email.
- The request is closed, never deleted. Its close event names the admin, the rule `withdrawn`, and a fixed reason. Nothing about verification changes, and the Organizer can send a new request, which gets a new token.
- A request still never closes on its own unless its question goes unanswered. A withdrawal is an admin's own act.
- New requests are limited per Organizer per day (`API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY`, default 5), because withdrawing and sending again would otherwise give moderators new requests without end. Since #889 an admin can close an Organizer and create another, so the same limit times `ORGANIZER_CREATE_LIMIT_PER_ACCOUNT` also applies per Account: what one Account could send before for the Organizers it may create. An Account that is an admin of more Organizers than that, through invites, shares this limit across them. The hourly limit on the evidence checks has the same second count. A request refused before the count spends nothing: for the form, the actor, the step-up, a verified Organizer, or a request already open. One that passes those checks and then loses a race does count: of two sent at the same moment both can count and one gets the 409, and so does one whose named Club is deleted in between. Accepted: the race is rare and costs the Organizer one request of that day.
- The moderator checklist shows how many earlier requests the Organizer withdrew, so withdrawing to avoid a question is visible. It changes no evidence level. A withdrawal is not a refusal, so it does not make the Organizer a repeat applicant.
- A verify names the request the moderator read. Without this, an admin could withdraw the request a moderator had just read and send another with other links and Clubs, and the verify would land on evidence nobody read (hard rule 8). So `verify_organizer` takes `reviewed_request`, the request's row id, which the request's admin page shows as its request number and the verify action takes as an optional input. Under the Organizer lock, a number that is not the open request's is refused, and so is no number when the Organizer withdrew an earlier request. Nothing is filled in for the moderator, since a number the page supplied would prove nothing about what they read. An Organizer that never withdrew a request needs no number, so the usual verify has no extra step.
- Known limits, from before this change. An admin can answer a Moderator Question by updating the same request, and can rename the Organizer while it is unverified. A moderator is not told of either when it happens between reading and verifying, and the request number does not change. And when no request was withdrawn, but the one a moderator read closed another way (another moderator closed it, or its question went unanswered) and an admin sent a new one, a verify with no number lands on the new request. A moderator can always give the number to rule that out.
- The Organizer's other admins get no email about a withdrawal. They see that no request is open.

### A trial for every new Organizer (#371)

- While an Organizer is in its trial, a match recorded for one of its Events is created pending, not confirmed. It counts once at least one player on each team confirms it. The Organizer and its applications cannot confirm it alone, and an exact duplicate from them does not confirm it.
- A moderator may release a trial Organizer's batch, or its matches since a date, with a reason and an Audit Event. The `moderates` rule applies: a moderator never releases a match they played in. This covers the time before launch, when few players will confirm. Amended 2026-12-15 (#646): a pending match expires 30 days after it was recorded, so a release must come within that time (ADR 0013).
- The trial ends when the Organizer has 25 matches confirmed by players or released and 30 days have passed since its current verification, with no open dispute and no open duplicate hold on its matches. Both numbers are settings. Unverifying and verifying again starts a new trial.
- The trial applies to every new Organizer in the same way. It is not a penalty for something a flag found, so it needs no appeal, and it does not change ADR 0049's rule that a flag holds nothing.
- A trial match's notice asks the players to confirm it, in place of the ADR 0041 notice that a match was recorded.

### Partner Application approval (#29, #74)

- Approval stays a moderator action (ADR 0010), with a reason and an Audit Event. The approver is never a member of the application's owning Organizer.
- An application is eligible for approval only with an owning verified Organizer, or as a platform acting only through grants, with HTTPS redirect URIs, scopes limited to those it declared, a security contact address, and acceptance of the partner sharing rules.
- It must first pass a scripted sandbox check (#74): submit matches, handle a 409 and a 429, and refresh its token. A pass makes it eligible. It never approves it.
  - Deferred by ADR 0114 (#74): the sandbox runs on the partner's own machine for now, and a local run proves nothing to production. Until a hosted sandbox exists, approval does not depend on the check; the owner may attach the local check's report, which moderators treat as advisory.
- A platform serving many Organizers needs approval by two different moderators.
- Amendment (#29, the owner's decisions of 2026-11-30):
  - #29 ships approval without the sandbox check gate. #74 adds it, as a further approval rule. (Deferred by ADR 0114 until the sandbox is hosted.)
  - Approval for production sets `is_sandbox` to false. An unapproved application gets no token; sandbox tokens for unapproved applications come with #74. (ADR 0114: no production application gets a sandbox token; sandbox credentials come only from a sandbox deployment.)
  - An application with no owning Organizer is a platform. A first moderator records a first approval, with an Audit Event. A second, different moderator, naming the same Scope Set, completes it, while the first moderator still may review it; otherwise the second approval is refused: a moderator rejects the first approval, then the review starts again. Only then are `approved_at`, `approved_by`, and `scope_set` written. An Organizer-owned application is approved by one moderator.
  - The approver is never the application's owner Account, nor a member, in any role, of its owning Organizer. The same rule covers every review action.
  - An application records its purpose, a security contact address, when the partner accepted the sharing rules, and the Scope Set it requested. Approval needs all of them, an owner Account that is active and has MFA, an owning Organizer that is verified (if any), and https redirect URIs. It grants only the requested Scope Set or a narrower one.
  - On an approved application, approval only widens the Scope Set. Moving from read-only to submitter goes back to review, with two moderators for a platform, and the application keeps its current set meanwhile. A narrower set is set with "set Scope Set", which also fills the empty set of an application approved before #28. Both need a reason.
  - Suspension can be undone; revocation is permanent. Both end every token at once (access tokens, grants, and ID tokens deleted, refresh tokens revoked) and block new ones. Unsuspending needs the approval rules for the current set, and ends every token again, so a token stored by a request that raced the suspension never works. A rejection records a reason, and the owner may ask again.
  - Each action records one Audit Event: `oauth_app.approve` (with the stage: single, first, or final), `oauth_app.reject`, `oauth_app.suspend`, `oauth_app.unsuspend`, `oauth_app.revoke`, or `oauth_app.scope_set`.
  - Self-serve registration, the production access request (`oauth_app.request`), the limit on applications per Account, and the approval email are #430.
- Amendment (#430, the owner's decisions of 2026-12-01):
  - An Account with a verified login address registers an application it owns, as a confidential client that uses client credentials, with https redirect URIs optional. It gets the client secret once; OPEN stores only its hash. An Account may own at most `PARTNER_APPLICATIONS_PER_ACCOUNT` (default 5) applications that are not revoked. A new application starts unapproved, in the sandbox, and gets no token until approved.
  - Registration may name an owning Organizer, only from an admin member who may manage it (with MFA and no New Member Hold), and only if the Organizer is verified. Without one, the application is a platform.
  - The owner asks for production access with a separate request, which needs MFA and records `oauth_app.request`. The request is stored (`production_requested_at`). Approval and widening are allowed only while a request is open. An approval closes it (a platform's first approval keeps it open), and so do a rejection and a revocation. A rejection is also accepted on an approved application with an open request, to refuse a widening. Unsuspending needs no request: it restores the current Scope Set.
  - The request may raise the requested Scope Set from read-only to submitter, which goes back to review (a platform's pending first approval is cleared), and never narrows it. The owner cannot edit registration data after registration: there is no operation for it (except for the card origins since ADR 0149). Staff keep the admin's existing edits: the requested Scope Set, the owner and Organizer before review (#29), and the purpose and security contact only while empty.
  - `approve_application` sends the approval email after commit, through the email queue, on an approval only (not a platform's first approval), to the owner's login address, for the first approval and for a widening.
  - A self-registered application's owner Account is kept, cleared, at Account deletion, like any owner's (ADR 0048), so it cannot be hard-deleted. Deletion also closes the application's open request.
- Amendment (#430, the owner's decisions of 2026-12-01 on the open questions of PR #448):
  - The owner's admin membership of the owning Organizer (admin role, active, MFA, no New Member Hold) is checked again, under the Organizer's lock, at the production access request and at approval. An owner who no longer administers it cannot request production access (409), and the application cannot be approved, or unsuspended, for it.
  - Naming an owning Organizer at registration gets ADR 0057's protections: a recent second factor step, a security notice to the Organizer's other admins, and an `oauth_app.register` Audit Event holding only the Organizer's OPEN Code and the requested Scope Set. A platform's registration gets none of them.
  - The refusal of a stale platform first approval says that rejecting closes the request and the owner asks again, since a rejection closes the request.
  - At Account deletion, an application's name is cleared only when it was never approved. An approved application keeps its name, even after a revocation.
  - Applications made before this change start with no open request. Their owners request production access before approval.

## Consequences

- A wrongly verified Organizer cannot move ratings with fake matches until players on both teams confirm them or a moderator releases them.
- During the trial the Organizer cannot settle disputes or vouch on any of its Event matches, and it never can for its trial matches, since settling a dispute as confirmed is confirming alone. Its players vouch for a trial match's holds as for a self-reported match. A dispute on any of these matches ends by withdrawal or expiry, and a hold on one of its Event matches recorded before this verification ends by a void or the hold period.
- A new Organizer's results count later than today, and before launch a moderator must release most of them by hand, within 30 days of their recording, before they expire (ADR 0013, #646, amended 2026-12-15).
- Moderators review structured evidence that a program has already checked, so reviews are faster and more alike.
- A grassroots Organizer with no domain can still be verified. It waits longer in its trial.

## Alternatives considered

- **One form for Organizers and applications.** Rejected: they answer different questions. A platform runs no events, and an Organizer's own integration is still only as trusted as the Organizer.
- **Hold matches when the `first_matches` flag fires.** Rejected: a flag that holds is a penalty with no appeal (ADR 0049). A trial that applies to every new Organizer is not.
- **A trial released only by moderators.** Rejected: it does not scale after launch, and players are the best check on which matches they played (ADR 0041).
- **Automatic verification when every check passes.** Rejected: verification decides who moves ratings (hard rule 8), so a person decides.
- **Third-party identity checks.** Rejected: they collect personal data ADR 0009 does not allow, and they usually cost money.
- **Maintainers, not moderators, approve applications.** Not adopted: ADR 0010 and #29 already give approval to moderators, and OPEN has no maintainer role in the code. The two-moderator rule for platforms covers the larger risk.
