# 0117. A player lists and removes the apps they linked

- Status: Accepted
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: removing a Linked App also stops its rating cards of that player)
- Amended by: [ADR 0191](0191-what-ends-an-ai-assistants-access.md) (#944: each linked app has an `id`, which the removal takes as well as the client id; the list and the removal have limits of their own, by session; an AI assistant's Link Consent alone does not make it linked)
- Date: 2026-12-07

This answers issue #77. It records the points the issue settled and the details this change derived from them. It amends [ADR 0115](0115-log-in-with-open.md) (a player's own platform link now also ends when the player removes the app, and a refresh and a player's link check their token again under the Account hold) and [ADR 0116](0116-remembered-link-consent.md) (the player removing the app deletes its Link Consent), and adds a key to the export of [ADR 0051](0051-player-data-export.md).

## Context

Log in with OPEN (ADR 0115) lets a player link their OPEN Account to a platform, and ADR 0116 remembers that consent, so the platform gets a code with no consent page while it asks for nothing new. Until now the player had no way to see which apps they linked, or to take an app's access away. Only a moderator could end an app's tokens, for every player at once. Identity linking is security-sensitive (hard rule 8): an app the player removed must not keep acting for them.

## Decision

### Settled in the issue

1. **`GET /api/v1/me/linked-apps` and `DELETE /api/v1/me/linked-apps/{client_id}`**, for the connected apps page in the PWA.
2. **Each linked app shows** the application's name, its owner, the scopes it holds, when it was linked, and when it was last used.
3. **Removing an app ends the player's tokens for it**, so they fail at once.
4. **One Audit Event** records each removal.
5. **Removing also removes the player's own Platform Player Link** for that application.
6. **A player sees only their own linked apps**, and the data export lists them.
7. **Not here:** the page itself (a `frontend` repository issue) and revoking a whole application (a moderator's action, #29).

### Derived in this change

8. **What counts as linked.** An application is linked to an Account while the Account has a Link Consent for it, a live player token from it (an access token not expired, or a refresh token not revoked whose access token is still there and within the refresh lifetime, one rule in `apps.partners.player_tokens`), an unexpired authorization code from it not yet exchanged (a consent page whose request predates the current linking approval issues one with no Link Consent, ADR 0116), or the Account's Player has an `oauth_linked` link with it. Client credentials tokens have no Account and never count. An Organizer's link to the player does not make an app linked: the player did not link it.
9. **What the list shows.** The `client_id`; the name; the owner, as the consent page shows it (an Organizer by OPEN Code and name, or a platform); the scopes with their plain-language descriptions (the union of the consent's and those of the live tokens and unexpired codes: a code issued from a consent page made before the current linking approval records no consent (ADR 0116), so a later, narrower consent would otherwise hide the wider scope of a token the app still holds, #611; a stored scope with no description gets fixed text, so one odd row never fails the list); `linked_at`, the consent's `first_granted_at`; without a consent, the player's own link's `created_at`; without either, the earliest `created` of every access token, refresh token (revoked ones included), and code the Account holds from the app, so a refresh never moves it forward. The consent's date applies only when the new link writes a consent: a code issued from a consent page made before the current linking approval writes none (ADR 0116), and then the player's own link, else the earliest token or code row, dates it, which may be a refresh token an earlier removal kept. `last_used_at` is the newest `created` of the access and refresh token rows the Account holds from the app, ended ones included, except the revoked refresh tokens made before `linked_at` (the ones an earlier removal kept), or null when there are none; so an app linked again with a new consent shows null until it gets a token. Two rare cases come from a consent page made before the app's current linking approval, which records no consent: an app linked again that way is dated by its earliest row and may show the last use of the earlier link, and an app first linked that way and later given a consent is dated from that consent. Both affect only the dates shown. An app whose last row another request deletes while the list reads it is no longer linked and is left out. OPEN does not record each API call, so the last token issued stands for the last use. Oldest first. Never a row id, never a platform player ID.
10. **What removal does**, in one transaction: ends every token, code, ID token, and device grant the app holds for this Account (refresh tokens revoked and kept for reuse detection, the rest deleted, by the same code moderators use, filtered to the Account); deletes the Account's Link Consent and pending Link Requests for the app, so the next request goes to the consent page; then removes the Player's own link, recorded as `platform_player_link.remove` with the player's Account as actor, as an Organizer's removal is; and records one `oauth_link.revoke` Audit Event: the Account as actor, the Player as target (the Account itself when it has no Player), `before` the `client_id` and the consent's scopes, `after` the `client_id` and `credentials_ended`. Never a platform player ID. Other players' tokens and the app's client credentials tokens stay.
11. **One 404.** An unknown or malformed `client_id`, an app not linked to the Account, another Account's app, and an inactive Account get the same 404, which never repeats the input, and nothing is written. Removing twice is a 404 the second time.
12. **Lock order.** The removal locks the Account `FOR UPDATE` first, then holds the application `FOR KEY SHARE`, then ends the Account's token, code, consent, and request rows, then takes the Player `FOR KEY SHARE`, the platform player ID lock, and the link row, in the order of `apps.platform_links.services` (the platform player ID lock after every other row lock but the link row's). A code exchange, a refresh, a consent approval, and the player's own link each hold the Account `FOR KEY SHARE` first, so they wait for the removal. The application hold waits for a moderator's suspension, revocation, or linking change (`FOR UPDATE`) and does not block other players' token saves.
13. **Checks again after the wait.** A refresh and a player's link each checked their token before they held the Account. Waiting alone would let them finish after a removal, so each checks again after the hold: a refresh token revoked meanwhile is `invalid_grant`, and a player's link needs the Account to still hold a live player token from the app (the same rule as decision 8), else 403 `player_token_required` with nothing written. A removal ends every token, so it is refused; a refresh that rotated the request's own token left a new live one, so the link is made. A code exchange already reads its code under its own row lock, and a consent approval its request row, and both find them deleted.
14. **No step-up.** Removing an app only takes access away, so it needs the signed-in Account (the browser session with CSRF, or the app client's session token), not MFA or a recent step.
15. **The export.** The data export gains `linked_apps` (`application`, `name`, `scope`, `linked_at`, `last_used_at`), the same list. It only adds a key, so `format_version` stays `"3"`.
16. **Superseded Organizer links are left as they are.** ADR 0115 left to this issue whether an Organizer's link that the player's own link superseded comes back when the player removes the app. The project owner has not decided it. This change does not restore them: they stay superseded, are never counted, and are never removed by the player's removal. The question stays open on #77.

## Consequences

- A player can see every app they linked and remove one; its tokens fail at once, and the next time it sends them through Log in with OPEN they see the consent page again.
- The app loses the player's own link, so its submissions and rating lookups no longer resolve its ID for that player through that link.
- An Organizer link that the player's link superseded stays superseded, so that ID resolves to no one for that application until the owner decides #77's open question; today the superseded row still holds its Organizer's unique slot for that ID, so an Organizer member who wants it back removes it and creates it again.
- A moderator who removes an app from their own linked apps while reviewing that same app can deadlock with themselves; Postgres aborts one of the two requests, and no data is harmed.
- `last_used_at` is only as fresh as the last token issued, which with one-hour access tokens is close enough for the page.

## Alternatives considered

- **Restoring superseded Organizer links on removal.** Not chosen now: the owner has not decided it, and bringing back an Organizer's link that named another Player could wrongly name a player in an identity-sensitive path. Left open on #77.
- **Deleting refresh tokens instead of revoking them.** Not chosen: a kept revoked token lets django-oauth-toolkit detect a replay, as the moderator's revocation does.
- **Locking the application `FOR UPDATE`.** Not chosen: it would block every other player's token save for that app and risk deadlocks with a moderator's application-wide revocation.
- **Recording each API call for `last_used_at`.** Not chosen: a write on every partner request costs more than the page needs.
