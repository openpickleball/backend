# 0188. The sign-in rules for AI assistants

- Status: Proposed
- Date: 2027-01-01
- Updated: 2027-01-01 (#944 built the simple id of a linked app, the email at each connection, and what else ends one, [ADR 0191](0191-what-ends-an-ai-assistants-access.md))
- Amends: [ADR 0115](0115-log-in-with-open.md) (an assistant must send a `resource` and a `state`), [ADR 0116](0116-remembered-link-consent.md) (a remembered consent never skips the page for an assistant), and [ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md) (how the token endpoint limits an assistant's requests)

This answers issue #943. It builds most of the sign-in rules of [ADR 0159](0159-mcp-server-access-home-and-license.md), sections 1, 2, and 7, which the project owner accepted, for the kind of application [ADR 0180](0180-ai-assistants-are-their-own-kind-of-application.md) added. It records the details ADR 0159 left open.

## Context

django-oauth-toolkit treats a token with no `resource` as good anywhere, and OPEN's consent step dropped the `resource`. A remembered consent could skip the page for an assistant. An assistant's provider sends every player's requests from a few addresses, so the limit for each IP address fits it badly, and its client id is public, so anyone can send requests under it.

## Decision

### The address and the scope

**Exactly one `resource`, `https://mcp.openpb.org/mcp`, and exactly `players:read`.** OPEN checks both at the authorize step, at the player's approval, at the code exchange, and at each refresh, and once more just before it stores a token. The address is compared as a whole string, so a trailing slash is another address. The error for a `resource` is `invalid_target` (RFC 8707). The address is a constant in the code, not a setting.

**The stored request, the code, and both tokens carry it.** A code or refresh token stored without it is refused. OPEN never fills it in for the assistant.

**A `scope` may be left out at the exchange and at a refresh,** where OAuth does not ask for one. If it is sent, it must be `players:read`.

**No `state`, no sign-in.** An empty or blank one counts as none.

**Platforms keep today's rules.** They may send no `state`, and the authorize step still ignores a `resource` from them.

### Consent

**The player is asked every time.** Approving still writes the Link Consent, because the player's list of connected apps and the data export read it. It never approves anything for an assistant.

**The consent page gets what it has to show:** whether the application is an assistant, and the address it returns to.

### Limits at the token endpoint

| Request | Counted |
| --- | --- |
| A code or refresh token that is not a live one of that assistant | By IP address first, as for everyone |
| A live one | By player and assistant together |
| A live one that is then refused, other than by a limit | By IP address too |
| A request that passed every check | Toward the assistant's own limit, just before the token is stored |

- **The assistant's own limit** is 600 requests a minute and 100,000 a day (`OAUTH_ASSISTANT_THROTTLE_PER_MINUTE`, `OAUTH_ASSISTANT_THROTTLE_PER_DAY`). One connected player needs about 24 a day, because an access token lasts an hour.
- **A live code or refresh token works even when its IP address is over the limit.** Otherwise a stranger could make the assistant's provider send junk, use up its address, and stop the sign-in of every player behind it.
- **The limit for each player** of an assistant is 10 requests a minute and 100 a day (`OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE`, `OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY`). That is enough for a few connections at once, and low enough that it takes many Accounts to use up the limit everyone shares.
- **A used refresh token still ends its sign-in when its IP address is over the limit.** Otherwise whoever stole a token could hide that the real one came back. It works once for each sign-in, and never gives out a token.
- A request refused by a limit gets a 429 and changes nothing, so the same code or token works later, while it lasts.
- Telling a live token from junk takes one database query before the count. An operation that takes a token already does the same with a bad one.

### Reviewed client ID metadata documents

**A moderator reads the document, and OPEN stores what it says.** The moderator types one exact address for an application already marked as an assistant. OPEN fetches it once through `apps/outbound_http`, checks it, and stores the address as the client id and the document's return addresses as the application's. It is an ordinary application from then on. No sign-in request ever fetches anything, and django-oauth-toolkit's own support (`CIMD_ENABLED`) stays off.

**What the document must say:** the same address as its `client_id`, `token_endpoint_auth_method` `none`, no `client_secret`, and 1 to 10 return addresses, every one https. It may be at most 16 KiB. One bad return address refuses the whole document, so OPEN never approves half of it.

**When it can change something:**

- The address, only before any approval, and only while the owner's production access request is open. The owner's own operations name an application by client id in the path, which a web address does not fit. For the same reason, a rejection before any approval gives the application an ordinary client id back, which also frees the address.
- The return addresses, only while no first production approval is pending, and no Log in with OPEN approval is given or pending. Otherwise reading a changed document changes nothing and says so. To take the change, a moderator withdraws Log in with OPEN, reads the document again, and the usual approval follows. The withdrawal ends the players' tokens, and they connect again. While a first production approval is pending, a moderator completes or rejects it first.

Each change records one `oauth_app.client_document` Audit Event. It also changes the review version, so an approval from a page opened before it is refused. In the admin, staff cannot edit the client id or the return addresses of such an assistant by hand, or type a client id that starts with `https://`.

## Consequences

- An assistant that does not send `resource` cannot connect. The MCP specification requires it.
- A consent page open during the deploy has a request without the address, so an assistant's is refused, and the player starts again. No assistant is approved yet.
- A change of an assistant's return addresses disconnects its players. That should be rare.
- A revoked application keeps its client id, so its address cannot be used again. Revocation is permanent.
- A player can remove such an assistant from Connected apps: that operation takes the simple id the list gives it, and still a web address (#944, ADR 0191).
- The metadata document that tells assistants about all this is #947 ([ADR 0190](0190-publish-the-oauth-server-metadata-for-ai-assistants.md)). The email when an assistant connects, and what else ends a connection, came with #944 (ADR 0191).

## Alternatives considered

- **Counting every request by IP address, and giving the assistant's addresses a higher limit.** OPEN would have to keep a list of a provider's addresses, and anyone who can make the provider send junk could still use that limit up.
- **Refusing everything from an IP address over the limit, live tokens included.** Simpler, but it lets a stranger stop an assistant for every player.
- **Keeping a changed document next to the approved one until a second review.** Players would stay connected, but it needs new fields and a second way to approve. It can be added if changes turn out to be common.
- **Reading the documents on a schedule to spot changes.** Nothing needs it: a changed document has no effect here, and the assistant's sign-in fails with an error if it uses a new return address.
- **Requiring return addresses on the document's own host.** Moderators see both, and a provider may have a good reason.
- **A setting for the address.** A wrong value would make tokens for another server. The sandbox's local address is #948's decision.
