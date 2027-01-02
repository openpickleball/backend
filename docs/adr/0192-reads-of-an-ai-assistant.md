# 0192. What an AI assistant may read

- Status: Proposed
- Date: 2027-01-02
- Amends: [ADR 0067](0067-partner-bearer-authentication.md) (a second kind of bearer token works on seven of the app's own reads), [ADR 0030](0030-api-throttling.md) (those reads count an assistant apart from the app), and [ADR 0018](0018-player-search-by-display-name.md) (search has a second set of counters)

This answers issue #946. It builds the listed reads of [ADR 0159](0159-mcp-server-access-home-and-license.md), section 3, which the project owner accepted. It records the details that record left open.

## Context

OPEN's MCP server trades a player's token for an API token of at most 60 seconds ([ADR 0189](0189-the-mcp-server-exchanges-a-players-token.md)). Until now no operation took it. The reads that an assistant needs are the app's own, and they took the app's session only.

An assistant acts for a player who may not watch what it does. So it may only read, only what is on a short list, and only what that player sees in the app.

## Decision

**A fixed list of seven reads takes the token.** They are `search_players`, `get_player`, `get_player_ratings`, `list_player_rating_history`, `list_player_matches`, `list_my_memberships`, and `get_my_player_code`. All are `GET`. The API does not load when the operations that take the token differ from the list, or when one of them could write or is a partner operation. Then `manage.py check` fails, and a server answers every request with an error and never becomes ready. A test also calls every other route with a token, and fails when one reads it.

**`get_my_player_code` is new.** An assistant has to learn who its player is. It returns the player's OPEN Code and the address of their profile, and nothing else. The app's own `get_my_player` would also give the full name and the birth year and month.

**The answer is the app's.** The view gets the player's Account, as from a session. The same code applies the same privacy rules, and the status and body are the same.

**The app's session comes first.** A request with both is the session's, and counts as the app's. A session that is held, for new agreements or for two-factor, gets its 403. A token beside it does not help.

**What ended is refused at once.** Each request checks again all that the token came from: the player's token, the connection, the approvals, the Account, and the MCP server's secret.

**A hold counts from the next exchange.** The exchange checks the app's holds, and the reads do not. So when OPEN asks for new agreements, a token from just before still reads, for at most 60 seconds.

**An assistant has limits of its own.** All assistants of one player share 30 reads a minute and 1,000 a day (`API_ASSISTANT_THROTTLE_PER_MINUTE` and `API_ASSISTANT_THROTTLE_PER_DAY`). Neither side uses up the other's. A search by an assistant also counts toward search's own limits, in counters apart from the player's. One that search's own limit refuses still counts as one of the 30 a minute and 1,000 a day, on purpose: an assistant that keeps trying uses up its own limit.

**Every refusal is the app's 401.** It does not say why, and it has no `WWW-Authenticate` header. The assistant's own token gets the same answer: it works at the MCP server only. Partner operations refuse both kinds.

**Refused tokens have a count of their own** on the Security tab, "Refused API tokens of AI assistants". Any stranger can send junk to these reads, so it must not hide a failure of the exchange or of a partner.

## Consequences

- A player and their assistants together can search twice as often as the player alone. One shared counter would stop that, but then an assistant could lock the player out of search.
- The privacy rules of a listed read now also decide what an assistant learns. A new field there reaches assistants too.
- These reads stay outside the partner API promise ([ADR 0121](0121-partner-api-versioning-and-deprecation.md)).
- Adding a read means changing the list, its test, this record, and the access document, in one reviewed change.

## Alternatives considered

- **Accept the token on every `GET`.** Simple, but an export, a list of sign-ins, or the next new read would be open to assistants without anybody deciding it.
- **Separate operations for assistants.** A second copy of the privacy rules, which could drift from the first.
- **Check the app's holds on each read.** It closes the 60 seconds, but adds reads to each request for a hold that is not an emergency. What is urgent, such as a new password or a removed assistant, already ends the token at once.
- **A challenge header on the 401.** It tells a client where to get a token. Only OPEN's own server has these, and it knows.
- **An alert on refused tokens.** Any stranger could set it off. The exchange has alerts already.
- **Rankings and stats now.** The first tools (#252) do not need them. A later tool adds its read to the list.
