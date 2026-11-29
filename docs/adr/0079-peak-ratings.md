# 0079. Peak ratings: a window peak and a lifetime high

- Status: Proposed
- Date: 2026-11-29

This answers issue #174.

## Context

A player can lower their current rating before an event and enter a lower division. Organizers can close this gap by basing division eligibility on a player's highest authoritative rating over a recent window, not on their current rating. Issue #174 asks OPEN to publish that peak and recommend it, without requiring it: division rules are the organizer's call, and requiring them would make OPEN a sanctioning body.

The player profile (openpickleball/frontend#365) also asked for a lifetime high per format, so players can see what they have reached.

The maintainer decided (comment on #174, 2026-11-29):

- The window is 12 months by default, from `OPEN_PEAK_RATING_WINDOW_DAYS` (default 365). That is longer than 6 months, so a player cannot wait out one season to drop below their peak.
- A lifetime high per format is included, with its date, its reliability, and the Replay that set it, labeled apart from the window peak. The docs tell organizers to use the window peak for eligibility.
- Peaks come from authoritative Replay results only, never Live Updates. With no Replay in the window, the window peak is null. It never falls back to the current rating.
- Peaks follow the same visibility rules as the rating itself (ADR 0031), with `demonstration: true`.
- The backend applies no eligibility rule.

Other rules limit what may be shown:

- The backend never does rating math (hard rule 2). A maximum over stored values is allowed.
- Every published rating must be reproducible from its Replay's provenance (hard rule 4).
- Play detail (`matches_played`, `last_played`) goes to other Accounts only on `singles` and `doubles`, never on a doubles category, since a category date next to a visible match history could name a match's category and the other players' gender divisions (ADR 0024, ADR 0073).

## Decision

- **An operation.** `GET /api/v1/players/{code}/peak-ratings` (`get_player_peak_ratings`, on the ratings router) needs sign-in and the per-Account throttle. It returns the player's OPEN Code, `demonstration: true`, `window_days`, `window_start`, and one entry per rating format with a `window_peak` and a `lifetime_high`. It is a separate operation, not new fields on the rating history, because the history follows `rating_history_visibility` (see Visibility) and is a paged list.
- **What counts.** Only `RatingHistory` rows with `kind=replay`. Live update rows and `removed` rows never count. Only formats the player has a current `RatingState` in appear, so no peak shows for a rating the lookup does not show (one a Replay removed). A format whose rating no qualifying replay row backs yet (a rating from Live Updates only, or one earned again after a removal, before the next Replay) is left out until the next Replay. Of those rows, only the ones on the current rating's `parameter_fingerprint` count, since ratings from another engine parameter set are not on a comparable scale, and only the ones written after the format's latest `removed` row, so a rating that was removed and later earned again starts fresh. `apps/ratings/peaks.py` (`peak_ratings`) holds the queries.
- **The window peak.** The highest stored `rating` among the replay rows whose `calculated_as_of` (equal to their Replay's `as_of`) is on or after `window_start`, which is today's UTC date less `OPEN_PEAK_RATING_WINDOW_DAYS`. The window has no upper bound, since a Replay's `as_of` can be a day past today (`replay_as_of()`). Null when no replay row falls in the window. The setting is read with `_days()` (1 to 36500).
- **The lifetime high.** The highest stored `rating` among all the format's replay rows.
- **Ties.** The earliest Replay wins (the date the value was first reached), then `created_at`, then the row id, so the answer is always the same.
- **What each peak holds.** The stored `rating`, `reliability`, `imported_reliability`, `established`, `spec_version`, and `demonstration`, and `replay`: the Replay's `as_of`, `config_version`, `config_fingerprint`, `params_version`, `engine_version`, and `spec_version` (hard rule 4). No row id or replay id.
- **Visibility.** The peaks follow `rating_visibility` (`PlayerPrivacy.visible_to`), as the rating lookup does, and never read `rating_history_visibility`. The player's own Account always sees them. Another Account sees them only at signed-in and only while the player's Account is active. Anyone else gets the same 404 as an unknown or malformed code. A player created at 13 to 17 stays private until they widen the setting, which they can do from 18 (ADR 0031), so their peaks are hidden from others until then. No partner operation exists; partner sharing of peaks, with its exclusions (players aged 13 to 17 and every other partner sharing rule), waits for the partner rating read (#83).
- **The doubles category limit.** Another Account gets `replay` as null on both peaks of `mixed_doubles`, `doubles_men`, and `doubles_women`. The rating and reliability stay, as the category rating does in the lookup. The player sees every replay.
- **Queries.** Two queries for the peaks, whatever the history's length, each a Postgres `DISTINCT ON (rating_format)` with the state and removal checks as subqueries, served by the partial index `ratings_history_peak_idx` on `(player, rating_format, -rating, calculated_as_of)` where `kind = 'replay'`.
- **Amends ADR 0031**: `rating_visibility` now covers the peaks as well as the current ratings.
- **No eligibility logic.** No Event setting, no refusal, and no division check reads the peaks. `docs/peak-ratings.md` gives organizers the guidance.

## Consequences

- A player who hides their rating history still shows signed-in Accounts up to two past ratings per format, with their dates on `singles` and `doubles`: the window peak and the lifetime high. This is deliberate: an adult cannot hide current ratings (ADR 0031), and a peak organizers could not read would not close the gap the issue describes. So `rating_history_visibility` no longer hides every past rating. That weakens the reason ADR 0073 hides a singles match code when the opponent's rating history is hidden: the viewer can know the opponent's rating at two dates.
- Peaks are sampled at Replays. A rating that rose through Live Updates and fell again before the next Replay never becomes a peak, and a rating set by a Replay before `window_start` and still held inside the window counts only through a later Replay in the window.
- A peak keeps the values a Replay stored at the time. A Match voided, corrected, or held after a Replay counted it does not lower that Replay's row: the window peak keeps it until it leaves the window, and the lifetime high keeps it for good. So a wrong or bogus result that a moderator later voids can raise another player's published peak (hard rule 8). Fixing this needs the peak of each player's rating path under the current Ledger, which only the engine's replay can give; the stored rows hold only each Replay's end values. Open for the project owner.
- A recompute under a new engine parameter set (ADR 0058) starts every peak again from the new set's Replays, so for a while after it the window peak is close to the current rating.
- A rating a Replay removed takes its peaks out of the response. If the player earns a rating in that format again, only the Replays after the removal count.
- A scheduled Replay writes a row for every stored rating (ADR 0060), so a player with a rating normally has a replay row in the window. The window peak is null only when no Replay has run for that player in the window.
- Because ties go to the earliest Replay, a peak's reliability is the one it had when the value was first reached, not a later Replay's at the same value.
- Another Account cannot see when a category peak was set, so it cannot tell when it leaves the window. It sees the window peak change or turn null.

## Alternatives considered

- **Fields on the rating history.** Rejected: the history is a paged list that follows `rating_history_visibility`, which an adult can make private, and then organizers could not read the peak.
- **Fields on the rating lookup.** Rejected for now: it would grow that response and its query count for every caller.
- **Fall back to the current rating when no Replay is in the window.** Rejected by the maintainer: a Live Update is provisional, and a peak must be authoritative.
- **A 6-month window.** Rejected by the maintainer: a player could wait out one season.
- **Peaks across every parameter set.** Rejected: a rating from another parameter set may be on another scale, so the maximum would compare values that are not comparable.
- **An eligibility setting on Events.** Rejected by the issue: division rules are the organizer's call.
