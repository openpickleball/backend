# 0185. Suspend an application when its owner stops being an admin

- Status: Proposed
- Date: 2027-01-01
- Amends: [ADR 0048](0048-account-deletion.md) (deleting an Account also suspends the applications it registered for an Organizer it was an admin of), [ADR 0064](0064-organizer-and-application-vetting.md) (one suspension has no moderator), [ADR 0057](0057-organizer-and-club-admin-security.md) (its notice also goes to the admin who made the change), and [ADR 0113](0113-partner-client-secret-rotation.md) (the owner rotates and revokes a secret only while it is an admin of the owning Organizer)

This answers part of issue #978.

## Context

An admin of a verified Organizer registers a Partner Application that the Organizer owns. The application acts for the Organizer, and the person who registered it holds its client secret. Approval checks that this person is an admin of the Organizer (ADR 0064). This record decides what happens when that stops being true.

An Organizer's admins decide who acts for it. So an application acts for the Organizer only while the person behind it is one of its admins.

## Decision

- **The application is suspended when its owner stops being an admin** of the Organizer that owns it. Every way counts: removed or demoted by another admin, leaving, a staff change in the admin, and Account deletion. It is the suspension a moderator makes: every token ends, the remembered consents of players go, and a pending first approval is cleared.
- **In the same transaction as the membership change.** If the suspension fails, the membership does not change either. So no moment exists in which one is done and the other is not.
- **One Audit Event for each application** (`oauth_app.suspend`), with the person who changed the membership as actor and a fixed reason. Account deletion by the person themselves has no actor.
- **The Organizer's admins are told,** the one who made the change included. So is the former admin, unless they made the change or their Account is not active. The email names no application.
- **A moderator lifts it.** That needs the same rules as an approval, so the owner must be an admin of the Organizer again. An Organizer that has nobody to take the application back registers a new one and asks for approval.
- **The owner changes nothing meanwhile.** Rotating the secret, ending the previous one, and changing the card origins answer 409 `not_organizer_admin` while the owner is not an admin of the owning Organizer, whatever the application's state. A revoked application keeps its own 409.
- **A migration does the same for applications whose owner stopped before this.** It sends no email.

What does not change: an application that another admin registered, one the Organizer only granted, a platform's (no owning Organizer), one that is not approved, and every stored match.

## Consequences

- An Organizer that removes the person who set up its integration stops that integration. This is meant. The security notice says so, and says to write to OPEN.
- An admin who is demoted and promoted again still needs a moderator to lift the suspension.
- Deactivating an Account, or an admin who removes their two-factor method, suspends nothing: the membership is still there. Such an owner still cannot change the application.
- This rule is for the applications an Organizer owns. A platform application has no owning Organizer, so it stays approved when its owner's Account is deleted. A moderator can suspend it.
- Changing a membership now also locks the applications that the Organizer owns and that person registered, after the Organizer and the membership row.

## Alternatives considered

- **Move the application to another admin.** Rejected. The person who registers an application accepts the sharing rules and holds its secret. A new owner has done neither, so they register their own.
- **Revoke it.** Rejected. Revocation is permanent and voids waiting matches. A demotion can be a mistake.
- **Check the membership at each request.** Rejected. Every token check would read two more tables, and the state would show nowhere.
- **Only tell a moderator.** Rejected. Who acts for an Organizer is its admins' decision, and it takes effect at once.
