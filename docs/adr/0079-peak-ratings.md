# 0079. Peak ratings: a window peak and a lifetime high

- Status: Proposed
- Date: 2026-12-25
- Amends: [ADR 0031](0031-rating-lookup-and-history.md) (one more read of a player's ratings), [ADR 0086](0086-partner-rating-reads.md) (the partner batch can carry peaks), [ADR 0098](0098-preview-own-profile-as-signed-in-players-see-it.md) (`view_as` on one more read), [ADR 0110](0110-reliability-levels.md) (a peak has no level), and [ADR 0162](0162-store-what-the-engine-reports-for-each-match.md) (one more reader of the match updates)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: each rating sent is the shown one, never below 2.0)

This answers issue #174. An earlier text of this record, from 2026-11-29, was never merged. It read peaks from the rating history.

## Context

A player can lower their rating before an event and enter a lower division. Organizers can close this gap by looking at a player's highest rating over a recent window, not only at the current one. Issue #174 asks OPEN to publish that peak and recommend it, without requiring it. Division rules are the organizer's call.

The maintainer decided on #174 (2026-11-29):

- The window is 12 months by default, from `OPEN_PEAK_RATING_WINDOW_DAYS` (default 365), so a player can't wait out one season.
- A lifetime high for each format, labeled apart from the window peak. Organizers are told to use the window peak.
- Peaks come from replays only, never from live updates. A window without a peak is null. It never falls back to the current rating.
- Peaks follow the visibility of the rating itself, and say `demonstration: true`.
- The backend applies no eligibility rule.
- A voided or corrected match must never keep a peak inflated.

The last one ruled out the first design. A rating history row keeps what a replay stored, so a match voided later would have stayed in the peak. The decision named an engine change as the way to fix it. [ADR 0162](0162-store-what-the-engine-reports-for-each-match.md) has since stored what is needed: each player's rating after each match, all replaced by every replay.

On #866 (2026-12-26) the maintainer added a rule: a match counts for a peak only when it left the player with a reliability of 60 or more. A rating moves a lot in a player's first matches, so without a minimum a lucky start could be a player's peak for a year.

## Decision

- **A peak is the highest stored rating right after a match.** It is the highest `rating_after` among the player's `ratings.MatchUpdate` values in the format, with the same row's `reliability_after`. This is a maximum over stored values, compared as stored (hard rule 2). A tie goes to the earliest match.
- **Only matches that left the player reliable.** The row's `reliability_after`, as stored, must be `RELIABLE_FROM` (60) or more. This is checked before the highest is picked, so a player with a higher unreliable rating and a lower reliable one gets the lower one, with its own reliability and date. It holds for both peaks, every rating format, and partners. When no match reaches the minimum there is no peak, and nothing stands in for it.
- **Why 60.** It is the line OPEN already uses for a reliable rating ([ADR 0110](0110-reliability-levels.md)), so there is one number to explain. The engine keeps a player below 60 until they have 3 tournament, league, or verified rec matches in the format ([ADR 0161](0161-adopt-engine-1-1-0.md)), so self-reported matches alone never set a peak. There is no setting for it.
- **The answer states the minimum.** `minimum_reliability` is in every answer, for players and partners, also when there is no peak. Apps show that number and keep no copy of it.
- **Only a replay's rows, and only for matches that count now.** Every replay deletes all rows and stores its own, so after it nothing rests on a voided match or on wrong scores, later matches included. Until that replay, `Match.objects.counted()` already leaves out the match itself.
- **The window goes by the date played.** A match counts in the window when `played_on` is on or after today (UTC) less the setting.
- **One operation for players.** `GET /api/v1/players/{code}/peak-ratings` (`get_player_peak_ratings`) has the rating lookup's sign-in, throttle, visibility, formats, and 404 (ADR 0097), and takes `view_as` (ADR 0098).
- **The partner batch can include peaks.** `include_peaks` on the batch lookup (GET and POST) adds singles and doubles peaks for each player it finds, under the same sharing rule (ADR 0123). It is off by default, so nobody else pays for the query. Platforms check many entrants at once, so there is no operation for one player.
- **The answer names the replay behind it** (hard rule 4). All rows come from the newest replay, so it is one value for the whole answer, and it says nothing about a match. One SQL statement reads the peaks and the replay.
- **The date of the match, `reached_on`, is for the player.** Another Account gets it only on `singles`, and only when it may see the opponent's ratings. The peak's value is exact. Its date can tie the change in the rating history to one match, and the scores and the public engine config then give the opponent's rating. On doubles, one match often sets the overall and the category peak at the same value, so a `doubles` date would date the category match and name the gender divisions of its four players. [ADR 0156](0156-rating-change-on-a-players-match-list.md) accepts that cost for a match's rating change, which only matches rated live have. This record does not widen it. Partners get no date: the window is enough to check a division.
- **The value is the same for every viewer.** A match with an inactive player counts too. Leaving it out would make the peak too low.
- **No `established` and no `reliability_level` on a peak.** The engine does not report whether a rating was established after one match, and the backend must not work it out. The reliability is always there.
- **Read on request, not stored.** Measured with 25,000 made-up matches on a development computer: about 4 ms for a player with 500 matches, 5 to 8 ms for a batch of 100 average players, and up to 0.9 seconds for a batch of 100 players with 500 matches each (0.2 without Postgres's JIT). Storing peaks would add a table that every void has to clear.
- **No eligibility logic.** No setting, refusal, or check in OPEN reads a peak. [`docs/peak-ratings.md`](../peak-ratings.md) is the guidance for organizers.

## Consequences

- **A new match can take about a week to count.** A confirmed match asks for no replay, and the scheduled one runs about weekly. Until then the current rating can be above the peak, and a player who has only just reached the minimum has no peak. The current rating can also be above the peak because the latest matches left the player below the minimum, for example after a long break. The guidance says to look at both.
- **A player can take a match out of their peak by disputing it.** Any player of a confirmed match can dispute it once, with no time limit. The match then stops counting, for the peak as for the rating. It counts again only if the player withdraws the dispute or the event's organizer settles it as confirmed. A dispute that nobody settles voids the match after 30 days (by default), and nobody can settle one on a self-reported match without an event. A dispute also asks for a replay, and after it the reliability after later matches can be lower. So a dispute of any counted match, not only of the one behind the peak, can take later matches below the minimum and leave a lower peak or none. A player could do this just before an event, for a time or for good. The answer does not show this, because a dispute is not shown to others. The guidance says so. Counting a disputed match would break the rule above, that a bogus result never keeps a peak up. Telling organizers about open disputes would need its own decision.
- **More players have no peak.** A new player, a player with only self-reported matches, and a player with few matches in a format have none. In a made-up test, a player needed about 8 verified doubles matches with changing partners, and about 13 verified singles matches against 4 opponents. The guidance says that no singles or doubles peak means "not enough reliable matches yet", that matches since the last replay are not in yet, and to look at the current rating with its reliability.
- **The rating a player brought into the window does not count.** If it was reached before the window, the first match in the window that leaves them at the minimum or more is what counts. After a long break that can take several matches, because reliability falls while a player does not play. The rating can move over all of them.
- **Changing `RELIABLE_FROM` changes peaks.** It takes effect at once, with no replay, because peaks are read on request.
- **Someone who asks every day can work out a date.** When the window peak drops, its match may have just left the window. Any moving window tells this. It takes up to a year, and the API gives no date outright.
- **Peaks move when the past is rated again.** A replay rates every match again, so a peak can change without a new match.
- **The first deploy needs one replay.** Until then there are no peaks (`docs/engine.md`).
- **The data export has no peaks.** They are worked out from the matches it holds, like the match updates (ADR 0162).

## Alternatives considered

- **Read the rating history.** Rejected: it keeps a voided match's effect for good.
- **Have the engine report the peaks.** The maintainer's first choice. No longer needed: the stored match updates come from the engine's replay.
- **Build on `apps/ratings/own_matches.py`.** Rejected: it leaves out matches with an inactive player and holds live rows. Both are right for a player's own insights and wrong for a peak.
- **Add the peaks to the rating lookup.** Rejected: it is cached until a rating changes, while the window moves every day.
- **Give others the `doubles` date.** Rejected for the reason above. It can be added later without breaking anyone.
- **Let each app leave out unreliable peaks.** Rejected: an app gets only the highest rating. When that one is unreliable, it cannot see the reliable one below it.
- **A 6-month window, a fallback to the current rating, or a division setting on Events.** Rejected by the maintainer and the issue.
