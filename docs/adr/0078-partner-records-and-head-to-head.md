# 0078. Partner records and head-to-head records

- Status: Accepted
- Date: 2026-11-29
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: partner records and a head-to-head record need only `stats_visibility`, no longer `match_history_visibility`)
- Amended by: [ADR 0098](0098-preview-own-profile-as-signed-in-players-see-it.md) (#440: `view_as=signed_in` on the partner records and a head-to-head record shows a player their own as a signed-in Account that played none of the matches sees them)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: partner sharing no longer excludes players aged 13 to 17; partner sharing of these records still needs its own decision)
- Amended by: [ADR 0139](0139-deleted-and-inactive-player-labels.md) (#659: the merged item is named "Deleted player" when every merged partner's Account was deleted, else "Inactive player", no longer "Private player")
- Updated: 2026-12-25 (#732: the player's own partner records also have `versus_expected`, their team's results with each named partner against what the engine expected, from the values of [ADR 0162](0162-store-what-the-engine-reports-for-each-match.md) and labeled `demonstration`, with one more query; every other answer is unchanged)

This answers issue #56.

## Context

Players want to know how they do with each partner and against each opponent. ADR 0073 gave each player stats per rating format, but no record per partner or per opponent.

Several existing rules limit what may be shown:

- A partner list names every partner. The match history already names them, so another Account may see that list only when it may see the player's match history (`match_history_visibility`). ADR 0073 hides the partner and opponent rating means for the same reason.
- A doubles match's rating format is never returned to another Account, because a category value (`mixed_doubles`, `doubles_men`, `doubles_women`) reveals the players' gender divisions (ADR 0024). A count per category, next to a visible match history, could be tied to matches and do the same (ADR 0073).
- Issue #56 asks to show a private player as "Private player". ADR 0002 says that label no longer applies to a player's name: a display name is visible to every signed-in Account while the player's Account is active. ADR 0015 keeps the label only for a Player whose Account is inactive, except to that player's own Account.
- No response reveals whether a record exists (ADR 0008).
- The backend never does rating math (hard rule 2). Plain counts of stored game scores are allowed.

## Decision

- **A partner records operation.** `GET /api/v1/players/{code}/stats/partners` (`list_player_partner_stats`, on the ratings router) returns the player's OPEN Code and one item per teammate across the player's counted doubles matches: the partner, `matches_played`, `wins`, and `losses`. Singles matches never appear. Every doubles match counts together, whatever its rating format, for every viewer, the player included.
- **A head-to-head operation.** `GET /api/v1/players/{code}/stats/head-to-head/{opponent_code}` (`get_player_head_to_head`, on the ratings router) returns the player's OPEN Code, the opponent, and three records from the player's side: `overall`, `singles`, and `doubles`. It counts the counted matches where the two were on opposite teams. A match where they were partners does not count. `doubles` is overall doubles only, never a category. The same code twice gives zero records.
- **What counts.** Only `Match.objects.counted()` matches. The team that won more games won, as in the stats. A match with equal games won, or no game, counts in `matches_played` but is neither a win nor a loss. `apps/ratings/records.py` holds both services. Each takes one query, however many matches there are.
- **Who sees the partner records.** The player's own Account always sees them. Another Account sees them only when both `stats_visibility` and `match_history_visibility` show it the player (`PlayerPrivacy.visible_to`), which also needs the player's Account to be active. Otherwise it gets the same 404 as an unknown or malformed code.
- **Who sees a head-to-head record.** When the viewer is one of the two players, no setting of either is read: the viewer played in every match counted, and their own match history shows it. The other player's Account must still be active, or the answer is 404. Anyone else needs both players to pass both `stats_visibility` and `match_history_visibility` (so both Accounts active). Every refusal, an unknown or malformed code included, is the same 404.
- **Private player.** A partner whose Account is inactive shows as "Private player" with a null code, except to that player's own Account, the rule `apps.matches.schemas` uses for a match (ADR 0015). Every such partner is merged into one item, with their records summed, so separate items cannot tie matches to the same private player. That item is listed last. The head-to-head opponent follows the same rule, though the visibility rules already give 404 for an inactive opponent to everyone else.
- **Order.** Partners are ordered by matches played (most first), then wins (most first), then the partner's OPEN Code. The Private player item is last.
- **No rating, no category.** Neither response holds a rating, a rating format, or a row id, so neither carries `demonstration`.

## Consequences

- A player whose match history is private, but whose stats are shown, shows other Accounts their stats but not their partner records or head-to-head records.
- Either player of a head-to-head sees the record even when the other hides their stats and match history. They learn nothing new: they played in every match counted.
- Merging every inactive partner into one item loses the count per inactive partner. A player can still see each of those matches in their own match history.
- Partner sharing of these records, and its exclusion of players aged 13 to 17, needs its own decision (#96), as ADR 0073 says for stats.

## Alternatives considered

- **Follow `stats_visibility` alone, as the stats do.** Rejected: the partner list names every partner, which the match history setting is meant to hide.
- **A record per doubles category.** Rejected: a category names the players' gender divisions (ADR 0024).
- **One Private player item per inactive partner.** Rejected: separate items would let a viewer tie matches to the same private player.
- **"Private player" for anyone with a private match history.** Rejected: it hides a display name, which ADR 0002 rules out. Such a player's records are refused with 404 instead.
- **Read the settings when the viewer is one of the two.** Rejected: it would hide from a player the record of matches they played.
