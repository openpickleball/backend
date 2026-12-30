# 0074. Player rankings by rating format and area

- Status: Accepted
- Date: 2026-11-29
- Accepted: 2026-11-30
- See also: [ADR 0077](0077-leaving-rankings.md) (leaving rankings, #322), which ships with this record.
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: rankings no longer read `rating_visibility`; `ranking_visibility` keeps players aged 13 to 17 out instead)
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: rankings exist only for `singles` and `doubles`; `mixed_doubles`, `doubles_men`, and `doubles_women` rankings are removed, and a request for one is a 422)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: partner sharing no longer excludes players aged 13 to 17; a partner ranking still needs its own decision)
- Amended by: [ADR 0140](0140-public-rating-card.md) (#96: an adult who turns on the public rating card shows their current ratings without sign-in; rankings still need it)
- Amended by: [ADR 0143](0143-public-network-stats.md) (#580: the public network stats show how many players have a rating, rounded down to the nearest 10; a ranking still holds no count)
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: no setting; the current ratings of a player who linked an app, aged 13 to 17 as well as an adult, show without an OPEN sign-in on that app's registered sites, to whoever the app lets see it; rankings still need sign-in)
- Amended by: [ADR 0150](0150-no-external-ratings.md) (#746: no rating carries `imported_reliability`)
- Amended by: [ADR 0153](0153-rules-for-community-stats.md) (#720: the rating spread shows signed-in Accounts rounded counts of the ranked players whose rating is not provisional, by rating band; a ranking still holds no count; built in #723)
- Amended by: [ADR 0018](0018-player-search-by-display-name.md), amendment for issue #384 (player search can also list players by region and city, with no minimum of 5; area rankings are unchanged)
- Amended by: [ADR 0175](0175-a-club-ranks-its-members.md) (#886: a second ranking, of one Club's members, at `GET /api/v1/clubs/{code}/rankings`, with no area, no minimum, and the member list's limits)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: order and chances rest on the stored ratings, and the ratings beside them are shown ones)

This record answers issue #259. It was drafted with options and a recommendation for each decision. The project owner accepted it on 2026-11-30 with every recommendation (the decision comment on #259). Each decision below keeps its options and tradeoffs, and "Decisions on the open questions" at the end lists the answers. Issue #322 (leaving rankings, ADR 0077) builds on it.

## Context

Players and clubs want to see who is rated highest, by rating format and by area. Nothing in the API lists players by rating today. Every rating read names one player: the rating lookup and rating history (ADR 0031) and stats (ADR 0073) each take an OPEN Code. A ranking is a new kind of read. It returns many players' ratings at once, to anyone who asks, without knowing a code first. So it needs its own privacy decision, even where each single value it shows is already visible one player at a time.

The rules a ranking must keep:

- **Sign-in.** Nothing about a player is public without sign-in (ADR 0031). Profiles are behind sign-in (ADR 0002).
- **Current ratings follow `rating_visibility`** (ADR 0031). A player created aged 13 to 17 starts at "Only me" and cannot widen it before 18. A player created as an adult starts at "Signed-in players" and cannot narrow it. Nothing changes at 18: a former minor stays hidden until they widen the setting themselves. Another Account sees a player's ratings only while the player's Account is active (`PlayerPrivacy.visible_to`).
- **City and region follow `city_region_visibility`** (#19). They are free text, up to 100 characters each, typed by the player, and optional.
- **Gender division.** A stored category rating format (`doubles_men`, `doubles_women`, `mixed_doubles`) reveals gender divisions (ADR 0024). A Rating in `doubles_men` or `doubles_women` reveals only the player's own division, which ADR 0009 accepts and the rating lookup already shows (ADR 0031). ADR 0073 keeps a match's category, and category stats, from other Accounts, because there they reveal other players' divisions too.
- **Encrypted fields.** The birth year and month and the gender division are encrypted (ADR 0046). The database cannot filter, sort, or group on them; only `isnull` works.
- **Hard rule 2.** The backend never computes or rounds a rating. A ranking may sort and filter the engine's stored values (`RatingState`), and nothing else.
- **Hard rule 3.** Live updates between replays are provisional and must be labeled so. Every rating carries `demonstration: true` while the engine is a demonstration package (decision Q4 in #1), and OPEN is in Shadow Mode (CONTEXT.md).
- **Hard rule 5.** Imported reliability is shown apart from OPEN-earned reliability.
- **Throttling.** Every first-party operation that needs sign-in shares the per-Account throttle (ADR 0030, 120 a minute and 10,000 a day by default). Player search has its own, tighter throttle and a result cap of 20 (ADR 0018).

What the stored data offers: one `RatingState` per player and rating format, with `rating`, `rd`, `reliability` (0 to 100, OPEN-earned), `imported_reliability`, `established` (the engine's label: in config `v1`, OPEN-earned reliability of at least 60 and at least 3 counted verified matches), `live_updates_since_recalculation`, `matches_played`, `last_played`, and `calculated_as_of`. `provisional` is a property derived from `calculated_as_of` and `live_updates_since_recalculation`, so a query reads those two columns. No index covers `rating_format`, `rating`, or `established`: the indexes are the unique constraint on player and rating format and the player foreign key.

## Decisions to make

Each decision lists the options, then the recommendation. The recommendations fit together as one design, summarized under "Recommended design".

### 1. Who appears

A player appears in a ranking only when every one of these holds:

- **`rating_visibility` is "Signed-in players"** and the player's Account is active. This is the same rule as the rating lookup, so a ranking never shows a rating the viewer could not look up. It also keeps out every player created aged 13 to 17, and every former minor who has not widened the setting, without reading an age. A player aged 13 to 17 cannot be at "Signed-in players", so a ranking needs no age check of its own.
- **The ranking reads no age.** It never calls `is_minor()` or reads the birth year and month for a value. So no ranking changes on an 18th birthday: a player enters a ranking only when they act (widen `rating_visibility`) or when their rating qualifies (see decision 2).
- **The player has a birth year and month** (`birth_year__isnull=False`, which works on the encrypted column). A player whose birth year and month were removed (Account deletion, ADR 0048; a moderator's under-13 removal, ADR 0059) is already private and inactive, so the rules above keep them out. This check is a second guard that fails closed if a later removal path ever forgets one of those steps. It also matches the rule that such a player is out of all partner sharing for good.
- **The viewer's own Player** follows the same rules. The player's own Account may always look up its own ratings, but a ranking is a shared list: showing the viewer's own private entry in it would put it at a rank number among others. The recommendation leaves it out, and the open questions ask whether a separate "my position" field is wanted.

Options considered:

- **The rule above.** No new setting, and consistent with the lookup.
- **Every adult with a rating.** Rejected: it needs an age, so the list would change on an 18th birthday (ADR 0031), and a former minor who never widened `rating_visibility` would appear against their setting.
- **A new `ranking_visibility` setting now.** That is issue #322's question. This record leaves it there (decision 9).

Recommendation: the four rules above. Inactive Accounts, private ratings, and removed birth dates never appear. The ranking reads no age.

### 2. Which ratings

- **By rating format.** A ranking is always for one rating format, because ratings in different formats are not comparable. The formats are the engine's: `singles`, `doubles`, `mixed_doubles`, `doubles_men`, `doubles_women` (decision 4 covers the category formats).
- **Established only.** Only ratings with `established` true. The engine sets it from OPEN-earned reliability and counted verified matches, so a new player with one match, or a player whose rating rests on an imported seed, does not top the list (hard rule 5). The backend applies no threshold of its own.
- **A minimum reliability set by the backend**, for example 70. Rejected for now: it is a second, backend-owned definition of "trusted enough" next to the engine's, and it would need its own tuning and versioning. If the owner wants a stricter list than `established`, that belongs in the engine config or the rating spec.
- **Every rating, with reliability shown.** Rejected: one lucky match tops the list, and readers rarely read the reliability column.

Players who stop playing: the engine lowers reliability with inactivity at each scheduled replay (ADR 0060), and a rating can lose `established` that way. The ranking adds no "played in the last N months" rule of its own.

Recommendation: one rating format per ranking, established ratings only, no backend threshold.

### 3. By area

The issue asks for rankings by city or region.

- **Only players whose `city_region_visibility` lets the viewer see it.** For another Account that means "Signed-in players" (the same `visible_to` rule as the profile). A player who hides their city and region is never in an area ranking, whatever they typed, so the filter never reveals where a hidden player lives. They still appear in the overall ranking, which says nothing about place.
- **Matching free text.** City and region are typed by the player, so "Springfield", "springfield ", and "Springfeld" are different strings. Options:
  - **Exact match after stripping spaces at each end (as the profile stores it), ignoring case.** Simple. Misspellings split an area, and that is visible to players, who can fix their own profile.
  - **A fixed list of places** (a gazetteer, or a postal code). A new data source, and a postal code is closer to an exact location than ADR 0009 allows.
  - **Region only.** Coarser, so fewer split lists and fewer tiny lists. Players asked for city rankings, though.
- **Small areas.** A city ranking with two players in it shows every signed-in Account who those two are and that they live there. Each of them already chose to show their city to signed-in players, so this reveals nothing they hid. What is new is the direction of the lookup: today a viewer needs a player's code to learn their city; an area ranking hands out the list of players in a place. Combined with a home club, a match history, or a display name, a tiny list can point to a person. Options:
  - **A minimum list size.** An area ranking with fewer than a set number of entries (for example 5) answers with an empty list and a flag that the area is too small. A count near the threshold still shows that a few visible players live there, but not who.
  - **No minimum.** Simpler, and consistent with the player's own setting.
  - **Region only** also mostly avoids tiny lists.
- **No list of areas.** The API does not offer an operation that lists the cities and regions in use. The viewer types an area or the PWA offers the viewer's own. A list of areas would hand a scraper every key to walk.

Recommendation: an optional `region`, and an optional `city` that needs `region`, matched exactly after stripping and ignoring case, over players whose `city_region_visibility` is "Signed-in players" only. A minimum list size of 5 for an area ranking, from a setting. No list of areas.

### 4. Gender division, category formats, and age groups

- **Category rating formats.** A `doubles_men` or `doubles_women` ranking lists players with that rating, so it shows each listed player's gender division. The rating lookup already shows the same thing to the same viewers (ADR 0031, ADR 0009), one player at a time. A ranking shows it in bulk: a `doubles_women` ranking is a list of women. A `mixed_doubles` rating shows no player's own division. Neither list reveals any other player's division, since no match appears in a ranking, so ADR 0073's concern about a match's category does not arise. Options:
  - **Offer all five formats.** Matches how players think about pickleball divisions. The bulk view of divisions is the cost, and #322's "leave me out of men's and women's rankings" is the lever.
  - **Offer `singles`, `doubles`, and `mixed_doubles` only** until #322 lands, so no list of divisions exists before a player can leave it.
- **Singles by gender division.** There is no men's or women's singles rating format. A singles ranking split by division would read the encrypted `gender_division` for every candidate (no SQL filter, so a decrypt per row), and would show the division of a singles-only player who has no category rating. Not offered.
- **Age groups.** Ranking by age group needs the birth year and month, which are encrypted (no SQL filter), and an age group list reveals each player's age band, and changes when a player moves band, a birthday leak of the kind ADR 0031 refuses. Not offered here. #322 asks whether it is offered at all; this record recommends that a later ADR decide it, if ever.

Recommendation: offer `singles`, `doubles`, and `mixed_doubles`. Offer `doubles_men` and `doubles_women` only once #322's opt-out exists (open question 3). No singles by division and no age groups.

### 5. Sign-in, and who may call it

- **First-party, signed in.** `account_auth`, like the rating lookup. An anonymous request gets 401.
- **No partner access.** Partners cannot call it, as for search (ADR 0018). Partner sharing excludes players aged 13 to 17 and players with removed birth dates (ADR 0009), and a partner ranking needs its own decision. The MCP tool (#262) is out of scope here; it should reuse this record's eligibility rule rather than build its own.
- **Shadow Mode.** No OPEN rating is published. A ranked list invites being read as official more than a single lookup does. Options: ship labeled as demonstration, like the lookup; or keep rankings off until ratings are published. See open question 6.

Recommendation: signed-in Accounts only, no partner scope, labeled as demonstration while Shadow Mode lasts.

### 6. Scraping limits

A ranking is the easiest way to collect many players' ratings. The limits should make a ranking useful to a person and slow to a scraper.

- **Page size.** `limit` 1 to 25, default 25.
- **Total depth.** Only the top 100 entries of any ranking, from a setting. `offset` plus `limit` past the depth is a 422. A deeper list adds little for a person and a lot for a scraper.
- **Throttle.** Options:
  - **The shared per-Account throttle** (ADR 0030). 10,000 requests a day is enough to walk every format and many areas in a day.
  - **Its own throttle, like search's** (ADR 0018): for example 30 a minute and 300 a day per Account, in place of the Account throttle, from settings. ninja lets an operation's own throttle replace its router's, as search does.
- **Many Accounts.** Sign-up needs a verified email, which slows but does not stop a scraper with many addresses. Per-IP limits on signed-in operations, and abuse detection, are out of scope here (ADR 0030).
- **What a scraper gets.** At most the top 100 per format and per area, showing what each listed player already shows signed-in Accounts. Players outside the top 100 of every list they are in never appear.

Recommendation: page size 1 to 25, depth 100, and its own throttle of 30 a minute and 300 a day per Account. All three from settings.

### 7. What each entry shows, and the labels

- **Each entry:** `rank`, the player's OPEN Code, display name, `rating`, `reliability` (OPEN-earned), `imported_reliability` apart from it (null when there is none, hard rule 5), `established`, `provisional`, and `demonstration: true`. No row id, no match, no `matches_played`, no `last_played`, no update time, no city, region, or home club (the area ranking's own filter already says the area). Fewer fields means fewer joins with a match history to pair a rating change with a match (ADR 0073).
- **The list:** the rating format, the area filter as given, `demonstration: true`, and the `as_of` of the latest replay. The OpenAPI document says that ratings are provisional between replays, that each rating's `provisional` says whether it holds live updates not yet replayed, and that any app showing an OPEN rating must show its reliability next to it (ADR 0031).
- **No total count.** A count of eligible entries would grow and shrink as players widen settings or gain `established`, and could be compared with other lists. A count of all rated players would reveal how many are hidden. The list says only whether more entries exist within the depth.
- **Rank numbers are among shown players only.** A rank is the player's place among the players this ranking may show, not among all rated players. The OpenAPI document says so.

Recommendation: the fields above, every rating with its reliability, `demonstration: true` on each entry and on the list, and no total count.

### 8. Ties, order, and how a ranking relates to replays

- **Order.** `rating` descending, then `reliability` descending, then the OPEN Code ascending. The last key makes the order total, so the same data always gives the same order and pages never overlap on a tie. Stored values are compared exactly, never rounded (hard rule 2).
- **Ties.** Two entries with exactly equal `rating` share a rank (1, 2, 2, 4), whatever their reliability. Exact equality of stored floats is rare, and the PWA rounds for display, so two entries can look equal and still have different ranks. Options: share a rank on exact equality (recommended); never share ranks (simpler, but two identical ratings get different ranks for no rating reason); share on the displayed rounding (rejected: the backend would round, against hard rule 2).
- **Replays and live updates.** Options:
  - **Read the current stored ratings (`RatingState`).** The ranking holds live updates, labeled `provisional` per entry. Simple, no new table. Between two page requests a live update or a replay can move players, so a player can appear on two pages or none. Accepted with depth 100 and page size 25: the PWA can fetch the top 100 in four requests, or a client can ask for one page.
  - **Read only replayed values.** Each player's value as of the latest replay: the latest `replay` history row per player and format. Stable between replays, and nothing is provisional. Costs a "latest row per group" query over the history table, and since a replay writes a row only for ratings it changed, the value can come from an older replay. A replay can run every 15 minutes when changes are pending, so the gain in stability is small.
  - **A stored ranking table, rebuilt after each replay.** Cheap reads and fully stable pages, with the replay's id as provenance. A new model, a write of every eligible rating on every replay, and a privacy setting change would still need a read-time filter, or a rebuild, to take effect at once. Worth it only at a size OPEN does not have yet.
- **Visibility is checked at read time**, in the same query, so a player who changes a setting or deletes their Account leaves every ranking on the next request.

Recommendation: read `RatingState` at request time, order by rating, reliability, and OPEN Code, share a rank on exactly equal ratings, and label each entry's `provisional`. Revisit a stored table if the query gets slow.

### 9. A hook for leaving rankings (#322)

#322 will add settings that let a player leave some or all rankings, which matters most for adults, who cannot hide their current ratings (ADR 0031). This record does not decide them. It leaves this hook:

- **One eligibility function.** Every ranking query, this operation's and later ones (the MCP tool #262, any partner ranking), builds its candidate set through one function, for example `ranking_candidates(rating_format, area)` in `apps/ratings/rankings.py`. It applies decisions 1 to 3, and knows which kind of ranking it serves: overall, area, or category format.
- **#322 adds its filters there**, one per kind, read from new fields on `PlayerPrivacy`. Leaving a ranking would change no rating and hide no match: the ranking just skips the player.
- **Until #322 lands**, an adult with an established rating has no way to stay out of the overall ranking. That is a reason to ship #322 with or soon after this record (open question 2).

## Recommended design

- `GET /api/v1/rankings` (operation id `list_rankings`, on the ratings router) takes `rating_format` (required), optional `region` and `city` (city needs region), `limit` (1 to 25, default 25), and `offset`. `offset` plus `limit` may not pass the depth (100). It needs sign-in, has its own per-Account throttle, and has no partner scope.
- Candidates: `RatingState` in that format with `established` true, whose Player has a birth year and month, an active Account, and `rating_visibility` "Signed-in players", and, with an area filter, `city_region_visibility` "Signed-in players" and a city and region that match after stripping and ignoring case. An area ranking with fewer than 5 candidates answers with no entries and a flag. No age is read.
- Formats offered: `singles`, `doubles`, `mixed_doubles`; `doubles_men` and `doubles_women` once #322 lands.
- Order: rating, reliability (both descending), then OPEN Code. Equal ratings share a rank.
- Each entry and the list carry the labels in decision 7, with no total count.
- One eligibility function, so #322 and #262 reuse it.

## Cost

- **Query.** One query per request: `RatingState` joined to Player, `PlayerPrivacy`, and the Account, filtered, ordered, and cut at offset plus limit, with `RANK()` over the filtered set for the rank numbers. At OPEN's expected size (thousands of rated players), a sort of one format's established ratings is cheap without a new index.
- **Indexes.** When it is not cheap: a partial index on `RatingState (rating_format, rating DESC, reliability DESC)` where `established`, so the top of each list reads in order. An area index on Player (`Lower(region)`, `Lower(city)`) only if area rankings are slow. Both are ordinary migrations, added when measured, not before.
- **Caching.** Every viewer gets the same list, so a ranking can be cached per format and area. A cache delays a privacy change: a player who hides their city would stay in an area list until the entry expires. Invalidating on every rating or privacy change means clearing every list on every live update. Recommendation: no cache at first. If needed, a short time-to-live (60 seconds or less), and the OpenAPI document says a change can take that long to show. The rating lookup cache (#54) caches one player at a time and does not cover lists.
- **Throttle storage.** The new throttle adds two cache keys per Account, like search's.
- **Volunteer cost.** No new service, model, or task. One operation, one throttle, a few settings, and tests for every visibility rule with made-up players.

## Consequences

- A signed-in Account can see the top 100 established players of each offered format, and of each area big enough, without knowing their codes. Each value shown was already visible to it one player at a time.
- A player who is missing from a ranking their rating qualifies for reveals that they were created aged 13 to 17 (or that their Account is inactive), as a 404 from the rating lookup already does (ADR 0031). It reveals no birthday, since nothing changes at 18.
- A player who hides their city and region still appears in overall rankings, never in area ones.
- Area rankings depend on players typing their city and region the same way. Split spellings make smaller lists, and some fall under the minimum size.
- Pages can shift between requests while live updates and replays land. Each entry's `provisional` says whether its rating holds unreplayed live updates.
- Until #322 lands, an adult cannot leave the overall ranking.
- The ranking is a new read of `rating_visibility` and `city_region_visibility`. A change to either setting's rules (#322 included) must be checked against this record.

## Alternatives considered

- **A public ranking with no sign-in.** Rejected: ADR 0031 keeps every player read behind sign-in.
- **Hide minors by age instead of by `rating_visibility`.** Rejected: the list would change on an 18th birthday.
- **A backend reliability threshold.** Rejected in favor of the engine's `established` label (decision 2).
- **A list of cities and regions in use.** Rejected: it hands a scraper every area to walk.
- **Rankings by age group or singles by gender division.** Not offered: both need encrypted fields the database cannot filter, and both reveal data the player has not shown (decision 4).
- **A total count of ranked players.** Rejected (decision 7).
- **A stored ranking table.** Deferred until the read is measured to be slow (decision 8).

## Open questions for the project owner

1. **Who appears.** Confirm the rule: `rating_visibility` "Signed-in players", an active Account, a birth year and month, and no age read, so nothing widens at 18. Should the viewer's own entry appear in a ranking it would not otherwise be in, or should the response add a separate "my position" for the viewer only?
2. **Order with #322.** Ship rankings before the opt-out settings, with them, or only after? Until #322, an adult cannot leave a ranking.
3. **Category formats.** Offer `doubles_men` and `doubles_women` from the start, or only once #322's opt-out exists (recommended)?
4. **Which ratings.** Established only (recommended), or a minimum reliability from the engine config or rating spec?
5. **Areas.** Region and city with exact matching (recommended), region only, or a fixed list of places? Is a minimum list size wanted, and is 5 right?
6. **Shadow Mode.** Ship rankings labeled as demonstration ratings, like the lookup, or keep them off until OPEN ratings are published?
7. **Limits.** Page size 25, depth 100, and 30 a minute and 300 a day per Account: are these right?
8. **Clubs.** The issue mentions clubs. A home club ranking would follow `home_club_visibility` the way an area ranking follows `city_region_visibility`. Add it here, or in a later issue?
9. **Partners and the MCP tool.** Confirm that no partner path offers rankings until a later ADR, and that #262 reuses this record's eligibility rule.

## Decisions on the open questions

The project owner decided these on issue #259 on 2026-11-30, accepting every recommendation.

1. **Who appears.** `rating_visibility` "Signed-in players", an active Account, a birth year and month, and no age read, so nothing widens at 18. The viewer's own entry does not appear in a ranking it would not otherwise be in. No "my position" field for now.
2. **Order with #322.** Rankings ship together with the #322 opt-outs (ADR 0077), so an adult can leave a ranking from day one.
3. **Category formats.** `singles`, `doubles`, and `mixed_doubles` from the start. `doubles_men` and `doubles_women` only once #322's opt-out exists; since they ship together, all five formats are offered.
4. **Which ratings.** Established ratings only, no backend threshold.
5. **Areas.** An optional `region`, and an optional `city` that needs `region`, matched exactly after stripping and ignoring case. A minimum list size of 5 for an area ranking, from a setting.
6. **Shadow Mode.** Ship labeled as demonstration ratings during Shadow Mode, like the lookup.
7. **Limits.** Page size 1 to 25, depth 100, and 30 a minute and 300 a day per Account, all from settings.
8. **Clubs.** A home club ranking is a later issue.
9. **Partners and the MCP tool.** No partner path offers rankings until a later ADR. #262 reuses this record's eligibility rule.

How it was built: `GET /api/v1/rankings` (`list_rankings`), with the eligibility function `ranking_candidates()` in `apps/ratings/rankings.py`, the throttle `RankingThrottle` (`API_RANKING_THROTTLE_PER_MINUTE`, `API_RANKING_THROTTLE_PER_DAY`), and the settings `RANKING_PAGE_SIZE`, `RANKING_DEPTH`, and `RANKING_AREA_MINIMUM`. Responses carry `Cache-Control: no-store` (ADR 0077 decision 9).
