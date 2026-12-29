# 0077. Leaving rankings: area, gender division, or all

- Status: Accepted
- Date: 2026-11-29
- See also: [ADR 0080](0080-profile-age-group-and-gender-division.md) adds `age_group_visibility` and `gender_division_visibility` for the profile only. They are not ranking settings, so this record's "no age group setting" means none for rankings.
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: `ranking_visibility` cannot be widened before 18, and a migration set it to only the player wherever `rating_visibility` was only the player)
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: with no men's or women's doubles ranking left, `division_ranking_visibility` is deprecated: no longer offered or read, its column kept until a later release)
- Amended by: [ADR 0109](0109-rating-percentiles.md) (#57: `ranking_visibility` also decides whether the player has a rating percentile and counts in other players' percentiles)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: partner sharing no longer leaves out players aged 13 to 17; they stay out of rankings only through the before-18 `ranking_visibility` lock)
- Amended by: [ADR 0153](0153-rules-for-community-stats.md) (#720: leaving rankings also leaves every community chart about players, and leaving area rankings leaves the state chart; the rating spread, #723, and the ratings by age and by division, #733, are built, and the state chart is not yet)
- Amended by: [ADR 0018](0018-player-search-by-display-name.md), amendment for issue #384 (a search by region and city lists a player who is in search and shows their city and region, whatever `area_ranking_visibility` says; leaving area rankings does not leave it)
- Amended by: [ADR 0168](0168-where-a-player-stands-in-their-group.md) (#738: a player's own request for their group standing also reads their own `ranking_visibility`, only to say why they have none)
- Amended by: [ADR 0175](0175-a-club-ranks-its-members.md) (#886: `ranking_visibility` also takes the player out of the rankings of their Clubs, which need `club_visibility` and `search_visibility` too and do not read `area_ranking_visibility`. This departs from decision 5: a Club ranking has its own filter in `ranking_candidates()`, but no setting of its own)

This record answers issue #322. It was drafted with options and a recommendation for each decision. The maintainer decided the open questions on PR #414: take the recommendations, with men's and women's doubles rankings in by default for adults (out for players aged 13 to 17, and nothing widens at 18), every existing player starting out, a player who left a ranking still seeing their own would-be position (to themselves only), and club rankings left to a later issue. Each decision below keeps its options and tradeoffs, and "Decisions on the open questions" at the end lists the answers.

It builds on ADR 0074 (player rankings, #259), which the project owner accepted on 2026-11-30 with every recommendation. Where ADR 0074's owner decisions differ from what this record assumed (who appears, which formats, area rankings, caching, "my position"), the matching parts of this record change with them. This record does not amend ADR 0074.

**Amended 2026-11-30, when ADR 0074 was accepted.** ADR 0074's owner decision 1 adds no "my position" field for now. Decision 10 below already applies "only once ADR 0074 adds a 'my position' field", so under the rule above no would-be position ships: a player who left a ranking sees the list as everyone else does, without themselves. If a later decision adds a "my position" field, decision 10 applies to it as written. Every other decision here holds as written, and rankings and these settings ship together (ADR 0074 decision 2).

## Context

ADR 0074 recommends one ranking operation, `GET /api/v1/rankings`, over current ratings in one rating format, optionally narrowed to a region and city. A player appears only when their `rating_visibility` is "Signed-in players", their Account is active, they have a birth year and month, and their rating is `established`. An area ranking also needs `city_region_visibility` at "Signed-in players". Every ranking query builds its candidates through one eligibility function (ADR 0074 decision 9, for example `ranking_candidates(rating_format, area)` in `apps/ratings/rankings.py`).

The gap this record fills: an adult cannot set `rating_visibility` to "Only me" (ADR 0031, ADR 0002). So under ADR 0074 alone, an adult with an established rating has no way to stay out of a ranking. Their ratings can be looked up one player at a time by anyone who knows their OPEN Code, but a ranking hands out their name and rating to anyone who opens a list.

What exists today that a new setting plugs into:

- **`PlayerPrivacy`** holds six visibility settings (`PRIVACY_SETTINGS` in `apps/players/models.py`), each "Signed-in players" (`signed_in`) or "Only me" (`private`), plus `name_format`. A check constraint per setting keeps the column to those two values.
- **`create_player()`** starts every setting at "Only me" for a player aged 13 to 17, and at "Signed-in players" for an adult. Nothing changes at 18 (`.claude/rules/players.md`).
- **`update_privacy()`** is the only path that changes a setting for the player. It refuses any actor but the Player's own active Account, and records one `privacy.change` Audit Event with the old and new levels of each changed field. Its special rules (`rating_visibility`, `name_format`) are per field. Account deletion and a moderator's under-13 removal reset the settings with a direct write that records no `privacy.change` event (`apps/accounts/deletion.py`).
- **`PATCH /api/v1/me/player`** takes `privacy` as `PrivacyIn`, and `GET` returns `PrivacyOut`. `my_player_out()` fills `PrivacyOut` from `PlayerPrivacy.FIELDS`.
- **Data export** (ADR 0051) holds the privacy settings through the same profile output, and the `privacy.change` events with their `before` and `after`.
- **Account deletion** (ADR 0048) resets every setting in `PlayerPrivacy.SETTINGS` to "Only me".
- **Encrypted fields** (ADR 0046). The birth year and month and the gender division cannot be filtered in SQL. The rating format of a `RatingState` is plain text, and a `doubles_men` or `doubles_women` rating already says the player's division (ADR 0024, ADR 0031).

## Decisions

Each decision lists the options, then what was decided. The decisions fit together as one design, summarized under "Decided design".

### 1. Which rankings exist, and so which opt-outs are needed

An opt-out is needed only for a ranking OPEN offers. ADR 0074 decision 4 recommends:

- `singles`, `doubles`, and `mixed_doubles` rankings, overall and by area.
- `doubles_men` and `doubles_women` rankings only once this record's opt-out exists.
- No singles ranking split by gender division, and no age group rankings.

**Age group rankings.** Options:

- **Never offer them.** An age group list reads the encrypted birth year and month for every candidate (no SQL filter, so a decrypt per row), shows every listed player's age band, and changes when a player moves band, which reveals the month of their birthday, the leak ADR 0031 refuses. An opt-out does not fix the leak: it protects the player who uses it, not the player who never opens the setting.
- **Offer them later, opt-in only.** A later ADR could offer them with a setting whose default is out for everyone, so only a player who asks to be listed is. The birthday leak still applies to every player who opts in, and the decrypt per row still costs.
- **Offer them with an opt-out.** Rejected: every adult who never opens the setting would show their age band and birthday month by default.

**Gender division rankings.** A `doubles_men` or `doubles_women` ranking is a list of men or of women. Each value it shows is already visible one player at a time through the rating lookup (ADR 0031), but the list shows it in bulk and without a code. It needs no decrypt: the rating format is a plain column. `mixed_doubles` shows no player's own division and is not a division ranking. Options:

- **Offer them, with an opt-out** (this record's setting). The player who does not want to be in a list of women or men leaves it, and stays in `doubles` and `mixed_doubles` rankings.
- **Do not offer them.** No bulk list of divisions ever exists. Players lose the division rankings many of them expect from tournament play.

Decision: do not offer age group rankings, and add no age group setting. A later ADR that offers them adds its own setting, default out for everyone. Offer `doubles_men` and `doubles_women` rankings once the division opt-out in decision 2 lands, and not before. No singles by division. So this record needs opt-outs for three things: all rankings, area rankings, and division rankings.

**When rankings ship.** ADR 0074 open question 2 asks whether rankings ship before this record's settings, with them, or after. Before them, an adult with an established rating is listed with no way out, which is the gap this record exists to close. Decision: rankings ship with these settings or after them, never before.

### 2. The shape of the settings, and how "all" combines

Options:

- **A. Separate booleans**, for example `leave_area_rankings`, `leave_division_rankings`, `leave_all_rankings`, default false. Reads like the issue. But a boolean is a new kind of privacy field: it is not in `PlayerPrivacy.SETTINGS`, so `create_player()`'s minor defaults, Account deletion's reset, `PrivacyIn` and `PrivacyOut`'s shared `Visibility` type, and the PWA's settings list all need their own code for it, and "true" means less shown, the reverse of every other setting. A missed path fails open (false is "in").
- **B. One setting with levels**, for example `ranking_scope` with `all`, `overall_and_area`, `overall_only`, `none`. One field and one audit entry. But area and division are independent: "in division rankings but not area ones" and "in area rankings but not division ones" both need a level, and every later kind (a club ranking, ADR 0074 open question 8) doubles the levels. The order of the levels also implies one kind is more private than another, which is not true.
- **C. Visibility settings, one per kind**: `ranking_visibility` (all rankings), `area_ranking_visibility`, and `division_ranking_visibility`, each with the existing two levels. "Signed-in players" means the player may appear in that kind of ranking for signed-in Accounts; "Only me" means they never do. They join `PRIVACY_SETTINGS`, so `create_player()`, Account deletion, the check constraints, `PrivacyIn`, `PrivacyOut`, the export, and the audit event handle them with no new code paths, and the fail-closed value is the same "Only me" as everywhere else. The cost is wording: "Only me" for a ranking reads oddly, so the PWA labels them as "Show me in rankings", "Show me in area rankings", and "Show me in men's and women's rankings".

How "all" combines, under A or C:

- **A main switch.** `ranking_visibility` at "Only me" keeps the player out of every ranking, whatever the other two say. The other two only narrow. Turning the main switch back on restores the player's earlier per-kind choices, since nothing overwrote them. One field to check for "in no ranking at all", and one audit entry for the main choice.
- **"All" as a shortcut only.** No main field: the PWA's "leave all" sets every per-kind field. Fewer fields, but there is no kind called "overall" to turn off, so an overall-ranking field is needed anyway, and turning everything back on loses the earlier per-kind choices.

**No separate "overall" setting.** Under the main switch, a player cannot be in area rankings while out of the overall ranking. An area ranking is a subset of the same players, so being shown in one but not the other protects little. A fourth setting `overall_ranking_visibility` would fit the same shape. The maintainer decided the main switch covers it, so there is no such setting (open question 2).

Decision: option C, three visibility settings with the main switch. A player appears in a ranking only when `ranking_visibility` is "Signed-in players", and also `area_ranking_visibility` for a ranking with an area filter, and also `division_ranking_visibility` for a `doubles_men` or `doubles_women` ranking.

### 3. Defaults, minors, and the 18th birthday

- **A player created as an adult** starts at "Signed-in players" for all three, the same as every other setting. The issue frames these as "leave me out" settings, and ADR 0074 lists such players by default. An opt-in default for division rankings was the main alternative: fewer bulk lists of men and women, but division rankings would start nearly empty and fill only as players find the setting. The maintainer decided adults start in division rankings too, matching the profile's gender division, which is shown by default with an opt-out (ADR 0080, #404) (open question 3).
- **A player created aged 13 to 17** starts at "Only me" for all three, as for every setting. They are out of rankings twice over, since `rating_visibility` is "Only me" and cannot widen before 18 (ADR 0031).
- **Nothing widens at 18.** No code reads an age for these settings, and `create_player()` sets them once. A former minor stays out of every ranking until they act: widen `rating_visibility`, and keep or widen `ranking_visibility`. So a player's first appearance in a ranking always follows their own action, never a birthday, and no list changes on one.
- **No lock before 18.** Unlike `rating_visibility`, a player aged 13 to 17 may set the three to "Signed-in players". It has no effect while `rating_visibility` is "Only me", which they cannot widen before 18. A lock would be a third age rule with no privacy gain. The PWA can say the setting takes effect only once current ratings are shown.
- **The model default is "Only me"**, like `rating_visibility`, so a row made outside `create_player()` fails closed.
- **Existing rows.** A migration that adds the fields gives every existing row the model default, so every existing player, adults included, starts out of every ranking until they opt in. A data migration could copy each row's `rating_visibility` instead, so an adult already showing ratings stays in. That opts players into a list they never saw offered, so it was not chosen. The maintainer decided every existing row starts out. The choice is moot for now, since no real players exist yet (open question 4).

Decision: adults start in all three, division rankings included; players aged 13 to 17 start out; nothing changes at 18; no lock before 18; the model default is out; and existing rows start out.

### 4. What each setting hides, and what it never changes

| Setting at "Only me" | Out of | Still in |
| --- | --- | --- |
| `ranking_visibility` | Every ranking: overall, area, and division, in every format | Nothing ranked |
| `area_ranking_visibility` | Every ranking with a region or city filter | Overall and division rankings without an area |
| `division_ranking_visibility` | `doubles_men` and `doubles_women` rankings | `singles`, `doubles`, `mixed_doubles` rankings, overall and by area |

Leaving a ranking changes nothing else:

- **No rating changes.** The settings are not an engine input. Replays and live updates ignore them, so the Ledger replays the same, and replay provenance is unchanged (hard rules 2, 3, and 4).
- **No match is hidden.** Matches, match history, and other players' ratings and histories show exactly as before. The ranking just skips the player.
- **The player still sees their own place.** A player who left a ranking can still see where they would stand in it, to themselves only (decision 10), once a "my position" field exists; none does for now (see the amendment at the top).
- **The rating lookup is unchanged.** A player out of every ranking still has their current ratings shown to signed-in Accounts through the lookup, per `rating_visibility` (ADR 0031). A `doubles_women` rating there still shows the division. Leaving division rankings removes the bulk list, not the single lookup.
- **The city and region are unchanged.** `area_ranking_visibility` at "Only me" keeps the player out of area lists, while `city_region_visibility` still shows the city and region on the profile. A player who hides `city_region_visibility` is already out of area rankings (ADR 0074 decision 3), whatever `area_ranking_visibility` says.
- **Rank numbers of others shift.** Ranks are among shown players only, with no total count (ADR 0074 decision 7), so a player who leaves leaves no gap. Others move up one place, so a single list does not show where a player was. Anyone who compares two copies of a list over time can still see a name go. In an area ranking near ADR 0074's minimum size (5), one player leaving can empty the whole list.

What a leaver still reveals: a player with an established rating who is missing from a ranking their rating would qualify for has left it, has a private rating, or has an inactive Account. A viewer who knows their code and rating can see they are missing. That reveals a privacy choice, not a value, and the rating lookup already shows the rating.

Decision: the table above, and the OpenAPI description of the settings says that leaving a ranking changes no rating and hides no match.

### 5. Where the settings are read: ADR 0074's one eligibility function

ADR 0074 decision 9 leaves one function that every ranking query builds on. The three settings become three filters there, all on plain `PlayerPrivacy` columns already joined for `rating_visibility`:

- always `privacy__ranking_visibility = signed_in`;
- with an area filter, also `privacy__area_ranking_visibility = signed_in` (beside ADR 0074's `city_region_visibility` filter);
- for `doubles_men` or `doubles_women`, also `privacy__division_ranking_visibility = signed_in`.

No other code reads them. A new kind of ranking (a club ranking, a later age group ranking) adds its own setting and its own filter in the same function. A test per filter, with made-up players, shows each setting removes the player from its kinds and no others.

Options: one function (chosen, as ADR 0074 recommends), or a filter in each caller. Rejected: a caller that forgets the filter fails open.

Decision: the three filters in the one function, and no other reader.

### 6. Partners and the MCP tool (#262)

- **The MCP tool.** #262 is a tool over the first-party rankings operation, so it gets the operation's answer and honors the settings with no code of its own. It must not cache or merge results in a way that outlives a setting change (decision 9).
- **Partners.** ADR 0074 offers no partner ranking. Any later partner ranking, or any partner read that lists players by rating, must build its candidates through the same function, so these settings apply. Partner sharing rules can narrow it further (players aged 13 to 17 and players with removed birth dates are out of all partner sharing, ADR 0009), never widen it.
- **No partner-only setting.** A separate "leave partner rankings" setting is possible later, but a player who left a ranking would not expect to appear in a partner's copy of it.

Decision: the MCP tool and every later partner path honor the same settings through the same function, with no setting of their own.

### 7. The API, the export, deletion, and audit

- **API.** The three fields join `PrivacyIn` (optional, each `Visibility | None`) and `PrivacyOut` (required), read and written through `GET` and `PATCH /api/v1/me/player`, and `openapi/openapi.json` is regenerated. `update_privacy()` needs no new rule for them: any level is accepted for any player (decision 3). Each field's description says what it hides and that it changes no rating and hides no match.
- **Data export** (ADR 0051). The settings appear in the privacy section through `my_player_out()` with no export code of their own, and each change appears among the `privacy.change` events with its old and new levels.
- **Account deletion** (ADR 0048). Deletion resets every setting in `PlayerPrivacy.SETTINGS` to "Only me", so a kept Player leaves every ranking. ADR 0074's birth year and month check, and its inactive Account check, keep a deleted player out even if a later path forgets the reset. A moderator's under-13 removal (ADR 0059) does the same.
- **Audit.** A change records the usual `privacy.change` event: the field names that changed, with their old and new levels. The levels are not identifying data. `division_ranking_visibility` says whether a player wants to be in men's and women's lists, not which division they are in, so no division value is ever recorded. An alternative is to record only the field names for these three, which loses nothing private but breaks the event's one shape for every privacy field. Not chosen.
- **Inventory.** The implementing pull request adds the three fields to the `players.PlayerPrivacy` row of `docs/privacy/personal-data-inventory.md`. They are not encrypted, like the other settings.

Decision: as above. No new endpoint, model, or audit action.

### 8. Rate and size of change

The settings are toggles a player rarely changes, so no throttle of their own: `PATCH /api/v1/me/player` keeps the per-Account throttle (ADR 0030). Turning a setting off and on to probe one's own rank is possible, and harmless: it shows only the player's own place, which decision 10 already lets them see.

Decision: no extra throttle.

### 9. Immediate, or after caching and replays

- **Replays.** Nothing waits for a replay. The settings are not part of the Ledger or the engine's input, and the ranking reads them at request time (ADR 0074 decision 8). A replay running at the same moment changes ratings, not who is eligible.
- **No cache.** ADR 0074 recommends no ranking cache at first, so a change takes effect on the next request after `update_privacy()` commits.
- **If a ranking cache is added later.** Options:
  - **A short time-to-live only** (ADR 0074's fallback: 60 seconds or less). A player who leaves may stay listed until the entry expires. The OpenAPI document and the PWA would have to say so.
  - **Clear on every change to eligibility.** Every input the eligibility function reads clears the ranking cache, or bumps a version number in every ranking cache key: a change to any of the three settings, `rating_visibility`, or `city_region_visibility` through `update_privacy()`, and also Account deletion, a moderator's under-13 removal, and an Account being made inactive, which change eligibility without a `privacy.change` event (deletion writes the settings directly). A clear hooked only to `update_privacy()` would keep a deleted player listed until the entry expires. These changes are rare, unlike live rating updates, so clearing every list on one is cheap. The clear runs after the transaction commits (`transaction.on_commit`), so a reader cannot refill the cache with the old row.
  - **Both**: clear on every change to eligibility, as above, and keep a short time-to-live for rating changes.
- **The rating lookup cache** (#54, open PR #361) caches one player at a time and does not hold lists, so it does not affect these settings.
- **Copies outside OPEN.** A list a client already fetched, or an assistant's earlier answer through #262, can still show the player. OPEN cannot recall them. The OpenAPI description can ask clients not to store ranking responses, and ranking responses can carry `Cache-Control: no-store`.

Decision: immediate. No ranking cache now. If one is added, it is cleared after commit on every change to an input the eligibility function reads (privacy settings, Account deletion, under-13 removal, an inactive Account), not only on `update_privacy()`, and keeps a short time-to-live for rating changes. Ranking responses carry `Cache-Control: no-store`.

### 10. A leaver's own position

ADR 0074 open question 1 asks whether the response adds a separate "my position" for the viewer. If it does, should a player who left a ranking through these settings still see theirs? Options:

- **Yes, to themselves only.** The player sees where they would stand, as if they were listed, while the list itself still skips them. It reveals nothing to anyone else, and it is the same place the player could find by turning the setting back on (decision 8).
- **No.** Leaving a ranking hides the player from it completely, their own view included. Simpler, but it takes away a view that harms no one.

Decision: yes, to themselves only. The would-be position appears only in a response to the player's own Account, never in the list other viewers see, never in a partner path, and it never takes a place in the list or shifts anyone else's rank. It applies only once ADR 0074 adds a "my position" field. Whether a player out of a ranking for another reason (a private rating, an inactive Account) also sees one is ADR 0074's question, not this record's.

### 11. Club rankings

ADR 0074 open question 8 asks whether a home club ranking is added. If one is, it could get its own setting (for example `club_ranking_visibility`, filtered in the same function) or share `area_ranking_visibility`.

Decision: club rankings are left to a later issue, which decides their setting before they ship (decision 5). This record adds no club setting.

## Decided design

- Three `PlayerPrivacy` visibility settings in `PRIVACY_SETTINGS`: `ranking_visibility` (all rankings, a main switch), `area_ranking_visibility`, and `division_ranking_visibility` (`doubles_men` and `doubles_women` rankings).
- Adults start at "Signed-in players", players aged 13 to 17 at "Only me", the model default and existing rows at "Only me". Nothing reads an age and nothing changes at 18. No lock before 18.
- ADR 0074's eligibility function filters on them, one filter per kind. Nothing else reads them.
- `doubles_men` and `doubles_women` rankings are offered once these land. No age group rankings, and no age group setting.
- `PrivacyIn` and `PrivacyOut` carry them through `/api/v1/me/player`. The export, Account deletion, and the `privacy.change` audit event handle them through the existing settings machinery.
- The MCP tool and any later partner ranking honor them through the same function.
- A change takes effect on the next request. A later ranking cache must be cleared on every change to an input the function reads, Account deletion and deactivation included.
- Rankings ship with these settings or after them, never before, so no adult is ever listed without a way out.
- A player who left a ranking still sees their own would-be position, to themselves only, once ADR 0074 adds one. ADR 0074's owner decision 1 adds none for now, so none ships (see the amendment at the top).
- Club rankings, and any setting for them, wait for a later issue.

## Cost

- **Schema.** Three short text columns on `PlayerPrivacy`, each with a check constraint generated from `PRIVACY_SETTINGS`. One generated migration.
- **Query.** Up to three more equality filters on a table the ranking already joins. No index, no decrypt, no new join.
- **Code.** Three schema fields, three filters, tests for each with made-up players, the regenerated OpenAPI document, and the inventory row. No new model, endpoint, task, or service.
- **Volunteer cost.** Small, because option C reuses the settings machinery. Options A and B would each need their own code in `create_player()`, Account deletion, the schemas, and the PWA's settings list.
- **Caching.** None now. A later ranking cache needs a clear hook on every change to eligibility: privacy changes, Account deletion, under-13 removal, and deactivation.

## Privacy effects

- An adult can leave every ranking, or only area or division ones, without hiding their ratings from the lookup, which ADR 0031 does not let them hide.
- No bulk list of men or women exists before a player can leave it.
- No age group list exists, so no list reveals an age band or a birthday month.
- A former minor never appears in a ranking because of a birthday.
- A leaver's absence reveals that they made a privacy choice, not any value.
- A deleted player leaves every ranking, twice over.

## Consequences

- ADR 0074's open question 2 (ship rankings before or with #322) and open question 3 (when to offer category formats) are answered by this record once ADR 0074's ranking design is accepted: rankings ship with these settings or after them, and `doubles_men` and `doubles_women` ship with them.
- Every existing player starts out of every ranking until they opt in, so rankings start small on any database that already holds players. No real players exist yet, so this affects only development and test data.
- ADR 0074's open question 1 ("my position") gains a rule from this record: if it is added, a player who left a ranking still sees their own.
- A new kind of ranking needs a decision on its own setting before it ships.
- `PrivacyOut` grows three fields. Clients that show every privacy setting need new labels, since "Only me" does not describe a ranking well (openpickleball/frontend#272).

## Alternatives considered

- **Separate booleans** (decision 2, option A). Rejected: new code in every privacy path, and a missed path fails open.
- **One setting with levels** (decision 2, option B). Rejected: the kinds are independent, and the levels grow with every kind.
- **"All" as a shortcut with no main field.** Rejected: it loses the per-kind choices when the player opts back in.
- **An age group opt-out.** Not needed: age group rankings are not offered.
- **A lock before 18, like `rating_visibility`.** Rejected: no privacy gain, since `rating_visibility` already keeps minors out.
- **Copy `rating_visibility` into the new settings for existing rows.** Rejected for now: it opts players into a list nobody offered them.
- **A filter in each caller.** Rejected: a caller that forgets it fails open.
- **A cache with only a time-to-live.** Rejected if a cache is added: a player who leaves stays listed until it expires.
- **Division rankings opt-in for adults.** Rejected: division rankings would start nearly empty, and the profile already shows the gender division by default with an opt-out (ADR 0080).
- **Hiding a leaver's own position from them.** Rejected: no one else sees it, so hiding it protects no one.

## Decisions on the open questions

The maintainer decided these on PR #414.

1. **Shape.** Three visibility settings with a main switch (decision 2, option C).
2. **Overall.** No separate overall setting: the main switch covers it.
3. **Division default.** Adults start in division rankings, like every other setting and like the profile's gender division (ADR 0080). Players aged 13 to 17 start out, and nothing widens at 18.
4. **Existing players.** Every existing row starts out. Moot for now: no real players exist yet.
5. **Age groups.** Not offered. A later ADR offering them must default every player out.
6. **Order.** Rankings ship with these settings or after them, never before.
7. **Division rankings.** `doubles_men` and `doubles_women` rankings ship once `division_ranking_visibility` lands. Singles is never split by division.
8. **Minors.** No lock before 18 for these three settings.
9. **Caching.** A change takes effect on the next request. Any later ranking cache is cleared on every change to an input the eligibility function reads, Account deletion and deactivation included, and ranking responses carry `Cache-Control: no-store`.
10. **Partners.** The MCP tool and every later partner path honor these settings through the same function, with no partner-only setting.
11. **Club rankings.** Left to a later issue (decision 11).
12. **"My position."** A player who left a ranking still sees their own would-be position, to themselves only (decision 10), once ADR 0074 adds a "my position" field. ADR 0074's owner decision 1 (2026-11-30) adds none for now, so none ships.
