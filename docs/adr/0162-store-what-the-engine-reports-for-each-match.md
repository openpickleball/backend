# 0162. Store what the engine reports for each match

- Status: Accepted
- Date: 2026-12-25
- Amends: [ADR 0051](0051-player-data-export.md) (the match updates are left out of the export) and [ADR 0048](0048-account-deletion.md) (a deletion leaves them)
- Amended by: [ADR 0079](0079-peak-ratings.md) (#174: a player's peak ratings are read from the match updates, and shown to others)
- Amended by: [ADR 0166](0166-explain-a-rating-change-from-the-newest-calculation.md) (#702: the rating change on a match is read from the match updates, also on another player's match list; the data export stays as it is)

This answers issue #55. It adds to [ADR 0027](0027-live-rating-updates-and-engine-snapshot.md) and [ADR 0028](0028-rating-replays-after-match-changes.md): the live update and the replay each write one more thing. It changes neither.

## Context

A player wants to know whether they play above or below their rating. That needs the share of the points the engine expected before each match. OPEN never kept it. Rating history holds the rating after a change, and a replay's rows name no match. The backend may not work it out (hard rule 2).

Engine 1.1.0 can report it. `replay_with_updates` returns the same engine as `replay`, plus one update for each match and rating format that counted: the expected and the rated share of the points, team A's chance to win, and each player's rating before and after, change, and reliability after.

On 2026-11-30 the maintainer decided on #55 to store these as "an append-only per-match row with the Replay's provenance, written by live updates and replays".

## Decision

- **One row for each match and rating format, for the current ledger only.** `ratings.MatchUpdate` holds the engine's values unchanged. The players' values are JSON, keyed by OPEN Code.
- **Every full replay replaces all rows, in its own transaction.** Each new row names its `RatingReplay`, which holds the as-of date and the config, engine, and spec versions (hard rule 4). A failed replay changes no row. A dry run writes none.
- **A live update adds the rows of its match, with no replay.** They are provisional until the next replay replaces them (hard rule 3). A match the live update does not apply gets none. The engine reports updates only from a replay, so `record_live()` reads the same values through the engine's public calls. A test records a ledger live and checks that a replay of it reports exactly the same.
- **The match link has no database foreign key.** Its check would lock every counted match when a replay commits. That waits for the match workflow's own locks, and can deadlock with them. A replay must never lock a match. Matches are never deleted, so nothing is lost.
- **`GET /api/v1/players/{code}/stats/performance` reads them, for the player only.** It lists the player's own counted matches in singles or doubles, over at most 366 days, each with the expected share, the rated share, and the difference, from their own team's side. From 5 matches it adds the plain mean of the differences, which the maintainer decided on 2026-11-30. Any other code gets the 404 of an unknown one. No partner path. Showing it to others needs its own decision.
- **Doubles uses the overall `doubles` row.** A category row would name the players' gender divisions ([ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md)). No answer names a category.
- **A match with an inactive player is counted, not listed.** The two shares, with the public engine config, would let the player work out a rating they may not look up. This is what the approved plans of #731 and #786 ask for the same values. It is stricter than [ADR 0156](0156-rating-change-on-a-players-match-list.md), which hides a match's change from others but still shows the player their own. `matches_left_out` counts it together with the matches that have no row, and does not say which is which.

### This departs from the decision of 2026-11-30

Kept: a row for each match, the replay's provenance, and both writers. Changed: the rows are replaced, not append-only. The Insights plan approved later still names the append-only row, but warns that keeping every replay's rows "would not scale" and suggests keeping only the latest replay's values ("At 100 times the volume" in [the proposal](../insights/03-proposal.md)). The engine's own documents say to "replace all of a ledger's stored updates after each replay". The reasons:

- **Size.** A replay of 25,000 matches gives about 37,000 rows. Append-only would add all of them at every replay: at least weekly, and after every void, late match, and correction. A year of weekly replays alone is about 2 million rows for the same 25,000 matches.
- **Hard rule 3 is about the match ledger.** These rows are not the ledger. They are worked out from it, like `RatingState` and `EngineSnapshot`. No match, rating history row, or replay row is changed or deleted. Rating history stays the record of what OPEN showed over time.
- **An older replay can be made again.** The replay gives the same result for the same ledger and provenance.
- **Voids and corrections.** With one replay's rows, a value can only come from a match the newest replay counted. With every replay's rows, each reader would have to pick the newest ones, and a mistake would bring back a voided match.

## Consequences

- **A replay takes longer.** Measured on a development computer with a made-up ledger of 25,000 matches and 5,000 players: the engine's part goes from 2.9 to 5.5 seconds, and replacing the 37,376 rows takes 1.9 seconds and 27 MB. That is once for each replay, inside the task's 25 minute limit. `RatingReplay.duration` covers the engine's part, so it goes up with this release. #703 owns the growth of the engine's part.
- **A live update takes longer too,** since it reads each player before and after the match. With the same made-up ledger loaded, that adds about 0.5 seconds to the 1.2 seconds the engine's part took. It holds the snapshot lock for that time.
- **A past match's values can change.** Every replay rates every match again.
- **Between a void and its replay,** the voided match is gone from the answer at once, but the rows of later matches still rest on it, as the ratings do.
- **Between an engine upgrade and its replay,** the rows are the old engine's, like the ratings beside them.
- **The first deploy needs one replay.** Until then there are no rows, and the answer only counts the matches. `docs/engine.md` has the steps.
- **After going back to a release without this table,** its replays do not refresh the rows. Run the recompute after going forward again. Until then a live update can fail when such a row is in its way. The failed task asks for a replay, and that replay rates the match and replaces the rows.
- **Account deletion leaves the rows,** as it leaves ratings, rating history, and the engine snapshot ([ADR 0048](0048-account-deletion.md)). They name players by OPEN Code, and the next replay would make the same ones.
- **The data export does not hold them.** They are worked out from the matches and replaced by every replay. The export holds the matches, the ratings, and the rating history. #702 decides whether the export shows a replay's change. ADR 0166 decided that it does not.
- **Later reads can use the same rows,** such as #702 and #174. A read by one player's value has to look inside the JSON.
- **`players` holds all four players' ratings.** A later read must check who may see each one.

## Alternatives considered

- **Append-only rows.** Rejected for the reasons above.
- **One row for each player.** 4.8 seconds and 29 MB for the same ledger, and the match's own values four times. Rejected.
- **Replay on each request.** Rejected: a full replay for one page.
- **Put the values on `RatingHistory`.** Rejected: it is append-only, and one replay row covers a whole replay, not a match.
- **Change only the rows that differ.** Rejected: an unchanged row would name an old replay, and replacing them all takes two seconds.
- **Use current ratings.** Rejected: it is not what the rating predicted then.
