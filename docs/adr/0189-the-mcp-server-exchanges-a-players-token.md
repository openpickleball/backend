# 0189. The MCP server exchanges a player's token for a short one

- Status: Accepted
- Date: 2027-01-01
- Amended by: [ADR 0192](0192-reads-of-an-ai-assistant.md) (#946: seven reads take the API token)
- Amends: [ADR 0159](0159-mcp-server-access-home-and-license.md) (section 3: what it left open about the exchange) and [ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md) (a fourth endpoint under `/oauth/`, with limits of its own)

This answers issue #945. [ADR 0159](0159-mcp-server-access-home-and-license.md), section 3, fixed the rules of the exchange. This record holds the details, and the choices that record left open.

## Context

An AI assistant holds a player's token that is good for OPEN's MCP server only. MCP forbids that server to pass the token on to OPEN's API. So the server trades it, for each request, for a second token that works on the API only. django-oauth-toolkit has no such exchange.

## Decision

**One endpoint, `POST /oauth/exchange/`.** It follows OAuth's token exchange ([RFC 8693](https://www.rfc-editor.org/rfc/rfc8693)). It is not part of `/oauth/token/`: that endpoint would count each of these requests by IP address before any check, so one server's traffic would use the limit up. The token endpoint still refuses this kind of request.

**The server proves itself first.** It sends HTTP Basic with the fixed client id `open-mcp` and its secret. Without a working secret, every request gets the same 401 before OPEN reads the body. So a stranger with a player's token learns nothing about it here.

**Then the player's token.** It has to be live, hold `players:read` and nothing else, name `https://mcp.openpb.org/mcp` and nothing else, and belong to an assistant that is still approved. Its Account has to be active, with a Player who could still connect an app. A platform can name the same address when it gets a player's token at `/oauth/token/`, and that token then carries it, so the address alone proves nothing. Any other token gets one answer, `invalid_subject_token`, which does not say why.

**Nobody can ask for more.** The request holds three fixed parameters, once each. OPEN refuses any other one, so nothing asks for a longer life, another scope, or another audience.

**The API token has a table of its own** (`partners.AssistantApiToken`), not the toolkit's. So no code that takes a player's token can take one of these by mistake: not a partner operation, a refresh, the linked apps page, or the exchange itself. The row holds the token's SHA-256, never the token.

**It lives 60 seconds, or until the player's token or the server's secret ends, if that is sooner.** The 60 is a constant, and the database refuses a longer row. No setting changes it.

**It is alive only while what it came from is.** Each lookup (`find_api_token`) reads the player's token, the application, the Account, and the server's secret again. So whatever ends one of them ends the API token at that moment, also an end that somebody adds later.

- The link to the player's token has no constraint in the database. With one, deleting a player's token could fail because an exchange added a row at the same moment, and a removal must never fail for that. A row that is left over is dead, and the daily cleanup deletes it.
- A refresh ends the assistant's old token, and its API tokens with it. The server then gets the 401 that makes the assistant send its new one.
- A change of password and a first two-factor method delete the player's token, and no player's token outlives the 90 days of its connection ([ADR 0191](0191-what-ends-an-ai-assistants-access.md)). Neither needs a rule of its own here.

**It cannot race a removal or a change of password.** The exchange locks the Account, then the application, then the player's token, and reads each again. That is the order a refresh uses, and the order of ADR 0191. The exchanges of one player wait for each other at the Account, while they hold nothing. So however many run, a removal or a change of password gets its turn. Whichever commits first, no working token is left after the end.

**The holds of the app apply.** An Account that has to set up two-factor, or to accept new agreements, gets 403 `interaction_required`, with a sentence that the server can show the player. An Account that has two-factor passes: a token has no session to check, and turning two-factor on ends older connections (#944, ADR 0191).

**Limits.** All are counted in Valkey, apart from the other OAuth endpoints.

| What | Counted by | Limit |
| --- | --- | --- |
| A request without a working secret | IP address | Those of `/oauth/token/`: 30 a minute, 1,000 a day |
| A good token, a held one too | Player, over all of their assistants | 60 a minute, 3,000 a day |
| A bad player's token from the server | Nothing | None |

The last one is on purpose. A stranger can send junk to the MCP server, and the server asks OPEN about it. One shared limit would then lock every player out. The server limits failures by source (#251).

A 429 says `temporarily_unavailable` with the reason `throttled` and a `Retry-After`. It is not the body of the other OAuth endpoints, whose `code` all staff see as a refused partner request.

**The server's secret** is 256 random bits, and OPEN stores only its SHA-256 (`partners.McpServerSecret`). Nobody chose it, so it needs no slow password hash, and it is checked on each request. `manage.py mcp_server_secret` manages it:

- `rotate` shows a new secret once. The old one works for one more hour. With `--no-overlap` it ends at once. At most two work at a time: a second rotation within the hour ends the oldest at once, and the command says so, because the MCP server may still use that one.
- `revoke` ends every secret at once, and every API token with them. It waits for no exchange.
- `status` shows times only.

There is no admin page: a page would show the secret in a browser. Each change is an Audit Event with no actor, because a command has no Account.

**Counts and an alert.** The Security tab counts two kinds, each with its own usual range:

- **Failed token exchanges**, by reason: the caller had the server's secret. These are the serious ones.
- **Token exchanges without the server's secret.** Any stranger can send those. If the two shared a count, junk would hide a real failure.

A hold or a limit is no failure. Neither is a player's token that only expired: each one does, every hour, and its next use comes here. Its answer is that of any bad token.

A task looks every 15 minutes, and logs an error once an hour for each of three counts: failures for a bad player's token, other failures with the secret, and calls without it. The rule is that tab's: at least 30, and more than 3 times the usual number. Junk sent to the MCP server causes the first count and can never cause the second. So the two are apart, and the second has no usual number: 30 are enough. It names counts and reasons only.

The answers hold `reason`, not `code`, because all staff see the codes of `/oauth/`, and refused tokens are for superusers.

## Consequences

- Seven reads accept the API token ([ADR 0192](0192-reads-of-an-ai-assistant.md)), and nothing else does. No server has a secret until somebody makes one, so the endpoint refuses everyone.
- Each request to the MCP server costs one exchange: a few reads, three locks, and one new row. Rows stay until the daily cleanup, or until the player's token is deleted.
- Two exchanges for one player wait for each other for a moment.
- The sign-in puts the server's address on each token of an assistant ([ADR 0188](0188-sign-in-rules-for-ai-assistants.md)). The sign-in and the exchange compare it with the same constant.
- Rotating needs a console on production, and a change of the MCP server's setting within the hour.

## Alternatives considered

- **The toolkit's own token table.** Less code, but every reader of that table would then have to know about a second kind of token, and one that forgets would accept it.
- **A signed token that OPEN does not store.** No row to write, but it would work until it expires, whatever ended meanwhile.
- **Registering the server as a Partner Application.** It would then have approvals, scopes, and an owner, and none of them fits. An application's secret also starts a sign-in, and this one must never do that alone.
- **A limit on bad tokens from the server.** See above.
- **A setting for the secret.** It would sit in production's settings in the clear, and a change would need a deploy.
