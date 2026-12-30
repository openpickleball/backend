# 0066. A read-only Operations page for staff

- Status: Proposed
- Date: 2026-11-28
- Amended by: [ADR 0165](0165-what-the-operations-dashboard-measures-keeps-and-shows.md) (#803: the page also shows stored history, and counts of records need a permission; #806 replaced the one page with an overview and tabs, and a refresh repeats neither the worker inspection nor the "not yet rated" check; #818: provisional ratings are counted in singles and in doubles only, OD6; #812: only the hourly sample runs the "not yet rated" check, and no page does; #813: the live count of disputed or held matches is gone, and the Matches tab reads hourly samples)

This amends [ADR 0025](0025-rating-state-history-and-replay-provenance.md) (`RatingReplay` also stores how long the replay took, `duration`).

## Context

Issue #141 asks for one place where maintainers can see whether the ratings pipeline keeps up: when ratings last changed, the oldest confirmed match not yet rated, provisional ratings by format, recent replays with their provenance and duration, matches waiting on moderation, and background work. Platform tools show whether machines run; they cannot answer these. The page sits in the admin, so it gets the admin's rules (ADR 0045): a private path, active staff with TOTP and a recent code, and 404 for a signed-in Account that is not staff. It must show no personal data, offer no action, and keep loading when a check is slow or fails.

## Decision

- **Where.** `OpenAdminSite` serves the page at `operations/` under `ADMIN_URL`, through its own `admin_view`, so every admin rule applies unchanged. It answers GET and HEAD only (405 otherwise, once the admin's CSRF and reauthentication rules let a request through). The admin index links to it. Viewing it records no Audit Event, since it changes nothing.
- **What it shows.** Times, counts, versions, and fingerprints only: no name, address, or OPEN Code. The checks live in `config/operations.py`.
- **"Not yet rated" comes from the engine snapshot.** A counted Match is rated once the stored engine snapshot for the loaded config has considered it: the engine processed it, or considered it and did not count it (its reserved ids). The page shows when the oldest counted Match not in that set was recorded. Rating history rows were rejected as the test: a replay's history rows name no Match, so a match rated only by a replay would look unrated forever. A match the engine does not count in a live update is not saved in the snapshot (ADR 0027), so it stays unrated until the next replay considers it, which is true; the scheduled replay (ADR 0060) comes due once `replay_interval_days` have passed since the last replay, while any rating is stored.
- **Moderation** shows what the match admin's "Disputed or held" filter shows (ADR 0034: moderators do not review single matches) and links to that list for staff who may view matches.
- **Replay duration.** `RatingReplay.duration` is the time from just before the counted ledger is read to just after the engine replay returns. Replay rows are insert-only and saved before the rating writes, so the writes are not part of it. A replay stored before this field has none and shows "not recorded". It is a measurement, not provenance: it plays no part in reproducing a rating.
- **Every check stands alone.** A check that raises shows "unavailable", and the log gets its name and the exception class only (driver errors name hosts and ports, as in `config/health.py`). Each database check runs in its own transaction under `SET LOCAL statement_timeout` (2 seconds). The broker checks use their own connection with 2 second socket timeouts and no kombu retries. Since #468 the broker transport retries a reset once, at once, on the commands on the channel's sync pool: the queue lengths, and the inspection's broadcast publish and the setup and cleanup of its reply queue (ADR 0093). The channel's opening PING and the reply reads are never retried, and no timeout is. The worker inspection publishes and reads only on that connection and waits 1 second for replies. Queue lengths come from declaring each queue on that connection, which on the Valkey transport writes nothing.

## Consequences

- Each page load with a reachable broker waits the 1 second inspection timeout and broadcasts one control message to every worker.
- A worker that answers after the wait counts as no worker for that load.
- "Tasks waiting" counts the tasks still in the broker. A task a worker has prefetched, or holds for a countdown, is not counted.
- The "not yet rated" check loads the snapshot and compares the counted ledger with it on every load. On a large ledger it may pass the statement timeout and show "unavailable"; it then needs a cheaper query.
- The oldest unrated match is dated by when it was recorded, not when it was confirmed.
