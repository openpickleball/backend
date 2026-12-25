# 0161. Adopt engine 1.1.0 and end the launch choice on reliability

- Status: Proposed
- Date: 2026-12-25

This answers the engine part of issue #418. It replaces [ADR 0099](0099-self-reported-matches-count-toward-reliability-at-launch.md), whose temporary period ends with this release. It also changes the version that [ADR 0095](0095-install-the-engine-from-pypi.md) pins.

## Context

ADR 0099 let a player with only self-reported matches earn reliability like any other player, for a time. It named the end: the pilot ends, or engine 1.1.0 is adopted, whichever comes first. Engine 1.1.0 is on PyPI.

The release changes three things that matter here:

- **Reliability.** It stays below 60 until the player has at least 3 tournament, league, or rec verified matches in the rating format (openpickleball/engine#164).
- **The limit on repeated self-reported matches.** The same two teams now share one limit across every doubles format, and the order in which their matches arrive no longer avoids it.
- **Snapshots.** An engine refuses a snapshot that another engine version saved.

No parameter changed: the parameter set stays `v1`, with the same parameter fingerprint. The config version and config fingerprint do change, because the engine puts its own version in them.

So between the deploy of the new engine and the first full replay, every stored rating and the stored snapshot still come from 1.0.0.

## Decision

- **Pin 1.1.0.** Confirmed self-reported matches still count toward the rating and its reliability at their lower weight. On their own they never bring reliability to 60 and never make a rating established. The engine applies this rule. The backend computes nothing about it (hard rule 2).
- **Players are told the rule.** The rating schemas, the operations that return a rating, and `CONTEXT.md` state it, in place of the line that said the rules would tighten later.
- **Nothing new guards the time before the replay.** The checks from [ADR 0027](0027-live-rating-updates-and-engine-snapshot.md) already do. A live update that finds a snapshot from another config changes no rating and asks for a full replay. That replay moves every rating and the snapshot to 1.1.0 in one transaction. The weekly scheduled replay does the same, and so does `recompute_ratings`. Until one of them runs, the stored ratings stay as they are, and match predictions, when they are turned on, answer 503 ([ADR 0146](0146-match-prediction.md)).
- **An operator runs the recompute by hand after the deploy.** `docs/engine.md`, "Between the deploy and the recompute", has the steps.
- **A live refusal for the repeat limit asks for no replay.** The engine's documents ask the backend for one, because a match dated later can cause the refusal, and a replay might count the match. The backend sends a match dated before a player's last match to a replay before the engine sees it, so that refusal does not happen here. Every doubles match also updates overall doubles, so this holds across the doubles formats. Tests pin the order of arrival, the shared limit, and the engine settings behind this.

## Consequences

- The recompute lowers the reliability of some players with only self-reported matches. Ratings move where the same two teams self-reported in more than one doubles format. A player can also lose a category rating there, when every match behind it is now over the shared limit.
- Rating history is never changed. A value stored before this release can still show a reliability of 60 or more for a player with only self-reported matches: in the rating history, in the month and year recaps, in the data export, and in current ratings until the first replay. The API's descriptions of reliability say so.
- Every stored rating gets one history row and one Audit Event from the first replay, because the engine version is stored with it. With rating change emails on, that replay sends none for a rating the player already had ([ADR 0145](0145-rating-change-emails.md)). So the match that asked for the replay, and any other match it is the first to rate, makes no email, unless it gives the player a first rating.
- Two matches of the same teams on the same date can still be taken live in another order than a replay takes them. The next replay settles it, as before.
- Going back to the old release opens the same gap the other way: it needs a recompute too.

## Alternatives considered

- **Run the recompute in the deploy job.** Rejected: it would hold the deploy for a full replay, and the old release still runs beside the job, so its worker could write 1.0.0 ratings again.
- **Refuse live updates until the recompute.** Rejected: the first match already asks for the replay that does the same work.
- **Ask for a replay after every live refusal for the repeat limit.** Rejected: a match refused because of a later one goes to a replay before the engine sees it, and a match refused because of earlier ones is refused in a replay too. Only matches of the same day are left, where a replay can count a different one of them. The next replay settles that, so it is not worth a full replay for each refusal.
