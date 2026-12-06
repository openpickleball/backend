# 0108. A cache for the rating lookup, keyed by viewer class and cleared after commit

- Status: Accepted
- Date: 2026-12-06
- Amended by: [ADR 0109](0109-rating-percentiles.md) (#57: the answer also depends on a shared percentile scope, and a privacy change can now change a cached answer's percentile, so the clear in `update_privacy()` is required)

This answers issue #54. It amends [ADR 0031](0031-rating-lookup-and-history.md), whose consequences said every lookup reads the database. It keeps the visibility rules of [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md), [ADR 0098](0098-preview-own-profile-as-signed-in-players-see-it.md), and [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) as they are. Valkey is the cache (decision Q11 in #1).

## Context

The rating lookup (`GET /api/v1/players/{code}/ratings`) is the most frequent player read, and the embeddable card (#96) will multiply it. The answer is not the same for every viewer: the player sees every format with its match count and date, another Account sees the doubles categories only while the player's `gender_division_visibility` shows it the division, and nobody sees a player whose Account is inactive. A cache must never hand one viewer's answer to another, and must not keep serving a rating once a change has committed.

A plain delete of the cached key after commit leaves a race: a lookup that read the old rows just before the change committed can write them back after the delete, and they are then served until the entry expires. Issue #57 (percentiles) will add a value that depends on every player's ratings to the same response, so the cache must also be clearable for a wider scope than one player.

## Decision

- **What is cached.** Only the lookup's answer, after its visibility check (`shown_to_signed_in`), which runs on every request with the viewer and the player's privacy row read from the database. The cache never decides who may see a player.
- **The key.** A namespace and a format version, the viewer class, and the current generation token of each scope the answer depends on. The viewer class is decided live from the same rules the uncached read applies: `own` (the player's own Account without `view_as`), `every-format` (another Account shown the doubles categories), or `shared` (another Account shown singles and doubles only). Those three classes are everything else that changes the answer, so two viewers of one class get the same answer, as they would uncached. The key holds the player's OPEN Code, never a row id, an Account, or a name. The profile URL is set from settings on every answer.
- **Generations, not deletes.** Each scope (one player, `player:<code>`) has a random token in the cache. Clearing a scope deletes its token, so the next read makes a new one and every entry built under the old token is never read again and expires on its own. A reader takes the tokens before it reads the database, so a read that saw the old rows can only store them under a token the change has already dropped.
- **Cleared after commit.** `apply_rating()` (when it writes) and the replay's `_remove_rating()`, the only paths that change a stored rating, clear the player's scope in an `on_commit` callback, and so do `update_privacy()` (when a setting changed) and Account deletion (the under-13 removal included). A privacy change does not change any cached entry, since the viewer class is decided live, but clearing keeps the rule simple: nothing cached about a player outlives a change the player made.
- **Expiry and errors.** An entry lives 300 seconds and a token a day. A cache error while clearing is logged by class only and swallowed, so a committed change never reports a failure and the transaction's other callbacks still run; the entry then expires on its own. Reads do not catch cache errors, since the same request already counts its throttle in the cache.
- **A reusable helper.** `apps/ratings/cache.py` holds `cached_schema()`, `invalidate_scope()`, `invalidate_on_commit()`, and `player_scope()`. A later cached read passes every scope its answer depends on (a global scope for a percentile refresh, #57) and a variant for every viewer-dependent input.

## Consequences

- A second lookup of the same player by a viewer of the same class reads no rating rows. It still reads the player and the privacy row, for the visibility check.
- A replay that changes many ratings registers one callback per change, each one cache delete after commit.
- Between a change's commit and its clear, a reader can still get the old entry. The clears run one after another after commit, one cache delete each, so in a large replay a player late in the list keeps the old answer for as long as the earlier deletes take. A cache outage while a change commits, a worker stopped between the commit and its callbacks, or a write from a host whose `REDIS_URL` is not production's Valkey (a `recompute_ratings` run elsewhere) leaves an answer stale until it expires, at most 300 seconds. No stale answer outlives that bound, and none comes back after its clear.
- Bump `KEY_VERSION` with any change to the answer's shape or to the rules that decide what a viewer class sees, so a rolling deploy never serves an entry built under the old rules.
- The cache holds each cached player's OPEN Code and ratings, the same values the lookup returns to signed-in Accounts. The personal data inventory lists it.
- Rating history, the partner reads, stats, rankings, and the embed routes' HTTP cache headers are not cached by this change (#54's scope). A ranking cache still needs ADR 0077 decision 9's clears.

## Alternatives considered

- **Delete the cached key after commit.** Rejected: the race above serves a stale rating after a change.
- **Key on the viewer's Account.** Rejected: one entry per viewer per player gives few hits, and the three classes already name everything that changes the answer.
- **Cache the visibility decision too.** Rejected: an Account deactivation or privacy change would then need a clear on every path that changes them, and a missed one would show a hidden player.
