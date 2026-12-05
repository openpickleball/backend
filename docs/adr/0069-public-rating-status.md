# 0069. A public rating status for the status page

- Status: Accepted
- Amended by: [ADR 0096](0096-engine-version-in-the-rating-status.md) (also returns `engine_version`, the installed engine's version)
- Date: 2026-11-29

## Context

Issue #140 asks for a public endpoint that tells the status page (#139) whether ratings are current. A stopped worker or beat leaves the API answering while confirmed matches stop reaching ratings. The status page probes public URLs only, every five minutes, so the endpoint needs no sign-in and must stay cheap at any ledger size. It must show times, ages, and versions only: no rating, no personal data, and no player, match, club, or event code.

The staff Operations page (ADR 0066) already finds the oldest counted Match the engine snapshot has not considered. That check loads the whole snapshot and compares the counted ledger with it, and ADR 0066 says it may need a cheaper query on a large ledger. That cost is fine behind the admin, but not on a public operation anyone can call.

## Decision

- **The operation.** `GET /api/v1/status/ratings` (`status_ratings`, on `apps.ratings.api.status_router`), with no sign-in, only the per client IP throttle (`ClientIPThrottle`, ADR 0030), and `Cache-Control: no-store`. It always answers 200 with `status` `ok` or `delayed`, so the status page can match on the body. A database error is Django's 500, which the status page reads as down.
- **What it returns.** `status`, `last_rating_update_at`, `oldest_pending_age_seconds`, `spec_version` (`OPEN_RATING_SPEC_VERSION`), and the latest `RatingReplay`'s `as_of` and `config_version` (`last_replay_as_of`, `last_replay_config_version`), each null when there is none.
- **Last update.** The `updated_at` of the engine snapshot row for the loaded config. Every live update and every replay saves that row in the same transaction as its rating changes. The row is found by its unique parameter fingerprint, and the snapshot JSON is never read.
- **Pending.** The oldest of two times: the oldest pending `RatingReplayRequest` (every void, edit, dispute, hold, release, late match, failed live update, and scheduled replay stores one), and the oldest counted Match recorded after the snapshot row's `updated_at`. A Match recorded after the last snapshot write cannot be in the ratings yet. With no row for the loaded config (no rating yet, or an engine upgrade before the recompute), every counted Match is pending. The age is in whole seconds from that time to now.
- **Delayed.** When the age is over `OPEN_RATING_DELAY_THRESHOLD_SECONDS` (60 to 86400, default 3600). Nothing pending is `ok`, so a quiet period and a database with no matches are `ok`.
- **Indexes.** `matches_status_created_idx` on `Match (status, created_at)` and `ratings_request_created_idx` on `RatingReplayRequest (created_at)`, so each read is an index range or lookup. The latest replay is read by row id: replays serialize on the snapshot row, so the latest id is the latest replay.

## Consequences

- A Match recorded before the last snapshot write and confirmed after it is not seen as pending. During an outage, every Match recorded after it starts still shows, so an outage with new matches is reported; one where only older matches are confirmed is not.
- A Match the engine refuses in a live update (ADR 0027: the snapshot is not saved, for example a self-reported Match confirmed by one team only, ADR 0024) stays pending until the next snapshot write by another live update or a replay. With no other activity it reads `delayed` once it passes the threshold, until the next replay (at the latest the scheduled one, ADR 0060). Storing a replay request for such a Match would end this sooner, at the cost of a full replay; that is left open.
- A live update that changes nothing (a Match that no longer counts, or one sent to a replay) can create the snapshot row empty, so on a new database `last_rating_update_at` can name a time with no rating change, and Matches recorded before it are not seen as pending.
- A Match is dated by when it was recorded, not when it was confirmed, as on the Operations page. A Match confirmed long after it was recorded can show `delayed` for the seconds before its live update commits.
- The threshold must stay above a replay's normal wait (`RATING_REPLAY_DELAY_SECONDS` plus the 15-minute beat interval), or a busy but working pipeline shows `delayed`.
- This is the API's first public operation. Like any public operation, it goes live only after the client IP header check (README, "Check the client IP header") passes on production.
