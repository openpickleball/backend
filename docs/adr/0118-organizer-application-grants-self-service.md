# 0118. Organizers grant a platform's application themselves

- Status: Accepted
- Date: 2026-12-06
- Amended by: [ADR 0128](0128-approved-apps-submit-matches-directly.md) (#553, #556: a Club may also grant an app, for direct matches that name the Club, with the same MFA and step-up rules)

This answers issue #231. It amends ADR 0021, ADR 0057 (Organizer Application Grants are no longer made only in the admin), and ADR 0067 (`PartnerAuth` can accept any one of several scope lists).

## Context

ADR 0021 made the Organizer Application Grant the way a platform acts for an Organizer: an approved application submits matches for the Events of each verified Organizer that granted it. Until now only staff could make or remove a grant, in the admin. A platform that serves many Organizers needed a maintainer for each one.

Who may submit trusted matches is security-sensitive (CLAUDE.md, hard rule 8). A grant gives a platform the same submission authority a member has, so making one needs the same care as adding a member (ADR 0057).

ADR 0021's rule in `can_change_match` also let an application change a match it submitted for as long as it stayed approved, even after its grant was removed. The partner edit and void paths already checked current authority (edit through `can_create_match`, void through `can_void_match`'s event authority check, #33), so only the permission rule itself was out of step.

## Decision

The project owner's decisions on #231 (2026-12-06):

- **Who grants.** An admin member of a verified Organizer grants an application by pasting its `client_id`. The admin needs MFA and a recent two-factor step (`require_step_up`), both checked before any lookup, as for every admin change that decides who may act (ADR 0057). A match manager, a held admin (New Member Hold), and anyone else get the same 404 as an unknown Organizer. An unverified Organizer cannot grant. A platform-side flow, where the platform asks and the Organizer approves, is not built: the owner left it to #75, and #75's authorization code flow (ADR 0115) links players only.
- **What can be granted.** Only an application that may act now (approved, not suspended, not revoked) and is out of the sandbox (`is_sandbox` false, ADR 0114). A sandbox application is refused in every deployment, a local sandbox included, so the grant flow cannot be tried with sandbox credentials. Any other `client_id`, unknown or malformed included, gets one fixed 422 that never repeats it and never says which rule refused it. An application the Organizer already owns or granted gets 409 `already_granted`.
- **Removal.** An admin removes a grant, verified or not, with the same MFA and step-up. Recorded matches stay in the Ledger (hard rule 3).
- **Who sees what.** Any member (either role) with MFA and no hold in force sees the applications the Organizer owns and the ones it granted, with each one's `client_id`, `name`, relation (`owner` or `grant`), and grant date. Outside the admin, only the application's owner (`GET /api/v1/me/partner-applications`) and a player linking or linked to it (Log in with OPEN, ADR 0115 and ADR 0117) saw its name before; the owner allowed this list, and the grant's answer, to show it too, so members can tell the applications apart.
- **Each application's status (#517, owner's decision of 2026-12-07).** The list, and the grant's answer, give each application a `status`: `revoked` once a moderator revoked it, else `suspended` while it is suspended, else `active` while it is approved and may act (`PartnerApplication.is_approved`; it still acts only while the Organizer is verified and within its Scope Set), else `pending` (never approved, its first approval pending or rejected, or a row still marked as a sandbox one outside a sandbox deployment). The list filters nothing out: a suspended or revoked application, owned or granted, stays listed with its grant, so members see what is left behind after a moderator retires an application or suspends a bad one and voids its matches (ADR 0032), and an admin can remove the grant. #517 asked for a second list that left revoked applications out; the owner chose this one endpoint instead.
- **The partner's list.** `GET /api/v1/partner/organizers` lists the Organizers that own or granted the calling application, by OPEN Code, with the relation, whether each is verified, and the grant date. Never an Organizer's name, which may be a person's (ADR 0009). The token needs `matches:write` or `matches:read`; either is enough. `PartnerAuth` gains `any_of`, so every token check stays in one class (ADR 0067), and the OpenAPI document lists one security requirement per alternative.
- **Verifier separation.** The Account that verified an Organizer may never be its member (ADR 0021). The same now holds for applications: a grant to an application that Account owns is refused, under the Organizer lock, and so is the staff admin's choice of that Organizer as the owner of that Account's application, or of that Account as the owner of an application the Organizer owns or granted. A verify by an Account that owns an application the Organizer owns or granted is refused too. An unverify is not: a grant needs no consent from the application's owner, so refusing it would let an Organizer's admin keep a chosen moderator from unverifying it.
- **Changes (amends ADR 0021).** An application changes a match it submitted only while it has event authority over the match's Event now: the Event's Organizer is verified and still owns or grants the application. Removing a grant, or unverifying the Organizer, ends the right to edit or void the matches the application submitted for that Organizer's Events.

Each grant and removal records one `organizer_application_grant.add` or `.remove` Audit Event naming the acting admin, and the other admins get the existing security notice. A close of the Organizer (#889, ADR 0054 as amended) removes its grants too, with one removal event each and one notice for the whole close.

## Consequences

- A platform reaches a new Organizer without a maintainer: the Organizer's admin pastes the `client_id` the platform gives it.
- A taken-over admin Account could grant a hostile application, and the grant acts at once: unlike a new member, a new grant has no hold. The step-up, the notice to the other admins, and the application's own approval bound it, and so does the Organizer's trial (ADR 0064) while it is still in its trial; after the trial, the application's matches count at once. The New Member Hold only stops an admin who joined recently from granting.
- An unverify leaves the Organizer's grants in place. If it later asks to be verified again, a moderator who owns an application it granted cannot verify it, so a grant made while it was verified narrows who may verify it again. Another moderator, or staff removing the grant, still can. This is accepted: allowing that verify would let the verifier act for the Organizer through its own application.
- A grant removal takes away every right the grant gave, at once, read from the database by `apps.matches.permissions`.
- An admin learns nothing about an application it cannot grant: unknown, unapproved, suspended, revoked, sandboxed, and verifier-owned all look the same.
- Members see the status only of an application their Organizer already owns or granted. A suspension or revocation of a granted application is visible to the members of every Organizer that granted it, which the owner accepted so they can clean up.
- There is no limit on grants per Organizer.

## Alternatives considered

- A platform-side request that the Organizer approves. Deferred by the owner to #75; the authorization code flow #75 added (ADR 0115) links players, not Organizers, so it would need its own decision.
- Let match managers grant. Rejected: a grant decides who may submit, which is an admin change.
- Let an unverified Organizer grant, to prepare before verification. Rejected by the owner: a grant from an unverified Organizer has no effect, and refusing it keeps the rule simple.
- Two `PartnerAuth` in one auth list for "either scope". Rejected: the first scope refusal ends the list, so the second is never tried.
