# 0018. Player search by display name

- Status: Proposed
- Date: 2026-11-18
- Amended by: issue #323, 2026-11-30 (a "Leave me out of player search" setting for every player; players aged 13 to 17 start out of search and cannot join it before 18, by the project owner's decision; see "Amendment: leaving player search")

## Context

Issue #191: the match form needs opponents and partners, and a match names each player by OPEN Code (ADR 0008, ADR 0015). Players do not know each other's codes, and the API had no way to find a player by name.

ADR 0002 makes a Player's display name visible to every signed-in Account, players aged 13 to 17 included, once Ratings are published. No Rating is published yet. ADR 0015 already shows display names in match responses before then, but only to an Account that can see the match. A search lets any signed-in Account find players it has never played with, so it needs its own decision. A search can also be used to list every player, so it needs limits.

## Decision

- `GET /api/v1/players/search` (`search_players`) takes `q` and `limit` and needs a signed-in Account (`account_auth`). Partners have no access to it.
- It is allowed before Ratings are published. It shows only what ADR 0002 will show every signed-in Account once they are: a Player's display name and OPEN Code. Each result holds those two fields and nothing else.
- Players whose Account is inactive never appear. Neither does a player who left search (`search_visibility`, see the amendment below), nor any player aged 13 to 17, who starts out of search and cannot join it before 18.
- `q` is stripped, then must be 3 to 64 characters, with no control characters or lone surrogates. Matching ignores case and works on word starts: the name starts with `q`, or a word in it does, where a word starts after a space or a hyphen. A fragment in the middle of a word does not match.
- `limit` is 1 to 20, default 10. There is no count, offset, or paging.
- Each Account may search 30 times a minute and 300 times a day. A request refused with 422 counts. A request refused by the minute limit does not count toward the day limit. The counters are fixed windows (a clock minute, and a UTC day) in the default cache (Valkey), keyed by the Account's id, never its email. Past a limit, the answer is 429 with code `throttled` and a `Retry-After` header.

## Consequences

- Players can pick opponents and partners by name in the match form.
- Any signed-in Account can learn the display name and OPEN Code of active players who have not left search, before Ratings are published. Since the amendment below, that excludes every player aged 13 to 17. One Account can see at most 300 searches of 20 names in a UTC day. Fixed windows allow about twice a limit across an edge: about 60 searches within seconds across a minute edge, and about 600 within about 20 minutes across midnight UTC, since the minute limit still applies.
- A player whose whole display name is shorter than 3 characters cannot be found. A word shorter than 3 characters is found only by a query that runs on into the next word.
- A word that follows something other than a space or hyphen (an apostrophe, a no-break space) is not a word start, so a query that starts there does not match. "Bri" does not find "O'Brien".
- Display names are stored as typed, without Unicode normalization, so a name typed in one form (NFC or NFD) is not found by a query in the other.
- Once the day limit is reached, further requests still count toward the minute limit. Since ADR 0030, a minute refusal while the day is used up carries a `Retry-After` until the day ends.
- The counters live in Valkey. If Valkey is down, search fails. Clearing the cache resets them.
- The search reads the whole Player table with `UPPER(display_name) LIKE`. That is fine at today's size; an index is a later change if it is needed.
- Search has its own throttle, with its rates in code, and stays out of #34's plan for first-party operations (`AuthRateThrottle`, rates from settings). Adding a second throttle to search would bring back the cross-counting described under Alternatives considered. #34 should weigh those problems for the other operations. No per-IP limit on search is planned. (ADR 0030 settles #34: the other first-party operations share a per-Account fixed-window throttle with rates from settings, built on the same counters, and search keeps only its own throttle.)

## Alternatives considered

- **Wait until Ratings are published.** Follows ADR 0002 to the letter, but the match form could not use search until then, and players would have to share codes by hand.
- **Leave players aged 13 to 17 out of search.** First rejected: ADR 0002 already makes their names visible to signed-in Accounts, and it would make them the only players another player must ask for a code. The amendment below takes it: players aged 13 to 17 start out of search and cannot join it before 18, and every player has a search setting.
- **Match a fragment anywhere in the name.** Simpler, but a 3-letter fragment matches many more players, which makes listing players easier.
- **A privacy setting for the display name.** ADR 0002 rules out hiding the display name. The amendment's search setting does not hide it: it only keeps the player out of search results.
- **ninja's built-in throttles.** `AuthRateThrottle` keys on a hash of `str(request.auth)`, the Account's email, so its key changes when the email does. ninja's throttles keep a timestamp list with a non-atomic read and write, so parallel requests can exceed the limit. Two of them on one operation also count a request one refuses against the other.

## Amendment: leaving player search (issue #323)

The project owner decided issue #323 on 2026-11-30. Players asked for more say over how they can be found (openpickleball/frontend#276).

### Decision

- **A "Leave me out of player search" setting for every player.** It is `search_visibility` on `players.PlayerPrivacy`, one of the Privacy Settings, with the usual two levels. At "Signed-in players" (`signed_in`) the player appears in `search_players`. At "Only me" (`private`) they never appear, to anyone, their own Account included. The shape follows ADR 0077: a visibility setting in `PRIVACY_SETTINGS`, so the database check, the export, Account deletion, the under-13 removal, and the `privacy.change` Audit Event cover it with no code of their own. The app chooses how to label it (openpickleball/frontend#276).
- **Leaving search hides nothing else.** The display name still shows wherever ADR 0002 and ADR 0015 show it (matches, profiles, rankings under their own settings). A player who left search can still be added to a match by their OPEN Code, and their profile still answers by code.
- **Defaults.** A player created as an adult starts in search (`signed_in`). A player created aged 13 to 17 starts out of search, and with `city_region_visibility` at "Only me", as `create_player()` already starts every setting for them. The model default is "Only me", so a row made outside `create_player()` fails closed, and a Player with no privacy row never appears.
- **No widening before 18.** While a player is 13 to 17 on the age limit date (ADR 0017), judged at the request, `update_privacy()` refuses a change of `search_visibility` or `city_region_visibility` to "Signed-in players", with a fixed 422 on that field. This is the rule `rating_visibility` follows (ADR 0031), except that a Player with no birth year and month is refused too, so the check fails closed, as for `name_format` (ADR 0062). Narrowing is always allowed, and an unchanged value is always accepted.
- **Nothing changes at 18** (ADR 0031). No code widens either setting on a birthday. A former minor stays out of search, with the city and region hidden, until they widen the settings themselves.
- **Existing players.** The migration that adds the setting gives it "Only me", then a data migration puts every Player who was an adult when created back in search, as the migration for ADR 0080's settings judged it. It also sets `search_visibility` and `city_region_visibility` to "Only me" for every Player under 18 on the day the migration runs, so no current minor keeps a setting they could no longer choose. No real players exist yet.

### Consequences

- Another player must ask for the OPEN Code of a player who left search, of every player aged 13 to 17, and of every player who joined at 13 to 17 and has not joined search since turning 18, before adding them to a match. That is the cost the first decision weighed.
- A player's absence from search reveals a privacy choice (or an age under 18, or an inactive Account), never a value.
- The search throttle, query rules, and result shape do not change.

### Open: what search results carry (issue #383)

Issue #383 asks for city, region, and current ratings in each search result. It has no owner decision yet. Its open questions are:

- Which of city, region, and current ratings appear in a result.
- Whether they appear to every caller of search or only to signed-in players (search already needs a signed-in Account).
- The rule for players aged 13 to 17.

Whatever #383 decides must honor this amendment: a player who left search never appears in any result, and players aged 13 to 17 start out of search and cannot join it before 18. #383's own acceptance criteria add that a result never shows a detail the player's profile or rating settings would hide from the same viewer.
