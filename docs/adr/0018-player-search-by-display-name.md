# 0018. Player search by display name

- Status: Proposed
- Date: 2026-11-18
- Amended by: issue #323, 2026-11-30 (a "Leave me out of player search" setting for every player; players aged 13 to 17 start out of search and cannot join it before 18, by the project owner's decision; see "Amendment: leaving player search")
- Amended by: issue #383, 2026-11-30 (each result carries the player's city, region, and current singles and doubles ratings, each behind the player's own setting for it, by the project owner's decision; see "Amendment: what search results carry")
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: a search result carries the current singles and doubles ratings to another Account with no setting; `rating_visibility` is retired)
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: no ranking lists a doubles category any more; search's own reason for showing another Account only `singles` and `doubles` is unchanged)
- Amended by: [ADR 0163](0163-reliability-path-with-every-rating.md) (#567: each rating in a result also carries `reliability_path`, under the same rule as `matches_played`)
- Amended by: issue #384, 2026-12-27 (search by region and city, with no name needed, in pages, with its own daily limit, by the project owner's decision; see "Amendment: searching by place")
- Amended by: [ADR 0173](0173-players-join-clubs.md) (#884: a Club's member list also finds players by name, among the Club's members, with the same matching and limits and the same `search_visibility` rule)
- Amended by: [ADR 0175](0175-a-club-ranks-its-members.md) (#886: leaving search also takes the player out of the rankings of their Clubs, as it does out of the member lists; the other rankings still follow their own settings)
- Amended by: [ADR 0192](0192-reads-of-an-ai-assistant.md) (#946: an AI assistant can search for its player, with the same limits in counters of their own, and each search also counts toward the limit of all its reads)

## Context

Issue #191: the match form needs opponents and partners, and a match names each player by OPEN Code (ADR 0008, ADR 0015). Players do not know each other's codes, and the API had no way to find a player by name.

ADR 0002 makes a Player's display name visible to every signed-in Account, players aged 13 to 17 included, once Ratings are published. No Rating is published yet. ADR 0015 already shows display names in match responses before then, but only to an Account that can see the match. A search lets any signed-in Account find players it has never played with, so it needs its own decision. A search can also be used to list every player, so it needs limits.

## Decision

- `GET /api/v1/players/search` (`search_players`) takes `q` and `limit` and needs a signed-in Account (`account_auth`). Since the #384 amendment below it also takes `region`, `city`, and `offset`, and `q` is optional with a region. Partners have no access to it.
- It is allowed before Ratings are published. It shows only what ADR 0002 will show every signed-in Account once they are: a Player's display name and OPEN Code. Each result held those two fields and nothing else until the #383 amendment below added the city and region and the current ratings, each behind the player's own setting.
- Players whose Account is inactive never appear. Neither does a player who left search (`search_visibility`, see the amendment below), nor any player aged 13 to 17, who starts out of search and cannot join it before 18.
- `q` is stripped, then must be 3 to 64 characters, with no control characters or lone surrogates. Matching ignores case and works on word starts: the name starts with `q`, or a word in it does, where a word starts after a space or a hyphen. A fragment in the middle of a word does not match.
- `limit` is 1 to 20, default 10. There is no count, offset, or paging. (The #384 amendment below adds paging to a search with a region only.)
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
- The search throttle, query rules, and result shape do not change. (The #383 amendment below later adds to the result shape.)

## Amendment: what search results carry (issue #383)

The project owner decided issue #383 on 2026-11-30. The app's Players tab (openpickleball/frontend#348) shows each result's name, city and region, and current ratings. Without them in search, the app would call the profile and the rating lookup for every result: two more requests for every result, on every keystroke.

### Decision

- **What shows.** Each result carries the player's OPEN Code and display name, as before, plus `city`, `region`, and `ratings` (the current ratings keyed by rating format, as `get_player_ratings` gives them). Another Account gets only the `singles` and `doubles` ratings; the player's own result has every format, as the rating lookup gives the player.
- **Who sees it.** Signed-in players only. Search already needs a signed-in Account, and OPEN requires sign-in for any player information.
- **Each field follows the player's own setting for it.** `city` and `region` follow `city_region_visibility`, null when it hides them from the viewer or the player gave none, exactly as the profile (`player_profile_out`). `ratings` follows `rating_visibility`, empty when it hides them from the viewer or the player has none, exactly as the rating lookup. Who sees each is decided through `PlayerPrivacy.visible_to`, the one rule the profile and the rating lookup use, so a result never shows a city, region, or rating that those operations would hide from the same viewer. The player's own Account always sees its own.
- **No doubles category for another Account.** A mixed, men's, or women's doubles rating names the player's gender division (ADR 0024). The rating lookup shows it one player at a time; search lists players by name, so a category rating there would list divisions in bulk, which only the men's and women's doubles rankings do, behind `division_ranking_visibility` (ADR 0077). So search shows another Account only `singles` and `doubles`, the keys player stats already limit another Account to (`SHARED_KEYS`, ADR 0073), and the two ratings the app's result row shows. This is narrower than the rating lookup, never wider.
- **Ratings carry their labels.** Each rating is built by the rating lookup's `rating_out`: its reliability (the OPEN standard requires any app that shows an OPEN rating to show its reliability next to it), `demonstration: true`, `provisional`, `established`, and the rule that another Account gets `matches_played` and `last_played` only on `singles` and `doubles` (ADR 0073).
- **Players aged 13 to 17 never show them.** They never appear in search (the #323 amendment), and their city and region and ratings settings start at "Only me". Nothing widens on the 18th birthday: a player who joined at 13 to 17 shows them only after widening each setting at 18 or later. Search reads no age, so no result changes on a birthday.
- **A player who left search never appears**, and neither does a Player whose Account is inactive, as before.
- **A fixed number of queries.** The search query loads the account and privacy columns the settings need (and no encrypted field), and at most one more query loads the shown ratings for the whole page, whatever the number of results.

### Consequences

- One search request gives the app everything a result row shows.
- Richer results make bulk collection easier: within the same limits (300 searches of 20 results a day per Account), an Account can now also collect the city, region, and singles and doubles ratings that players show to signed-in players. That is no more than the profile and the rating lookup already give the same Account, one request per player, under the Account throttle. The search limits, query rules, and minimum query length do not change.
- A player who wants their city and region or ratings out of search changes that setting (an adult cannot hide ratings, ADR 0002), or leaves search altogether.

## Amendment: searching by place (issue #384)

The project owner decided issue #384 on 2026-12-26. Players want to find players near them, for example everyone in their city. The page size and the exact limits below were left to the implementation, and are easy to change.

### Decision

- **Region and city, no name needed.** `search_players` also takes `region` and `city`. With a region, `q` is optional. A city needs a region, since many regions have a Springfield. With both a name and a place, a player must match both. There is no search by distance.
- **Matched as area rankings match** (ADR 0074): exact after stripping what the caller sent and ignoring case. There is no partial match, no wildcard, and no operation that lists the places in use, which would hand a scraper every key to walk.
- **Who can match.** Only a player with an active Account who is in search (`search_visibility`) and shows their city and region (`city_region_visibility`), both at "Signed-in players". The query applies both rules, never a step after it. Players aged 13 to 17 can widen neither setting, so they never appear. As in rankings, a Player whose birth year and month were removed never matches a place, even if a removal path forgot a setting.
- **The same rule for everyone, the viewer included.** A player who hides their place does not find themselves by it, though a name search still shows them their own city.
- **A hidden place changes nothing in the answer.** A player who hides their city and region is left out of every search with a region, whether the region is theirs or not, with or without a name. So the results, `has_more`, and the errors are the same wherever that player lives. Someone can learn that a player they found by name is not in a place search. That says only what the name search already shows by its empty city: the player hides their place or gave none.
- **No minimum list size.** An area ranking with fewer than 5 players lists nobody. Place search has no such rule: each player listed already shows their city and region to every signed-in player on their profile, and a small town is where this search helps most.
- **Paging.** `limit` stays 1 to 20 (default 10). `offset` skips players. No search reaches past player 200: the last page is cut short there, and an `offset` of 200 or more is a 422. The answer says whether more follow within those 200 (`has_more`) and never gives a total. Past 200, the player adds a city or a name. The order is the name ignoring case, then the OPEN Code, so pages do not overlap (a name typed too puts names that start with it first).
- **Limits.** A search with a region counts toward the limits above (30 a minute, 300 a day) and also toward its own: 100 a UTC day per Account. Past it the answer is the same 429, and searching by name still works until the 300 are used.
- **A name search does not change.** It keeps its rules, its order, its 20 results, and its limits, and has no paging. Its answer gains only `has_more`, always null.

### Why these numbers

A search by place alone is the easiest way to list players, since it needs no guess at a name.

- **100 a day, at most 20 players each,** is at most 2,000 rows a day for one Account. A player who reads ten places a day to the end fits: 10 pages each, at 20 a page. Copying 100,000 players this way takes one Account 50 days or more.
- **Inside the 300, not on top of it,** so the most one Account can collect from search in a day stays at 6,000 rows, as before this amendment.
- **200 players deep** covers a town or a mid-sized city in full. In a large city or a whole region it stops at names early in the alphabet, which is why the name can be added. A scraper cannot walk a whole region from one search.
- Fixed windows still allow about twice a limit across midnight UTC, here about 200 place searches. Accepted, as above.

These limits slow a scraper. They do not stop one with many Accounts (ADR 0030).

### Consequences

- A player who shows their city and region can now be listed by it. Before this, another player had to find their name first. Hiding the city and region, or leaving search, stops it at once.
- **Leaving area rankings does not leave place search.** `area_ranking_visibility` covers rankings only (ADR 0077). A player who left them, but shows their city and region and is in search, is still listed by place, with their current singles and doubles ratings.
- **ADR 0074's minimum of 5 protects less.** An area ranking with fewer than 5 players still lists nobody, but this search can now name the players in that area who are in search. Each of them shows their place on their profile.
- Someone can count the players who show a small region by listing them (ADR 0153, "Several sources compared"). It names only players who show it.
- Two spellings of one place are two places. The app stores the city and region a player picks from a place service, so most agree.
- **No index.** On made-up data in Postgres 18, one page of a region search took 13 ms with 20,000 players and 36 ms or less with 100,000, about what a name search takes. An index on the lowercased region and city would bring 100,000 players to 16 ms. As ADR 0074 decided for rankings, add it when it is measured slow, not before.
