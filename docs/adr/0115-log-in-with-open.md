# 0115. Log in with OPEN: authorization code with PKCE, consent in the PWA, and player-proven links

- Status: Accepted
- Date: 2026-12-07
- Amended by: [ADR 0116](0116-remembered-link-consent.md) (#76: a remembered consent issues the code at the authorize step, and `oauth_link.authorize` records `after.consent`), [ADR 0117](0117-player-removes-a-linked-app.md) (#77: the player lists and removes linked apps, which ends the app's tokens for them and removes their own link; a refresh and a player's link check their token again under the Account hold)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: a player aged 13 to 17 links like an adult; `link_not_allowed` now names no age)
- Amended by: [ADR 0132](0132-a-players-age-and-what-partners-see.md) (#563: a third linking scope, `eligibility:read`, and `GET /api/v1/me/eligibility`, which returns the linked player's age and gender division)
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: the consent text for `ratings:read` says the app can also show the player's rating card on the websites it registered with OPEN)
- Amended by: [ADR 0180](0180-ai-assistants-are-their-own-kind-of-application.md) (#942: an approved AI assistant is a public client, may ask for `players:read` alone, and sends no client secret. Every other public client is still refused)
- Amended by: [ADR 0188](0188-sign-in-rules-for-ai-assistants.md) (#943: an AI assistant must also name OPEN's MCP server as the `resource` and send a `state`)
- Updated: 2026-12-17 (#676: two refreshes of one refresh token that overlap no longer get a 500)

This answers issue #75. It records the project owner's decisions of 2026-12-07 on that issue (the comment that answers five open questions), the points the issue itself settled, and the details this change derived from them.

This amends [ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md) (the token endpoint now also issues the authorization code and refresh token grants), [ADR 0067](0067-partner-bearer-authentication.md) (`PartnerAuth` now caps a token with an Account by the linking scopes, not the Scope Set), [ADR 0113](0113-partner-client-secret-rotation.md) (the matched-hash recheck now runs for every grant), and [ADR 0083](0083-interim-platform-player-links.md) (it left to #75 which link wins when a player's own link and an Organizer's link name the same platform player ID).

## Context

"Log in with OPEN" lets a player link their OPEN Account to a platform. Matching players by name causes mismatches, so this is the main way a platform learns which OPEN player it is talking to. Identity linking is security-sensitive (hard rule 8): a flaw lets one party claim another player's identity, or put a player into matches that move their rating.

Before this change only client credentials tokens were issued (ADR 0068), the authorize endpoint was not mounted, and `PlatformPlayerLink` had a source `oauth_linked` that nothing wrote (ADR 0083). The player app is a PWA on `app.openpb.org`, where App Platform routes `/oauth/`, `/api/`, and `/_allauth/` to Django (ADR 0061, ADR 0063), so Django sees the player's browser session there.

## Decision

### Settled in the issue

- **Authorization code with PKCE required** (`PKCE_REQUIRED`), and the issue's notes: `S256` only, with a missing or `plain` challenge refused.
- **Exact redirect URIs, https only.**
- **Short-lived, single-use codes.**
- **Refresh tokens rotate**, and a used refresh token that comes back revokes its whole family (django-oauth-toolkit's `REFRESH_TOKEN_REUSE_PROTECTION`, already on, ADR 0068). Lifetimes are ADR 0068's.
- **The player's two-factor is respected at sign-in.**
- **Scopes.** `profile:read` returns the player's OPEN Code, and `ratings:read` is allowed on these tokens. Both get plain-language descriptions for the consent screen.
- **Players aged 13 to 17 cannot link** until they turn 18.
- **`GET /api/v1/me`** with `profile:read` returns the linked player's OPEN Code and public profile URL, and nothing else personal. A client credentials token, which has no player, is refused.

### The owner's decisions (2026-12-07)

1. **Authorize and consent.** Django serves `/oauth/authorize/` (same origin as the PWA, so it sees the player's session). It checks the client, the redirect URI, PKCE, and the scopes, stores the pending request server-side under an opaque ID, and redirects to a PWA consent route outside `/oauth/` (for example `/link/consent?request=<id>`). A signed-out player goes to sign-in with a return path, so two-factor runs as usual. The PWA posts approve or deny to an API endpoint (session and CSRF); the backend issues the code and returns the redirect. This also settles #76's question of whether Django or the web client serves the consent page: the web client does.
2. **The platform's player ID** arrives after the token exchange, server to server, with the new token (for example `PUT /api/v1/me/platform-link`). It is never an authorize parameter: that passes through the player's browser and could link someone else's platform account.
3. **Precedence.** A player-proven `oauth_linked` link beats an `organizer_confirmed` one. Same Player: no change. Different Players: the OAuth link resolves, and the Organizer's link is "marked superseded and flagged for review, never silently deleted".
4. **Separate approval.** A new moderator-set review field on the application, with its own Audit Event, at the same bar as production approval ("two moderators if production approval needs two").
5. **Confidential clients only.** Public clients are refused for now; they wait for #250. (ADR 0180: an approved AI assistant is the one exception.) `_save_bearer_token` refuses a confidential client with no matched secret hash.

### Derived in this change

- **PKCE and codes in detail.** A request with no `code_challenge`, or any method but `S256`, is refused before anything is stored; a wrong or missing verifier gets an error and no token. A code lives 60 seconds (`AUTHORIZATION_CODE_EXPIRE_SECONDS`, fixed) and works once; two exchanges of one code at the same moment are serialized on the code's row, so the second gets `invalid_grant` and nothing is stored for it.
- **Exact means exact.** The `redirect_uri` must equal a registered URI character for character, at authorize and at the token endpoint. Anything else gets a 400 page and is never redirected to.
- **Two-factor** at authorize is the API's own check (`config.auth.require_mfa`) on the browser session: an Account with two-factor needs a session that passed the second factor.
- **Linking scopes only.** A player's token holds only `profile:read` and `ratings:read` (`LINKING_SCOPES`), never `matches:*` or `webhooks:manage`. `CONSENT_DESCRIPTIONS` in `apps/partners/scopes.py` holds their player-facing text.
- **Who cannot link.** Beyond the issue's 13 to 17 rule, a player whose birth year and month were removed, or an Account with no Player, cannot link either (CLAUDE.md, Personal data: such players are left out of all partner sharing). The refusal is shown only to the player; the platform only ever gets `error=access_denied` when the player denies.
- **The bar for decision 4** is today's production approval bar: two different moderators for a platform, one for an Organizer-owned application.
- **"Flagged for review" (decision 3)** means the Organizer's members see `superseded` on the link in their list, and a `platform_player_link.supersede` Audit Event is recorded. There is no moderator queue. Restoring a superseded link was left to #77; ADR 0117 leaves superseded links as they are when the player removes the app, and the question stays open on #77.
- **Every grant is rechecked at save (decision 5).** ADR 0113's recheck of the matched secret hash under the application's row lock now runs for every grant, and a request that matched no hash is refused. The same lock also rechecks that the application may still have the grant (approved, not suspended or revoked, and for a player's grant, linking-approved), so a withdrawal that races a refresh leaves no live token.
- **Overlapping refreshes (#676).** A refresh locks its refresh token row `FOR UPDATE` after the Account and application holds, before the token is saved. So of two refreshes of one refresh token that both pass django-oauth-toolkit's check before either commits, the second waits and then finds the token rotated. It gets `invalid_grant`, and the first one's new tokens keep working. A refresh that reaches that check after the first has committed is a reuse and revokes the family, as above.
- **Linking approval** (`linking_approved_at`, `linking_approved_by`, and a platform's pending first linking approval) is written only by `approve_linking` and `withdraw_linking` in `apps/partners/approval.py`, with the production approval's actor rules. It needs production approval, a confidential client, and at least one redirect URI, all https. Revocation clears it. Withdrawal ends every token of the application that has an Account and leaves client credentials tokens alone. Events: `oauth_app.linking_approve` (with the stage) and `oauth_app.linking_withdraw`. The owner has no request operation for it yet; moderators act on a request made outside the API.
- **The linking approval grants the linking scopes**, not the Scope Set (`linking_scopes_for`). A read-only platform can link players, and client credentials tokens keep following the Scope Set. `PartnerAuth` caps a token with an Account by the linking scopes and one without by the Scope Set, on every request.
- **Grant types.** `ISSUED_GRANT_TYPES` holds `client_credentials`, `authorization_code`, and `refresh_token`. The last two need the linking approval, whatever grant type the application is registered for.
- **Errors at authorize** redirect to the registered URI only for an application whose URIs a moderator reviewed (one with linking approval). Every other application, and any request whose client or redirect URI is not valid, gets the 400 page. Otherwise anyone could register an application and use OPEN as an open redirector.
- **The pending request** is a `LinkRequest` row: the Account, the application, and the validated request, under the SHA-256 of a random handle (the handle itself is never stored). It lives `OAUTH_LINK_REQUEST_SECONDS` (600, fixed), at most 10 per Account, is deleted on approve, deny, expiry (daily sweep), the player removing the app (ADR 0117), and Account deletion, and is not in the data export because it lives at most ten minutes. The handle is kept out of OPEN's request logs and Sentry.
- **Routes.** Sign-in is `OAUTH_SIGN_IN_URL` (`FRONTEND_URL` + `/account/login`, with `next`), and consent is `OAUTH_CONSENT_URL` (`FRONTEND_URL` + `/link/consent`, with `request`). The consent operations are `get_link_request`, `approve_link_request`, and `deny_link_request` under `/api/v1/me/link-requests/{handle}`, browser session only. Approval records `oauth_link.authorize` (the Account, the Player, the `client_id`, and the scopes).
- **The platform link write** needs `profile:read`. The same ID again is unchanged; a different ID for the same player, or an ID already linked to another player, is 409 `platform_link_taken`. A token with no player, or for a player who may not be shared with partners, gets 403 `player_token_required`. An Organizer link made later for an ID a player already linked to someone else is created superseded. A superseded link stays superseded; restoring one was left to #77, where it is still open (ADR 0117).
- **Resolution.** A player's own link resolves for every Organizer the application acts for (the caller still checks that authority first); an Organizer link resolves only when not superseded.

## Consequences

- Platforms can link players and confirm the OPEN ID with `GET /api/v1/me`. #76 (the consent page and a durable consent record), #77 (list and revoke linked apps; whether to restore superseded links stays an open question there, ADR 0117), and #78 (the partner guide) build on this.
- django-oauth-toolkit deletes a code when it is used and keeps no link from a token to its code, so tokens issued from a code cannot be revoked when the code is replayed. The second use still fails.
- A superseded Organizer link no longer resolves even after the player's own link is gone (for example, after Account deletion), until the Organizer removes it and links again.
- The PWA must serve `/account/login` (honoring `next`) and `/link/consent` (reading `request`).
- Public clients, the MCP server's loopback redirect, and the device grant need #250's decision and a new ADR. (ADR 0159 is that decision, and ADR 0180 lets in approved AI assistants. The other two are still refused.)

## Alternatives considered

- **A Django-rendered consent page.** Not chosen: the owner put the consent page in the PWA.
- **The platform's player ID as an authorize parameter.** Rejected by the owner: it travels through the player's browser.
- **The Organizer's link winning, or deleting it on conflict.** Not chosen: the owner decided the player-proven link wins and the Organizer's link is kept.
- **Letting the Scope Set decide a player's scopes** (the submitter set already holds `profile:read`, the read-only set does not). Not chosen: the owner decided a separate approval for linking, and a client credentials token has no player, so `profile:read` on one reaches nothing (`player_token_required`).
