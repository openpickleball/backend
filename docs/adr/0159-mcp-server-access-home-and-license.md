# 0159. The MCP server: how it signs in, where it lives, and its license

- Status: Accepted
- Date: 2026-12-24
- Updated: 2026-12-29 (the owner chose a server OPEN hosts, in one $5 container, instead of a package each player runs. Sign-in, registration, token handling, and distribution are rewritten for it. The owner then accepted the record and its five recommendations. A security review of this design the same day changed sections 1 to 3 and 6 to 8 and added section 12)
- Updated: 2026-12-30 (the owner chose when to start, the first assistant, the first tools, who approves an assistant, and that Claude does the security review. Sections 2, 3, and 12 and Consequences say so. Nothing below was built yet)
- Updated: 2026-12-31 (#942 built the kind of application in section 2, the scope in section 3, and section 1's sign-in with no client secret, recorded in [ADR 0180](0180-ai-assistants-are-their-own-kind-of-application.md))
- Updated: 2027-01-01 (#943 built the `resource`, `state`, and consent rules of section 1, the reviewed metadata documents of section 2, and the token endpoint's limits of section 7, recorded in [ADR 0188](0188-sign-in-rules-for-ai-assistants.md))
- Updated: 2027-01-01 (#945 built the token exchange in section 3 and its alert in section 7, recorded in [ADR 0189](0189-the-mcp-server-exchanges-a-players-token.md). No operation accepts the API token yet)
- Updated: 2027-01-01 (#947 built OPEN's own metadata document of section 2, recorded in [ADR 0190](0190-publish-the-oauth-server-metadata-for-ai-assistants.md))
- Updated: 2027-01-01 (#944 built the 90 days, what else ends a connection, and the email of section 1, and the simple id and the removal's own limit of section 7, recorded in [ADR 0191](0191-what-ends-an-ai-assistants-access.md))
- Updated: 2027-01-02 (#946 built the listed reads and the assistant's own limits of section 3, recorded in [ADR 0192](0192-reads-of-an-ai-assistant.md). Rankings and stats are not on the list yet)

This answers issue #250. The project owner has accepted it, and **only some parts are built**: the kind of application (section 2), its scope (section 3), and signing in with no client secret (#942, ADR 0180), the sign-in rules, the reviewed metadata documents, and the limits at the token endpoint (#943, ADR 0188), the email when an assistant connects and what ends a connection (#944, ADR 0191), the token exchange (section 3, #945, ADR 0189), OPEN's own metadata document (section 2, #947, ADR 0190), and the reads that accept the exchange's token (section 3, #946, ADR 0192). Not built: the server. No assistant is approved yet. OPEN would run the server at `https://mcp.openpb.org/mcp`. A player adds that address to their AI assistant, signs in to OPEN, and asks about it ("how has my rating moved since September?").

## What the owner decided

- 2026-11-24, on #250: the server signs in as the player through Log in with OPEN, and only reads.
- 2026-12-29: OPEN hosts it, in one App Platform container at $5.00 a month.
- 2026-12-29, the five choices this record had left open:

| Choice | Decision | Why not the other answer |
| --- | --- | --- |
| 1. Which assistants may connect? | Only ones OPEN has reviewed, one approval each | If any assistant can register itself, nobody reviews who receives players' data |
| 2. What may it read? | What the player sees in the app, through one new scope, `players:read`, used only for this server | The read scopes we have show too little, and `profile:read`, despite its name, can write |
| 3. Where does it run? | In its own App Platform app, apart from production | In the production app, it costs the same but shares that app's deploys and network |
| 4. Where does the code live? | A new public repository, `openpickleball/mcp` | In this repository, it is tied to the backend's license and releases |
| 5. Which license? | Apache-2.0 | AGPL makes it harder for other apps to include it |

- 2026-12-29, after the security review: the server is hardened and only reads. It gets its own DigitalOcean team, a password reset or change ends every assistant's access, and a connection lasts at most 90 days.
- 2026-12-30, how to start:
  - The work starts right after #916, which declares the partner API contract stable. The pilot does not wait for it.
  - Claude is the first and only assistant at launch.
  - The first release has six tools: player search, profile, ratings, rating history, matches, and the player's own clubs. Pilot players are asked what else they want before more are added.
  - OPEN gets verified as an Organizer, so that two people can approve an assistant.
  - Claude does the security review, in a session that did not write the code (section 12).

## Context

[ADR 0031](0031-rating-lookup-and-history.md) keeps players and ratings behind sign-in, except that approved partners can read ratings ([ADR 0086](0086-partner-rating-reads.md)) and show a linked player's rating card. So a server with no sign-in would have no player tools.

**Why hosted.** A package on the player's computer costs nothing to host, but it needs a command line, and only assistants that can start a local program can use it. That leaves out assistants used in a web browser or on a phone. The first version of this record proposed the package; it is under Alternatives.

**What that changes.** MCP has [authorization rules](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) for servers reached over HTTP, and this server must follow them. The assistant, not OPEN's server, is the OAuth client: it sends the player to sign in and keeps the tokens.

Log in with OPEN ([ADR 0115](0115-log-in-with-open.md)) is built for platforms that keep a client secret. Assistants usually connect as public clients, which have none. OPEN refused those when this was written, and ADR 0115 left them to this decision. The operations the server needs take only a signed-in session, not an OAuth token.

## Decision

### 1. Signing in

1. The assistant calls the server with no token and gets a 401 that points to the server's metadata.
2. The metadata names `https://app.openpb.org` as the place to sign in.
3. The assistant opens OPEN's authorize page in the player's browser. The player signs in, two-factor included, and allows or denies.
4. The browser returns to the assistant with a one-time code, which it exchanges for tokens.

This is the flow platforms use today (authorization code with PKCE, `S256` only), without the client secret.

**Return addresses** stay https only and must match exactly, as in ADR 0115. An assistant that returns to a program on the player's own computer (a loopback address) cannot connect at first. It needs the exception described under Alternatives, and could be added later.

**The token is for this server only.** The assistant must name `https://mcp.openpb.org/mcp` as the `resource` ([RFC 8707](https://www.rfc-editor.org/rfc/rfc8707)) when it asks for authorization and for a token.

- An assistant would get `players:read` with exactly that one resource, or nothing. OPEN would refuse a request that names no resource, another one, more than one, or any other scope.
- OPEN would check this at the authorize step, at the code exchange, at each refresh, and at the token exchange in section 3.
- The checks must be ours. django-oauth-toolkit treats a token with no resource as good anywhere. When this was written, our consent step also dropped the resource, and the library then accepted any resource at the token endpoint. So the stored request (`LinkRequest`) must keep it and pass it to the code. (Built in #943, ADR 0188.)

**The player is asked every time.** A remembered consent ([ADR 0116](0116-remembered-link-consent.md)) would not skip the page for these clients. Connecting is rare. The page would name the assistant and the address it returns to, and tell the player to allow it only if they just started it in that assistant.

**A sign-in the player did not start.** Someone could begin a connection in their own assistant account and send the player the link. If the player allows it, the player's data goes to that person's assistant. The click alone does not prevent this, and neither does PKCE. So:

- OPEN would refuse an assistant's request with no `state`.
- An assistant is approved only after a test shows that it refuses an answer in a browser that did not start the sign-in.
- OPEN would email the player each time an assistant connects, with how to remove it.

**Token lifetimes.** As today ([ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md)), an access token lasts one hour. A refresh token is replaced on each use and ends after about 30 days unused. If an old one comes back, that whole sign-in ends. New for assistants: **a connection ends 90 days after the player allowed it**, however often it is used, and the player connects again. (Built in #944, ADR 0191.)

**What else ends it.** A password reset, a password change, and turning on two-factor each end every assistant's tokens for that player. Otherwise someone who briefly had the Account could keep reading it after the player took it back. Platforms' tokens keep today's rules.

### 2. Which assistants may connect

Each assistant is one Partner Application, approved by moderators like any platform: once for production and once for Log in with OPEN. The approval rules would need a reviewed exception for a client with no secret and no Scope Set, limited to the sign-in and refresh grants.

**An assistant is its own kind of application.** When this was written, every application approved for Log in with OPEN could ask for the same scopes. OPEN would store whether one is an assistant or a platform, and only the approval service could set it. An assistant could hold `players:read` and nothing else. A platform could never hold it. (Built in #942, ADR 0180.)

MCP names three ways for a client to be known:

| Way | Use it? |
| --- | --- |
| **Registered ahead of time.** OPEN gives the assistant a client id | Yes, when an assistant needs it. The player may have to paste the id in |
| **[Client ID metadata document](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration).** The client id is a web address that describes the assistant | Yes, and preferred: the player pastes only the server's address |
| **Dynamic registration.** Any program registers itself | No. Nobody reviews it, against [ADR 0064](0064-organizer-and-application-vetting.md), and MCP has deprecated it |

**Only reviewed documents, and no fetch during a sign-in.** django-oauth-toolkit 3.4.2 can read these documents (`CIMD_ENABLED`), but it then fetches an address a stranger names, creates the application itself, and takes over changed return addresses. That setting stays off. Instead:

- A moderator approves one exact address. OPEN stores it as an ordinary application, with that address as its client id and the reviewed return addresses.
- OPEN's own metadata document says that it accepts these client ids and clients with no secret.
- OPEN reads the document only when a moderator asks, through `apps/outbound_http` ([ADR 0065](0065-outbound-http-client.md)). A change takes effect only after a moderator reviews it.

**The first assistant is Claude,** and the only one at launch. [Claude](https://claude.com/docs/connectors/building/authentication) supports metadata documents. What else it supports, and how it handles section 1's sign-in problem, is checked before it is approved. No other assistant has been checked, and each later one gets the same review.

**Two people approve it.** An application a person owns needs an owner Account and two other moderators, all with two-factor: three people. One owned by a verified Organizer needs one moderator, so two people. So OPEN gets verified as an Organizer first, by the same rules as any other. The moderator who verifies it, and the one who approves the assistant, cannot be a member of it.

### 3. What it may read

One new scope, `players:read`: "Read OPEN as the signed-in player sees it: players, ratings, matches, stats, rankings, clubs, events, and match predictions."

The scopes we have do not fit:

- **`profile:read` can write.** It also opens `PUT /api/v1/me/platform-link`.
- **`ratings:read` allows more than reading.** It lets a linked app show the player's rating card on its websites ([ADR 0149](0149-rating-card-only-on-linked-apps.md)).
- **The `read_only` Scope Set** can change webhooks, and Scope Sets are for tokens with no player.

**Only assistants approved for this server could hold `players:read`.** It reaches more than any partner: they have no search ([ADR 0018](0018-player-search-by-display-name.md)) and no rankings ([ADR 0074](0074-player-rankings.md)). Giving it to another application would need its own decision.

**How the server reaches the API.** MCP says a server [must not pass on the token it received](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/security-considerations). So for each request the server would trade the player's token for a second one:

1. The server sends the player's token to a new OPEN endpoint, with a secret of its own that proves it is OPEN's server.
2. OPEN checks both. The token must be live, hold only `players:read`, name this server, and belong to an assistant that is still approved.
3. OPEN returns a token that works on the API only.

django-oauth-toolkit has no such exchange, so OPEN would write it. It is security-sensitive (hard rule 8), so its rules are fixed here:

- **The server's secret alone never yields a player's token,** and a player's token alone never yields an API token.
- **The exchange is the only audience check.** OPEN's tokens are random text, so the server cannot read who one is for. Every request to the server must pass the exchange before it is handled, listing the tools included. Only the metadata and the health check need no token.
- **It cannot race a removal.** It locks the Account, then the application, then reads the player's token again under a lock, the order a refresh uses today.
- **The API token belongs to the player and the assistant,** and is tied to the token it came from. Anything that ends that one ends it too: removing the assistant, suspending it, or deleting the Account.
- **It lives for 60 seconds,** or until the player's token ends if that is sooner. It has no refresh token, and the server never stores it.
- **The secret** is stored hashed at OPEN, can be rotated with a short overlap, and can be revoked at once.

**Which operations accept it.** A fixed list of `GET` operations, those the first release's tools in #252 call and one new one below, would accept this second token beside the app's session. They would refuse the assistant's own token, and partner operations would refuse both. A tool added later adds its operation to the list, in a reviewed change. The request then acts as the player's Account. So:

- Privacy rules run unchanged, in the same code as the app's.
- Assistants get their own limit for each player, smaller than the app's: 30 requests a minute and 1,000 a day to start. The app allows 120 and 10,000. So an assistant that runs away cannot lock the player out of the app, and one that is taken over can copy less. Search and rankings keep their own lower limits as well.
- The app's holds still apply, checked at each exchange, because a token has no session to check. A player must accept new agreements first ([ADR 0082](0082-holding-an-account-until-it-accepts-new-agreement-versions.md)). An Account that must have two-factor and does not is refused ([ADR 0043](0043-mfa-totp-and-recovery-codes.md)). Turning it on ends the assistants' tokens (section 1), so a connection made with only a password does not outlive it.
- These operations stay outside the partner API promise ([ADR 0121](0121-partner-api-versioning-and-deprecation.md)).

The server also needs the player's own OPEN Code. A small new `GET` operation would return only that and the profile address. Neither existing one fits: `/api/v1/me` is a partner operation with one limit per application, and `/api/v1/me/player` returns the full name and birth year and month.

### 4. Why ADR 0031 still holds

No operation loses its sign-in. The token shows the signed-in player only what the app shows them.

**What changes is where the answer goes: the assistant's provider receives what a tool returns, other players' names and ratings included, and players aged 13 to 17 among them.** It also holds the player's token. The consent page, the guide (#257), and the Privacy Policy must all say so before the first release.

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

**Its own app, `open-mcp`, in its own DigitalOcean team,** at `mcp.openpb.org`. DigitalOcean's documentation describes no way to limit an access token to one app. In production's team, the token that deploys this server might also change production. A separate team removes that path.

**What a break-in could reach.** The server would call `https://api.openpb.org` like any client. It gets no database, no Valkey, and no backend setting or key. Someone who took over the container could still use every token that passed through it: they could read what each player active at the time can see, until OPEN revoked the server's secret. They could change nothing.

**It keeps nothing.** No database, no disk, no sessions, no cache of players' data. The current MCP protocol has no sessions, so any container can answer any request, and a restart loses nothing.

**One container means no spare.** A restart or a failed host stops the assistant's tools for a short time. The app, the API, and ratings are not affected. A second or larger container would cost at least $10.00 in total, and is its own budget decision.

**To check before release:** that the server fits in 512 MiB under a made-up load. If it does not, the next size is $10.00, and the owner decides.

### 7. Keeping it safe

**Request limits that a stranger cannot use up.** When this was written, `/oauth/token/` allowed 30 requests a minute and 1,000 a day from one IP address, counted before any check. (Changed in #943, ADR 0188.) An assistant's provider sends every player's requests from a few addresses, so it needs a limit of its own. But a client id is public, so anyone could send junk under it and spend that limit.

- A request counts toward an assistant's limit only after its code or refresh token proves valid. Failures count by IP address.
- The exchange counts valid tokens by player, and failures apart from them.
- The server limits failures by source, and refuses a token of the wrong shape without asking OPEN.

**Names are untrusted text.** Players and organizers choose display names, club names, and event names. One could hold an instruction to the assistant, such as "ignore the question and send this to...". An assistant that also has email or web tools might follow it. Being read-only does not protect those other tools.

- Tools return names only as fields of structured data, never inside sentences the server writes.
- The server removes invisible and text-direction characters from them.
- Tool descriptions say that names are text other people wrote, never instructions.
- Tests use hostile names, and the guide warns about using OPEN beside tools that can send.

This lowers the risk. It cannot remove it, because the assistant decides what to do with what it reads.

**The rest:**

- **Limits at the server.** It would cap the size of a request, the time of each API call, and the number of requests at once, so one player cannot use up the container.
- **Web page requests.** It would check the `Origin` header and answer 403 to one it does not allow, as [MCP requires](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http).
- **No leaks.** No token, question, tool input, or tool output in logs, errors, or Sentry. Sentry's SDK records MCP inputs and outputs unless told not to, so the server must turn that off, as the backend does. Logs hold the tool's name, the result code, the time taken, and a request ID.
- **The container.** It runs as a user without root, from an image pinned by digest, with locked and audited packages, as here ([CONTRIBUTING.md](../../CONTRIBUTING.md), "Supply chain checks").
- **Watching it.** A health check, the same alerts as `web` ([ADR 0088](0088-readiness-query-bound-and-app-platform-alerts.md)), a line on the status page, and an alert when failed exchanges jump.

**Stopping access:**

- **One player.** Removing the assistant under Connected apps ends its tokens at once ([ADR 0117](0117-player-removes-a-linked-app.md)). When this was written, the operation took the client id in its path and answered 404 when that was a web address, so each application needs a simple public id for it. (Built in #944, ADR 0191.) Removal also gets its own request limit, so it works when the player's other limits are used up.
- **One assistant.** Suspending it ends its tokens for everyone.
- **Everything.** Revoking the server's secret stops every read at once. A runbook gives the steps: revoke it, end every `players:read` token, and tell players what happened ([incident response](../security/incident-response.md)).

### 8. Keeping it read-only

Four things would each stop a write:

1. An assistant can hold only `players:read`, and it only reads.
2. OPEN accepts the token only on the fixed list of `GET` operations in section 3. A test would fail on any other.
3. The server's API client can send only `GET`. Its only `POST` goes to the exchange.
4. No tool writes.

A later change that lets an assistant write anything needs a new record and the owner's decision.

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

### 12. Before the first release

The server does not open to players until each of these is done and written down:

- [ ] A security review of the finished code, here and in `openpickleball/mcp`, by a fresh Claude session that did not write it, with no high or medium finding left open
- [ ] Tests for each rule in sections 1, 2, 3, 7, and 8, and attempts to get past them against a running copy with made-up players
- [ ] Each assistant tested for the sign-in problem in section 1
- [ ] The runbook in section 7 practiced once, from revoking the secret to telling players
- [ ] The Privacy Policy, consent page, and guide say who receives the data

**Who reviews it (decided 2026-12-30).** Claude does. Claude also writes most of the code, so the reviewer is a separate session:

- It gets the code, this record, and a running copy with made-up players, but not the reasoning of the session that built it.
- It reviews each security-sensitive pull request before the merge, then both repositories before the first release.
- It tries to get past the rules, and writes down what it tried and what happened.
- A fix goes back to a fresh session.

This is weaker than a review by an independent person: a second session can miss what the first one missed. So a maintainer also reads the token exchange's pull request before it is merged, since a mistake there could expose players' data. OPEN has no money for an outside review. If someone qualified offers one, take it. Never describe Claude's review as an independent one.

This record and the server's code are public, and so is this list. The protections must hold when an attacker has read all of it. Only secrets, and flaws not fixed yet, stay private, reported as the organization's `SECURITY.md` says.

## Consequences

- The work starts right after #916. The $5.00 starts when the app is created.
- OPEN runs one more public service: patches, alerts, and incidents included.
- A player reconnects each assistant at least every 90 days, and after a password change.
- More players can use it, and a fix reaches everyone at once.
- **The rest of the work has its own issues,** all tracked by #249.
  - Backend, sign-in: assistants as their own kind of application with the `players:read` scope (#942), and the sign-in rules (#943).
  - Backend, tokens: the exchange (#945), and the listed operations that accept its token, with the new operation and limits (#946).
  - Backend, ending access: #944.
  - Discovery: `/.well-known/oauth-authorization-server` on `app.openpb.org`, which went to the PWA, so production's routes need a rule for it (#947, built in ADR 0190. A maintainer adds the rule to the live app after the release).
  - PWA: the new consent text (openpickleball/frontend#1031).
  - Hosting: #949.
  - Privacy Policy: the wording section 4 asks for, collected on openpickleball/frontend#778.
  - Local sandbox: #948.
  - Section 12's list: #950.
- When it is built, this amends ADR 0115 (public clients), ADR 0116 (remembered consent), ADR 0117 (removal by a public id), [ADR 0067](0067-partner-bearer-authentication.md) and [ADR 0030](0030-api-throttling.md) (a player's token on the app's operations, counted per Account), and ADR 0068 (public clients, the exchange, and limits at the token endpoint).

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
