# 0163. Each current rating says what would raise its reliability

- Status: Accepted
- Date: 2026-12-25

This answers issue #567. It adds a field to the ratings of [ADR 0018](0018-player-search-by-display-name.md), [ADR 0031](0031-rating-lookup-and-history.md), [ADR 0086](0086-partner-rating-reads.md), and [ADR 0146](0146-match-prediction.md), and to the data export of [ADR 0051](0051-player-data-export.md). It amends [ADR 0025](0025-rating-state-history-and-replay-provenance.md): applying the values already stored can now save a path.

## Context

Every app that shows an OPEN rating shows its reliability. A player who sees a low one asks what to do about it. Until now the API could not say.

Engine 1.1.0 ([ADR 0161](0161-adopt-engine-1-1-0.md)) answers it. `RatingEngine.reliability_path()` says how many more verified matches the player needs, and about how many matches would reach a target reliability: one count when they keep meeting new people, and one when they keep playing the same people. The counts are estimates. They assume that every match is one the engine describes: a league match, best of 3, that went to three games to 11, played on the date the reliability was measured at.

The engine works from its own state of the player, such as who they have played with and against. The stored rating does not hold that. OPEN stores it only inside the engine snapshot, which holds every player.

## Decision

- **Stored with the rating it explains.** `RatingState.reliability_path` holds the engine's answer. The replay and the live update write it in the same save as the rating, from the same engine state and the same reference date as `reliability`. So a stored path never disagrees with the rating beside it. A live update changes only its own players' ratings, so it refreshes only their paths. The other players' paths still match their stored reliability.
- **The engine's own values.** The adapter turns the engine's answer into plain data. The backend computes and adjusts nothing (hard rule 2). It never passes a target, so the target is always the engine's threshold for an established rating. The engine counts up to 1,000 matches. Either match count is null when it would take more, or when the target cannot be reached that way. An established player has 0 for all three counts.
- **What it holds.** The target, the three counts, whether the player's connections to other players hold the reliability down, and the assumed match. `contacts_for_full_variety` is neither stored nor served: nobody asked for it, and OPEN stores no more than it needs.
- **Every current rating carries it, except in rankings.** `reliability_path` is on the rating lookup, player search, the match prediction, the partner rating reads, and the data export. It has the `engine_version` stored on the same row, never the installed one, so after an engine upgrade an old path still names the engine that made it. The descriptions say that the counts are estimates, what they assume, and what null and 0 mean.
- **Rankings do not carry it.** After a live update, the assumed match can have the date of the player's last match, and decision 7 of [ADR 0074](0074-player-rankings.md) keeps that date out of a ranking entry. A ranking also lists only established ratings, where all three counts are 0, so the path would say nothing there. The rating lookup has it.
- **Shown like `matches_played` and `last_played`.** Another viewer gets null on the mixed, men's, and women's doubles category stats ([ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md)). The counts and the date could be tied to matches there, and so name the other players' gender divisions. The player, and their export, get it in every format.
- **Guidance, not a rating value.** The rating history, the Audit Event, and the recaps do not hold it. Whether a rating changed is decided without it. When a replay finds every value unchanged and only the path different, it saves only the path on that rating. There is no history row, no Audit Event, no webhook, and no email, and `updated_at` does not move. The player's cached answers are cleared. The replay itself is stored and replaces every match update, as every replay does (ADR 0162).

## Consequences

- **After the deploy, run `recompute_ratings` once.** It is the same replay that the match updates of [ADR 0162](0162-store-what-the-engine-reports-for-each-match.md) need, so one run fills both. Run it only when every process of the old release has stopped: an old worker can still change a rating and leave its path behind. A rating stored before this release has a null path until the rating is next updated, by the player's next counted match in that format or by a full replay. The recompute fills every path at once. Without it, the weekly scheduled replay does. The migration queues no replay. A dry run still counts a rating as unchanged when only its path would change, so its counts do not say how many paths are missing.
- **After going back to an older release and forward again, run the recompute, again only when every process of the older release has stopped.** The older code writes ratings and does not touch the path. A path can then be older than its rating until the rating is next updated.
- Reading a path costs no extra query and never loads the engine.
- A replay does a little more work. On a development computer, with 5,000 players, 25,000 made-up matches, and 10,000 ratings, the engine's replay with its match updates (`replay_with_updates`, ADR 0162) took 5.7 seconds, all the summaries 1.2 seconds, and all the paths 0.25 seconds. A live update reads the paths of its own players only.
- **#703 must supply the path where it supplies the summary.** It plans to rate a match from only its players' state. A path is then one more thing that state has to answer. No other part of the backend needs to change.
- A replay can change the counts even when the player has not played, because reliability falls with time away. The path is as old as the rating's last measurement, like `reliability` itself, and `played_on` in the assumed match says when that was.
- The rating lookup's cached answer changes shape, so `KEY_VERSION` is 7.
- The data export keeps `format_version` `"7"`, because a key is only added. The partner contract only gains a field.

## Alternatives considered

- **Compute it on each request.** Rejected: it needs the whole engine snapshot. At 5,000 players and 25,000 matches that is 24 MB of JSON, half a second to a second, and about 115 MB of memory for each request ([ADR 0160](0160-simulating-how-a-score-moves-a-rating.md)). It would also fail between an engine upgrade and its first replay, when the snapshot does not load, and it would be one more reader of the snapshot for #703 to replace.
- **Keep it in the rating history too.** Rejected: it is advice about the current rating. An old estimate helps nobody.
- **Send it in webhooks.** Rejected: the partner reads have it. The path can move at every weekly replay, so every linked player could make an event each week.
- **Show it on the rating card.** Rejected: the card is seen without an OPEN sign-in, on the websites of an app the player linked, and gives reliability as a level only ([ADR 0140](0140-public-rating-card.md), [ADR 0149](0149-rating-card-only-on-linked-apps.md)). This is advice to the player.
- **Let a caller choose the target.** Rejected for now: only the default is stored, and nothing needs another one.
