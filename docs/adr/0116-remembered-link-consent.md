# 0116. Remembered Log in with OPEN consent, per application and scope

- Status: Accepted
- Date: 2026-12-07
- Amended by: [ADR 0117](0117-player-removes-a-linked-app.md) (#77: the player removing a linked app deletes its Link Consent)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: a player aged 13 to 17 links like an adult, the remembered path included)
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: a Link Consent that holds `ratings:read` also allows the app's rating cards of that player)
- Amended by: [ADR 0191](0191-what-ends-an-ai-assistants-access.md) (#944: each approval of an AI assistant writes a fresh Link Consent, which the daily clean-up deletes after 90 days; a change of password or a first two-factor method deletes it too)
- Amended by: [ADR 0188](0188-sign-in-rules-for-ai-assistants.md) (#943: a remembered consent never skips the page for an AI assistant)

This answers issue #76. It records the points the issue settled, the project owner's notes for this change, and the details this change derived from them. It amends [ADR 0115](0115-log-in-with-open.md) (the authorize step now issues a code itself when a remembered consent covers the request, and `oauth_link.authorize` records which kind of consent it was), [ADR 0048](0048-account-deletion.md) (Account deletion deletes the Account's consents), and [ADR 0051](0051-player-data-export.md) (the export gains `link_consents`).

## Context

ADR 0115 put the consent page in the PWA and records each approval as an `oauth_link.authorize` Audit Event. It already shows each scope in plain language and who owns the application. What it did not have is a durable record of what the player allowed, so a player who linked an app was asked again every time the app sent them through Log in with OPEN. Identity linking is security-sensitive (hard rule 8): a code issued without the player's consent lets an app act as that player.

## Decision

### Settled in the issue and by the owner

1. **Record each consent durably**, with its time and scopes, beyond the Audit Event: a `LinkConsent` row per Account and application.
2. **Remember consent per application and scope set.** When an application asks again only for scopes the player already allowed, the authorize step issues the code with no consent page.
3. **Ask again for a new scope.** A request with any scope the player has not allowed goes to the consent page.
4. **Audit every grant**, remembered ones included.
5. **No separate rules for players aged 13 to 17**: they cannot link at all (ADR 0115). The remembered path runs the same partner sharing check and, when it fails, sends the player to the consent page, which refuses as before.

### Derived in this change

6. **When a consent counts.** Only when every requested scope is stored and the consent was given after the application's current linking approval (`granted_at > linking_approved_at`). A withdrawn and approved-again application asks every player again. Suspension, revocation, and withdrawal of the linking approval also delete the application's consents, in their own locked transaction, so an unsuspended application asks every player again too; the timestamp rule stays as a second guard.
7. **What is stored.** The union of the scopes the player allowed since the current linking approval. A consent given while the stored one predates that approval replaces it, and `first_granted_at` starts again. A consent page whose Link Request was made at or before the current linking approval records no consent: the code is still issued and the `oauth_link.authorize` Audit Event still records it, but the player saw a page from before the approval, so it is not remembered. This narrows decision 1 for that case only.
8. **Denying** never changes or removes a consent, and records nothing.
9. **One approval path.** The remembered approval is the consent page's approval code: the Account hold, the request row lock, the Player checks, oauthlib's issuance from the stored values (which checks the client, the redirect URI, PKCE, and the linking scopes again), and the Audit Event. After the request row lock it holds the application row `FOR SHARE` and reads `linking_approved_at` again, and every consent read and write inside the approval uses that value (the view's precheck, `consent_covers`, reads the application as the view loaded it and is only a precheck), so a suspension, revocation, or change of the linking approval (which lock the row `FOR UPDATE`) cannot land in between. The event's `after` gains `consent`: `given` or `remembered`.
10. **Ending a consent.** Account deletion deletes it explicitly (the Account row may be kept), and deleting the application cascades. Suspension, revocation, and withdrawal of the linking approval delete the application's consents; a revoked application is often kept (its Audit Events and submissions can protect it), so revocation, not deletion, is what reliably ends its consents. Ending it when the player removes a linked app is #77's (done in ADR 0117). It has no expiry.
11. **The player's data.** The export gains `link_consents` (`application`, `scope`, `first_granted_at`, `granted_at`). The change only adds a key, so `format_version` stays `"3"`.
12. **No admin.** `__str__` returns the row id only.

## Consequences

- A player who linked an app goes straight back to it the next time, with no click, while the app asks for nothing new. The app cannot tell a remembered approval from a clicked one.
- A bug in `consent_covers` would issue codes without consent, so the check is narrow (one Account, one application, every scope, after the current linking approval), runs again under the locks, and is tested against each of these.
- #77 must delete a player's consent when the player removes the app, so the next link asks again.

## Alternatives considered

- **Remembering consent for any scope set the application holds.** Not chosen: the issue asks again for new scopes.
- **Keeping a consent across a new linking approval.** Not chosen: a new approval may follow a changed or reviewed application, so players are asked again.
- **An expiry on consents, or `prompt=consent` support.** Not chosen now; nothing in the issue asks for them.
