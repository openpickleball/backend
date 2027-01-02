# 0069. A public rating status for the status page

- Status: Accepted
- Amended by: [ADR 0096](0096-engine-version-in-the-rating-status.md) (also returns `engine_version`, the installed engine's version)
- Date: 2026-11-29
- Updated: 2026-12-07 (#424: a Match the engine refuses in a live update is recorded and is no longer pending)

## Context

Issue #140 asks for a public endpoint that tells the status page (#139) whether ratings are current. A stopped worker or beat leaves the API answering while confirmed matches stop reaching ratings. The status page probes public URLs only, every five minutes, so the endpoint needs no sign-in and must stay cheap at any ledger size. It must show times, ages, and versions only: no rating, no personal data, and no player, match, club, or event code.

The staff Operations page (ADR 0066) already finds the oldest counted Match the engine snapshot has not considered. That check loads the whole snapshot and compares the counted ledger with it, and ADR 0066 says it may need a cheaper query on a large ledger. That cost is fine behind the admin, but not on a public operation anyone can call.

## Decision

- **The operation.** `GET /api/v1/status/ratings` (`status_ratings`, on `apps.ratings.api.status_router`), with no sign-in, only the per client IP throttle (`ClientIPThrottle`, ADR 0030), and `Cache-Control: no-store`. It always answers 200 with `status` `ok` or `delayed`, so the status page can match on the body. A database error is Django's 500, which the status page reads as down.
- **What it returns.** `status`, `last_rating_update_at`, `oldest_pending_age_seconds`, `spec_version` (`OPEN_RATING_SPEC_VERSION`), and the latest `RatingReplay`'s `as_of` and `config_version` (`last_replay_as_of`, `last_replay_config_version`), each null when there is none.
- **Last update.** The `updated_at` of the engine snapshot row for the loaded config. Every live update and every replay saves that row in the same transaction as its rating changes. The row is found by its unique parameter fingerprint, and the snapshot JSON is never read.
- **Pending.** The oldest of two times: the oldest pending `RatingReplayRequest` (every void, edit, dispute, hold, release, late match, failed live update, and scheduled replay stores one), and the oldest counted Match recorded after the snapshot row's `updated_at` that the engine has not refused on that row. A Match recorded after the last snapshot write cannot be in the ratings yet. A Match the engine refuses in a live update (ADR 0027: the snapshot is not saved, for example a self-reported Match confirmed by one team only, ADR 0024) waits for the next replay by design, so it is not pending: the live update records the refusal (`LiveUpdateRefusal`: the snapshot row, the Match, and when) in its own transaction, and the status leaves out a Match with a refusal on the loaded config's row (#424). A Match the engine has not tried yet still counts. With no row for the loaded config (no rating yet, or an engine upgrade before the recompute), every counted Match is pending. The age is in whole seconds from that time to now.
- **Delayed.** When the age is over `OPEN_RATING_DELAY_THRESHOLD_SECONDS` (60 to 86400, default 3600). Nothing pending is `ok`, so a quiet period and a database with no matches are `ok`.
- **Indexes.** `matches_status_created_idx` on `Match (status, created_at)`, `ratings_request_created_idx` on `RatingReplayRequest (created_at)`, and the unique constraint on `LiveUpdateRefusal (snapshot, match)` for the refusal probe, so each read is an index range or lookup. The Match range probes the refusal index once for each refused Match it passes, at most those recorded since the last snapshot write, which the next replay bounds. The latest replay is read by row id: replays serialize on the snapshot row, so the latest id is the latest replay.

## Consequences

- A Match recorded before the last snapshot write and confirmed after it is not seen as pending. During an outage, every Match recorded after it starts still shows, so an outage with new matches is reported; one where only older matches are confirmed is not.
- A Match the engine refuses in a live update is not pending, so in a quiet period it no longer reads `delayed` until the next replay (#424). The refusal stays recorded after a later snapshot write; by then the Match was recorded before that write and is not pending anyway. A refusal on another config's row hides nothing: with no row for the loaded config, every counted Match is pending. Refusal rows are never deleted, one per refused Match and config. The staff Operations page (ADR 0066) still lists a refused Match as not yet considered by the snapshot. The trade-off: if the engine refused every Match, the status would read `ok` while no rating changes, where it read `delayed` before #424. The engine reports each refusal, so this is the engine's answer, not a stalled pipeline; a stopped worker or beat still shows, since a Match the engine never tried has no refusal.
- A live update that changes nothing (a Match that no longer counts, or one sent to a replay) can create the snapshot row empty, so on a new database `last_rating_update_at` can name a time with no rating change, and Matches recorded before it are not seen as pending.
- A Match is dated by when it was recorded, not when it was confirmed, as on the Operations page. A Match confirmed long after it was recorded can show `delayed` for the seconds before its live update commits.
- The threshold must stay above a replay's normal wait (`RATING_REPLAY_DELAY_SECONDS` plus the 15-minute beat interval), or a busy but working pipeline shows `delayed`.
- This is the API's first public operation. Like any public operation, it goes live only after the client IP header check (docs/deployment.md, "Check the client IP header") passes on production.
