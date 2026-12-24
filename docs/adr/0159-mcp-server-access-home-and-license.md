# 0159. The MCP server: how it signs in, where it lives, and its license

- Status: Proposed
- Date: 2026-12-24

This answers issue #250. It is a proposal: **nothing here is built**, and nothing should be until the project owner accepts it. The server would let a player ask an AI assistant about OPEN ("how has my rating moved since September?"). It would run on the player's own computer and only read.

## What the owner chooses

| Choice | Recommendation | What another answer means |
| --- | --- | --- |
| 1. How does the player sign in? | The browser opens OPEN's own sign-in and consent page, then returns to the player's computer | Typing a code into a web page instead needs new pages, and opens the way to a known phishing trick |
| 2. Who registers the server with OPEN? | OPEN, once, for everyone | If each developer registers, every copy needs its own approved application |
| 3. What may it read? | What the player sees in the app, through one new scope, `players:read`, that only this server holds | The scopes we have show too little, and one of them can write |
| 4. Where does the code live? | A new public repository, `openpickleball/mcp` | In this repository, it is tied to the backend's license and releases |
| 5. Which license? | Apache-2.0 | AGPL makes it harder for other apps to include it |

**Already decided (2026-11-24, on #250).** The server signs in as the player through Log in with OPEN, and only reads. Two options were rejected then: reading with no sign-in, and using the app's own session token.

## Context

[ADR 0031](0031-rating-lookup-and-history.md) keeps players and ratings behind sign-in. The exceptions are for approved partners, which can read ratings ([ADR 0086](0086-partner-rating-reads.md)) and show a linked player's rating card. So a server with no sign-in would have no player tools.

Log in with OPEN ([ADR 0115](0115-log-in-with-open.md)) is built for platforms that keep a client secret on their own server. A program on a player's computer cannot keep a secret, because anyone can read it out of the package. OAuth calls that a public client. OPEN refuses them today, and ADR 0115 left them to this decision.

The operations the server needs (search, profiles, ratings, matches, stats, rankings, clubs, events, and match prediction) take only a signed-in session. They accept no OAuth token.

MCP has [its own authorization rules](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization), but they are for servers reached over HTTP. A local server that talks over standard input and output (stdio) should not follow them. So this one would be an ordinary OAuth client of OPEN.

## Decision

### 1. Signing in

The server would open the player's normal browser at OPEN's authorize page. The player signs in, two-factor included, and allows or denies. The browser then returns to an address on the player's own computer with a one-time code. This is the standard for desktop apps ([RFC 8252](https://www.rfc-editor.org/rfc/rfc8252)). It is the flow platforms use (authorization code with PKCE), without a client secret.

**The return address.** Exactly two would be registered: `http://127.0.0.1/callback` and `http://[::1]/callback`.

- Plain `http` is acceptable here because the request never leaves the computer (RFC 8252, section 8.3). `localhost` would not be accepted: the same section advises against it.
- The port may differ, because the computer picks a free one each time. Everything else must match exactly. [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700) (section 4.1.3) makes this the only exception to exact matching, and requires it.
- The server would listen only on that address, and only while a sign-in is open. It would check that the answer matches its request (`state`) and comes from OPEN (`iss`).
- The exchange of the code for tokens must name the same return address as the request, port included.

**The site-wide rule stays https only.** Allowing `http` in the settings would fail our deploy check ([`oauth2_provider.E003`](https://github.com/django-oauth/django-oauth-toolkit/blob/3.4.2/oauth2_provider/checks.py)). Instead, only a public client whose every return address is one of those two forms would be allowed `http`. We tried this on django-oauth-toolkit 3.4.2. The deploy check stayed clean. The library accepted any port on the two addresses, and refused another path, `localhost`, and a look-alike domain.

**The player is asked every time.** Anyone can copy a client id that has no secret, so it does not prove which program is asking (RFC 8252, section 8.6). A remembered consent ([ADR 0116](0116-remembered-link-consent.md)) would never skip the page for this client. The page would say that the program runs on the player's computer, and that what it reads goes to the assistant they connect.

**Tokens** keep today's limits ([ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md)). An access token lasts one hour. A refresh token is replaced on each use and ends after about 30 days unused. If an old one comes back, that whole sign-in ends. RFC 9700 (section 4.14.2) accepts this for public clients.

### 2. Who registers

OPEN would register one Partner Application, "OPEN MCP server". Its client id is public and ships in the package. Moderators would approve it like any platform, once for production and once for Log in with OPEN.

The approval rules would need a reviewed exception for a public client. It would have no secret and no Scope Set, and could use only the sign-in and refresh grants.

**To settle first: who approves it.** Our rules need an owner Account and two other moderators, all with two-factor: three people. The other way is an application owned by a verified Organizer, which needs one moderator, so two people, but OPEN would first have to be verified as an Organizer.

### 3. What it may read

One new scope, `players:read`: "Read OPEN as the signed-in player sees it: players, ratings, matches, stats, rankings, clubs, events, and match predictions." The token would hold nothing else, and the server would refuse a token with any other scope.

The scopes we have do not fit:

- **`profile:read` can write.** It also opens `PUT /api/v1/me/platform-link`.
- **`ratings:read` allows more than reading.** It lets a linked app show the player's rating card on its websites ([ADR 0149](0149-rating-card-only-on-linked-apps.md)).
- **The `read_only` Scope Set** can change webhooks, and Scope Sets are for tokens with no player.

**Only this client could hold `players:read`.** It reaches more than any partner can: partners have no search ([ADR 0018](0018-player-search-by-display-name.md)) and no rankings ([ADR 0074](0074-player-rankings.md)). Giving it to another application would need its own decision.

**How the operations would accept the token.** A fixed list of `GET` operations, those in #252 and one new one below, would accept a second kind of sign-in beside the app's session. It would make the same checks as a partner request, with one difference: it takes only a public client's token, and partner operations keep refusing one. OPEN would give a public client only `players:read`, and a platform never. The request then acts as the player's Account. So:

- Privacy rules run unchanged, because each request goes through the same code as the app's.
- The assistant and the app share the player's request limits. A limit per application would make every player's assistant share one.
- The app's holds still apply. A player with new agreements to accept is refused until they accept ([ADR 0082](0082-holding-an-account-until-it-accepts-new-agreement-versions.md)). An Account that must have two-factor and does not is refused ([ADR 0043](0043-mfa-totp-and-recovery-codes.md)). An Account that turned it on after connecting the server signs in again.
- These operations stay outside the partner API promise ([ADR 0121](0121-partner-api-versioning-and-deprecation.md)).

The server also needs the player's own OPEN Code. A small new `GET` operation would return only that and the player's profile address. Neither existing one fits: `/api/v1/me` is a partner operation with one limit per application, and `/api/v1/me/player` returns the full name and birth year and month.

### 4. Why ADR 0031 still holds

No operation loses its sign-in. The token belongs to a signed-in player, and it shows that player only what the app shows them.

What changes is where the answer goes. **The assistant's provider receives what a tool returns, other players' names and ratings included.** The consent page, the guide (#257), and the Privacy Policy must all say so before the first release.

### 5. Players aged 13 to 17

They could use it. Issue #250 says they cannot link an app until 18, but [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) changed that later. Their token would read what their Account reads. An Account with no Player cannot link, and neither can a player whose birth year and month were removed. OPEN's page tells them so without naming an age. If they deny the request, the server learns only that access was denied.

### 6. Keeping the sign-in safe on the player's computer

- **Storage.** Both tokens would go in the system's own password store through [`keyring`](https://keyring.readthedocs.io/en/latest/): macOS Keychain, Windows Credential Locker, or Secret Service or KWallet on Linux. Only those stores count, because `keyring` can be set to use others. Without one, sign-in stops with a clear message. Tokens never go in a plain file, and never come from a settings file or environment variable.
- **The limit of this.** Other programs the player runs may be able to read that store. A token that only reads limits the harm.
- **Several assistants at once.** Each starts its own copy of the server, and all share the stored tokens. A refresh ends the old access token for every copy, and using an old refresh token looks like theft and ends the sign-in. So a copy reads the store before each request. It refreshes only when the access token has expired or was refused: it takes a lock the copies share, reads the store again, and refreshes only if no other copy has.
- **Changing the API address.** This is possible, for the local sandbox. The address is set together with its own client id, and must be https except on the player's own computer. A token is only ever sent to the address that issued it.
- **Signing out.** A `sign-out` command would end the token at OPEN and delete it from the computer. If OPEN cannot be reached, it still deletes it, and tells the player to remove the app under Connected apps. A player can do that at any time, which ends the tokens at once ([ADR 0117](0117-player-removes-a-linked-app.md)); after a `sign-out` the app stays listed there until they do. Changing a password does not end linked apps' tokens today, and this record does not change that.
- **No leaks.** No token in logs, errors, or tool output.

### 7. Keeping it read-only

Four things would each stop a write:

1. The token holds one scope, and it only reads.
2. OPEN accepts the token only on the fixed list of `GET` operations in section 3. A test would check every operation in the API and fail on any other.
3. The server's API client can send only `GET`. Its only `POST`s go to the token and revoke endpoints.
4. No tool writes.

Tools would also carry MCP's `readOnlyHint`. That protects nothing by itself: clients [must treat tool annotations as untrusted](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) unless they come from a trusted server.

### 8. Home

A new public repository, `openpickleball/mcp`, with its own checks and releases.

- **Not this repository.** Here, a release starts a production deploy, and players would be installing from a Django project under AGPL.
- **Not `openpickleball/clients`.** [ADR 0142](0142-generated-partner-clients.md) keeps that one for partner operations, for servers that hold a client secret, on the backend's version numbers.

Issues to transfer there: **#251, #252, #256, and #257**. The epic, #249, stays here. The owner would create the repository, set up publishing, and register the client.

### 9. License

Apache-2.0. Our [licensing policy](https://github.com/openpickleball/.github/blob/main/LICENSING.md) gives it to SDKs, client libraries, and integration libraries, so that any app can integrate, closed-source ones included. The server is that kind of code. No code would be copied from this repository, which is AGPL. The packages it builds on, `mcp` and `keyring`, are MIT.

### 10. Language, distribution, and versions

- **Python 3.11 or newer**, with the [official MCP SDK](https://github.com/modelcontextprotocol/python-sdk), version 2 ([2.4.1](https://pypi.org/project/mcp/) on 2026-12-24). It runs over [stdio](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio) only, and OPEN hosts nothing.
- **On PyPI as `openpickleball-mcp`**, run with `uvx openpickleball-mcp`. The name was free on 2026-12-24, but can be taken until we publish. Each release needs one person's approval and no stored publishing token, as in ADR 0142.
- **It targets `/api/v1/`** and is checked against the signed `openapi.json` of one named backend release ([ADR 0120](0120-github-attestations-for-release-assets.md)). The operations it calls can change with the app, so #256's check has to catch that. The server has its own version numbers.

## Consequences

- **Some work has no issue yet.**
  - Backend: the public client and its approval rules, the port exception in OPEN's own stricter check, the scope, the second sign-in on the listed operations, the new operation for the player's own OPEN Code, and asking for consent every time.
  - PWA: its consent page opens only `https` addresses, so it must accept the two local ones. It also needs the new consent text.
  - #251 cannot sign in until both are done.
- A computer with no browser or password store cannot sign in.
- Another program could use our client id. It would still have to run on the player's computer, and the player would still have to choose Allow.
- If accepted, this amends ADR 0115 (public clients and exact return addresses), ADR 0116 (remembered consent), [ADR 0067](0067-partner-bearer-authentication.md) and [ADR 0030](0030-api-throttling.md) (a player's token on the app's operations, counted per Account), and ADR 0068 (a public client at the token and revoke endpoints).

## Alternatives considered

**Signing in**

- **Reading with no sign-in.** Rejected by the owner. No player tools unless ADR 0031 changes.
- **The app's session token.** Rejected by the owner. It has full access to the Account, writes included.
- **A code typed into a web page** (the device grant, [RFC 8628](https://www.rfc-editor.org/rfc/rfc8628)). An attacker can start the sign-in and send a player the code to approve (section 5.4). The RFC also says it is not meant to replace browser sign-in on devices that can do it. We could add it later for computers with no browser.
- **A fixed registered port.** It may be in use, and RFC 8252 (section 7.3) requires any port to work.
- **A page hosted by OPEN that receives the answer.** OPEN would hold players' codes, for no gain.
- **A custom link type, such as `openmcp://`.** The operating system must know it, and a `uvx` package does not register one.
- **A token the player pastes into a settings file.** Long-lived, in plain text, and easy to share by mistake.

**Registering and scopes**

- **Programs that register themselves.** No moderator would review them, which goes against [ADR 0064](0064-organizer-and-application-vetting.md).
- **One scope for each kind of data.** More for the player to read and allow, and nothing needs the split yet.

**Building it**

- **TypeScript, run with `npx`.** The engine and backend are Python, so it adds a toolchain.
- **FastMCP.** A separate package. The official SDK is enough for tools this thin.
