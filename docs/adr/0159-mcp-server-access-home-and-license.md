# 0159. The MCP server: how it signs in, where it lives, and its license

- Status: Proposed
- Date: 2026-12-24
- Updated: 2026-12-29 (the owner chose a server OPEN hosts, in one $5 container, instead of a package each player runs. Sign-in, registration, token handling, and distribution are rewritten for it)

This answers issue #250. It is a proposal: **nothing here is built**, and nothing should be until the project owner accepts it. OPEN would run the server at `https://mcp.openpb.org/mcp`. A player adds that address to their AI assistant, signs in to OPEN, and asks about it ("how has my rating moved since September?").

## What the owner chooses

**Already decided.**

- 2026-11-24, on #250: the server signs in as the player through Log in with OPEN, and only reads.
- 2026-12-29: OPEN hosts it, in one App Platform container at $5.00 a month.

**Still open.**

| Choice | Recommendation | What another answer means |
| --- | --- | --- |
| 1. Which assistants may connect? | Only ones OPEN has reviewed, one approval each | If any assistant can register itself, nobody reviews who receives players' data |
| 2. What may it read? | What the player sees in the app, through one new scope, `players:read`, used only for this server | The read scopes we have show too little, and `profile:read`, despite its name, can write |
| 3. Where does it run? | In its own App Platform app, apart from production | In the production app, it costs the same but shares that app's deploys and network |
| 4. Where does the code live? | A new public repository, `openpickleball/mcp` | In this repository, it is tied to the backend's license and releases |
| 5. Which license? | Apache-2.0 | AGPL makes it harder for other apps to include it |

## Context

[ADR 0031](0031-rating-lookup-and-history.md) keeps players and ratings behind sign-in, except that approved partners can read ratings ([ADR 0086](0086-partner-rating-reads.md)) and show a linked player's rating card. So a server with no sign-in would have no player tools.

**Why hosted.** A package on the player's computer costs nothing to host, but it needs a command line, and only assistants that can start a local program can use it. That leaves out assistants used in a web browser or on a phone, which is where most players are. The first version of this record proposed the package; it is under Alternatives.

**What that changes.** MCP has [authorization rules](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) for servers reached over HTTP, and this server must follow them. The assistant, not OPEN's server, is the OAuth client: it sends the player to sign in and keeps the tokens.

Log in with OPEN ([ADR 0115](0115-log-in-with-open.md)) is built for platforms that keep a client secret. Assistants usually connect as public clients, which have none. OPEN refuses those today, and ADR 0115 left them to this decision. The operations the server needs take only a signed-in session, not an OAuth token.

## Decision

### 1. Signing in

1. The assistant calls the server with no token and gets a 401 that points to the server's metadata.
2. The metadata names `https://app.openpb.org` as the place to sign in.
3. The assistant opens OPEN's authorize page in the player's browser. The player signs in, two-factor included, and allows or denies.
4. The browser returns to the assistant with a one-time code, which it exchanges for tokens.

This is the flow platforms use today (authorization code with PKCE, `S256` only), without the client secret.

**Return addresses** stay https only and must match exactly, as in ADR 0115. An assistant that returns to a program on the player's own computer (a loopback address) cannot connect at first. It needs the exception described under Alternatives, and could be added later.

**The token is for this server only.** The assistant must name `https://mcp.openpb.org/mcp` as the `resource` ([RFC 8707](https://www.rfc-editor.org/rfc/rfc8707)) when it asks for authorization and for a token.

- OPEN would refuse `players:read` without exactly that resource, and that resource with any other scope.
- The server would refuse a token that does not name it.
- django-oauth-toolkit treats a token with no resource as good anywhere, so both checks must be ours.

**The player is asked every time.** A remembered consent ([ADR 0116](0116-remembered-link-consent.md)) would not skip the page for these clients. Connecting is rare, and one click guards against a sign-in the player did not start. The page would name the assistant and the address it returns to.

**Token lifetimes** stay as today ([ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md)). An access token lasts one hour. A refresh token is replaced on each use and ends after about 30 days unused. If an old one comes back, that whole sign-in ends.

### 2. Which assistants may connect

Each assistant is one Partner Application, approved by moderators like any platform: once for production and once for Log in with OPEN. The approval rules would need a reviewed exception for a client with no secret and no Scope Set, limited to the sign-in and refresh grants.

MCP names three ways for a client to be known:

| Way | Use it? |
| --- | --- |
| **Registered ahead of time.** OPEN gives the assistant a client id | Yes, when an assistant needs it. The player may have to paste the id in |
| **[Client ID metadata document](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration).** The client id is a web address that describes the assistant | Yes, and preferred: the player pastes only the server's address |
| **Dynamic registration.** Any program registers itself | No. Nobody reviews it, against [ADR 0064](0064-organizer-and-application-vetting.md), and MCP has deprecated it |

**Only reviewed documents.** OPEN would accept a metadata document only at an exact address a moderator approved, never any address on a host. django-oauth-toolkit 3.4.2 can read these documents, but it creates the application itself, checks only the host, and fetches again when its copy is old. So a changed return address must not take effect until a moderator reviews it. The fetch would go through `apps/outbound_http` ([ADR 0065](0065-outbound-http-client.md)).

**To settle first:**

- **Which assistants come first.** Check then what each one supports. [Claude](https://claude.com/docs/connectors/building/authentication) supports metadata documents. No other assistant has been checked.
- **Who approves them.** Our rules need an owner Account and two other moderators, all with two-factor: three people. An application owned by a verified Organizer needs one moderator, so two people, but OPEN would first have to be verified as an Organizer.

### 3. What it may read

One new scope, `players:read`: "Read OPEN as the signed-in player sees it: players, ratings, matches, stats, rankings, clubs, events, and match predictions."

The scopes we have do not fit:

- **`profile:read` can write.** It also opens `PUT /api/v1/me/platform-link`.
- **`ratings:read` allows more than reading.** It lets a linked app show the player's rating card on its websites ([ADR 0149](0149-rating-card-only-on-linked-apps.md)).
- **The `read_only` Scope Set** can change webhooks, and Scope Sets are for tokens with no player.

**Only assistants approved for this server could hold `players:read`.** It reaches more than any partner: they have no search ([ADR 0018](0018-player-search-by-display-name.md)) and no rankings ([ADR 0074](0074-player-rankings.md)). Giving it to another application would need its own decision.

**How the server reaches the API.** MCP says a server [must not pass on the token it received](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/security-considerations). So for each tool call the server would trade the player's token for a second one:

1. The server sends the player's token to a new OPEN endpoint, with a secret of its own that proves it is OPEN's server.
2. OPEN checks both: the token is live, holds only `players:read`, names this server, and belongs to an assistant that is still approved.
3. OPEN returns a token that works on the API only, for at most 60 seconds, and ends when the player's own token ends.

django-oauth-toolkit has no such exchange, so OPEN would write it. It is security-sensitive (hard rule 8): the server's secret alone must never yield a player's token.

**Which operations accept it.** A fixed list of `GET` operations, those in #252 and one new one below, would accept this second token beside the app's session. They would refuse the assistant's own token, and partner operations would refuse both. The request then acts as the player's Account. So:

- Privacy rules run unchanged, in the same code as the app's.
- The assistant and the app share the player's request limits. A limit per application would make every player of one assistant share it.
- The app's holds still apply. A player must accept new agreements first ([ADR 0082](0082-holding-an-account-until-it-accepts-new-agreement-versions.md)). An Account that must have two-factor and does not is refused ([ADR 0043](0043-mfa-totp-and-recovery-codes.md)), and one that turned it on after connecting signs in again.
- These operations stay outside the partner API promise ([ADR 0121](0121-partner-api-versioning-and-deprecation.md)).

The server also needs the player's own OPEN Code. A small new `GET` operation would return only that and the profile address. Neither existing one fits: `/api/v1/me` is a partner operation with one limit per application, and `/api/v1/me/player` returns the full name and birth year and month.

### 4. Why ADR 0031 still holds

No operation loses its sign-in. The token shows the signed-in player only what the app shows them.

**What changes is where the answer goes: the assistant's provider receives what a tool returns, other players' names and ratings included.** It also holds the player's token. The consent page, the guide (#257), and the Privacy Policy must all say so before the first release.

### 5. Players aged 13 to 17

They could use it. Issue #250 says not until 18, but [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) changed that later. An Account with no Player cannot link, and neither can a player whose birth year and month were removed. OPEN's page tells them so without naming an age. If they deny the request, the assistant learns only that access was denied.

### 6. Where it runs

**One container, $5.00 a month.** App Platform's smallest size, `apps-s-1vcpu-0.5gb`: 512 MiB of memory and 50 GiB of outbound transfer, the size production's `web`, `worker`, and `beat` use. [Price](https://docs.digitalocean.com/products/app-platform/details/pricing/) checked 2026-12-29.

| | Before | After |
| --- | --- | --- |
| Production | $45.15 | $45.15 |
| MCP server | none | $5.00 |
| **Total** | **$45.15** | **$50.15** |
| Total once the off-platform backup is on ($9.00) | $54.15 | $59.15 |

OPEN pays for no AI model: the player's assistant runs it. More transfer is $0.02 per GiB, and tool answers are small.

**Its own app, `open-mcp`,** in the same DigitalOcean team, at `mcp.openpb.org`. It would call `https://api.openpb.org` like any client. It gets no database, no Valkey, and no backend setting or key, so a flaw in it reaches only what its tokens reach. Its deploys never touch production.

**It keeps nothing.** No database, no disk, no sessions, no cache of players' data. The current MCP protocol has no sessions, so any container can answer any request, and a restart loses nothing.

**One container means no spare.** A restart or a failed host stops the assistant's tools for a short time. The app, the API, and ratings are not affected. A second or larger container would cost at least $10.00 in total, and is its own budget decision.

**To check before release:** that the server fits in 512 MiB under a made-up load. If it does not, the next size is $10.00, and the owner decides.

### 7. Keeping it safe

- **Request limits at the token endpoint.** Today `/oauth/token/` allows 30 requests a minute and 1,000 a day from one IP address. An assistant's provider sends every player's token requests from a few addresses, so those limits would lock players out. An approved assistant needs a limit of its own. The new exchange needs one too, because all its requests come from our server.
- **Limits at the server.** It would cap the size of a request, the time of each API call, and the number of requests at once, so one player cannot use up the container.
- **Web page requests.** It would check the `Origin` header and answer 403 to one it does not allow, as [MCP requires](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http).
- **No leaks.** No token, question, tool input, or tool output in logs, errors, or Sentry. Logs hold the tool's name, the result code, the time taken, and a request ID.
- **Stopping access.** The player removes the assistant under Connected apps, which ends its tokens at once ([ADR 0117](0117-player-removes-a-linked-app.md)). OPEN can suspend one assistant for everyone. A password change does not end linked apps' tokens, as today.
- **Watching it.** A health check, the same alerts as `web` ([ADR 0088](0088-readiness-query-bound-and-app-platform-alerts.md)), and a line on the status page.

### 8. Keeping it read-only

Four things would each stop a write:

1. The token holds one scope, and it only reads.
2. OPEN accepts the token only on the fixed list of `GET` operations in section 3. A test would fail on any other.
3. The server's API client can send only `GET`. Its only `POST` goes to the exchange.
4. No tool writes.

Tools would also carry MCP's `readOnlyHint`. That is no protection: clients [must treat tool annotations as untrusted](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) unless they come from a trusted server.

### 9. Home

`openpickleball/mcp`, new and public, with its own checks and releases.

- **Not this repository.** Here a release starts a production deploy, and the code is a Django project under AGPL.
- **Not `openpickleball/clients`.** [ADR 0142](0142-generated-partner-clients.md) keeps that one for partner operations, for servers that hold a client secret, on the backend's version numbers.

Issues to transfer: **#251, #252, #256, and #257**. The epic, #249, stays here. The owner would create the repository, the App Platform app, and the DNS record, and register the assistants.

### 10. License

Apache-2.0. Our [licensing policy](https://github.com/openpickleball/.github/blob/main/LICENSING.md) gives it to SDKs, client libraries, and integration libraries like this one, so that any app can integrate, closed-source ones included. No code would be copied from this repository, which is AGPL. The `mcp` package it builds on is MIT.

### 11. Language, releases, and versions

- **Python**, with the [official MCP SDK](https://github.com/modelcontextprotocol/python-sdk), version 2 ([2.4.1](https://pypi.org/project/mcp/) on 2026-12-24), over [Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http).
- **A container image**, `ghcr.io/openpickleball/mcp`, deployed by digest after one person approves, as production is. It is not published to PyPI.
- **It targets `/api/v1/`** and is checked against the signed `openapi.json` of one named backend release ([ADR 0120](0120-github-attestations-for-release-assets.md)). Those operations can change with the app, so #256's check has to catch that. The server has its own version numbers.

## Consequences

- Accepting this does not start the work or the cost now. The epic (#249) starts after the API is stable, after v0.4, and the $5.00 starts when the app is created.
- OPEN runs one more public service: patches, alerts, and incidents included.
- More players can use it, and a fix reaches everyone at once.
- **Some work has no issue yet.**
  - Backend: public clients and their approval rules, reviewed metadata documents, the scope, the `resource` checks, the token exchange, the second sign-in on the listed operations, the new operation, limits per assistant, and asking for consent every time.
  - Discovery: `/.well-known/oauth-authorization-server` on `app.openpb.org`, which goes to the PWA today, so production's routes need a rule for it.
  - PWA: the new consent text.
  - Hosting: the app's spec, the DNS record, deploys, alerts, and README's cost table.
  - Privacy Policy: the wording section 4 asks for.
  - Local sandbox: a way for contributors to run the server and sign in with made-up players.
- #249, #251, and #257 still describe a package the player runs, and list a hosted server as out of scope. They need rewriting if this is accepted.
- If accepted, this amends ADR 0115 (public clients), ADR 0116 (remembered consent), [ADR 0067](0067-partner-bearer-authentication.md) and [ADR 0030](0030-api-throttling.md) (a player's token on the app's operations, counted per Account), and ADR 0068 (public clients, the exchange, and limits at the token endpoint).

## Alternatives considered

**Where it runs**

- **A package on the player's computer** (this record's first proposal). Free to host, and OPEN would run no new service. Not chosen: it needs a command line, and assistants on the web and on phones cannot use it. It would also need `http` return addresses on the player's computer (`127.0.0.1` and `[::1]`, any port, [RFC 8252](https://www.rfc-editor.org/rfc/rfc8252)) and tokens in the computer's password store. It could still come later, from the same tools.
- **Inside the backend's `web` service.** Adds $0.00, but assistants' requests would compete with the player app for one 512 MiB container, and every change would follow the backend's releases and license.
- **A container in the production app.** Also $5.00. It would share production's app spec, deploys, and private network, for no gain.
- **Two containers, or a larger one.** At least $10.00 in total. Nothing shows the need yet.
- **A path such as `api.openpb.org/mcp`.** It saves one DNS record, but ties the address to the backend's app.

**Signing in**

- **Reading with no sign-in.** Rejected by the owner. No player tools unless ADR 0031 changes.
- **The app's session token.** Rejected by the owner. It has full access to the Account, writes included.
- **Passing the assistant's token straight to the API.** Simpler, with no exchange to build, but MCP forbids it. The token an assistant's provider holds would then work on OPEN's API directly.
- **A token the player pastes into the assistant.** Long-lived, and easy to share by mistake.

**Registering and scopes**

- **Any metadata document, or any on a listed host.** Easier for new assistants, but no moderator would review who receives players' data.
- **One scope for each kind of data.** More for the player to read and allow, and nothing needs the split yet.

**Building it**

- **TypeScript.** The engine and backend are Python, so it adds a toolchain.
- **FastMCP.** A separate package. The official SDK is enough for tools this thin.
