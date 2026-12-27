# 0143. Public network stats show rounded counts, and none under 10

- Status: Accepted
- Date: 2026-12-19
- Amends: [ADR 0074](0074-player-rankings.md) (decision 7 rejected a count of rated players) and [ADR 0109](0109-rating-percentiles.md) (no response holds a population count)
- Amended by: [ADR 0169](0169-open-reports-its-own-late-scheduled-jobs.md) (OPEN itself reports a stopped refresh, not a Sentry cron monitor)

This answers issue #580.

## Context

OPEN publishes everything that is safe to publish (#579). How many matches, players, organizers, and partners the network has is worth knowing, and no source shows it today.

A count can still say something about a person. A count of 1 rated player, in a small network, is close to naming them. An exact count that moves by one says that one more player was rated, or that one left. ADR 0074 rejected a total count of rated players for that reason: next to a ranking, it shows how many players are hidden.

## Decision

The maintainer decided the rule on #580 on 2026-12-19.

- **The rule.** A count under 10 is `null` with `below_threshold: true`. A true zero is answered the same way. Every other count is rounded down to the nearest 10, so 19 is 10. The rule covers every count in the response. An app shows a hidden count as "fewer than 10".
- **The operation.** `GET /api/v1/status/network` (`get_network_status`), with no sign-in and only the per client IP throttle (ADR 0030).
- **What is counted.** Every count covers all of OPEN. "The last 30 days" is every match played on or after the UTC date 29 days ago. A match just played in a time zone ahead can be dated tomorrow in UTC, and it counts too.

  | Count | What it holds |
  | --- | --- |
  | `matches_total` | Matches that count toward ratings now: confirmed, and not held as a possible duplicate. A pending, disputed, or voided match is left out. |
  | `matches_last_30_days` | Those of them played in the window. |
  | `players_rated_singles`, `players_rated_doubles` | Players with a stored rating in that official rating, provisional or not, established or not, whose Account is active. A deleted Account is left out. |
  | `events_active_last_30_days` | Events with a counted match played in the window. |
  | `organizers_active_last_30_days` | The Organizers of those Events that are verified now. |
  | `partner_applications_approved` | Partner Applications approved now: not suspended, revoked, or still sandbox only. |

- **What else it shows.** The last replay's as-of date, config version, and config fingerprint, as they are (null when there has been no replay), `demonstration: true` while ratings are demonstration ratings, and when OPEN counted.
- **What it never shows.** No breakdown by region, club, age, or gender division, and no name or OPEN Code.
- **Only published values are stored.** The `refresh-network-snapshot` beat entry counts every 15 minutes, rounds each count at once, and replaces the one row of `network.NetworkSnapshot`. No exact count is stored, returned by the task, or logged, and no history is kept. Check constraints refuse a count the rule would not publish, and a second row. The operation reads that row and counts nothing.
- **Caching.** The 200 and the 304 carry `Cache-Control: public, max-age=300` and a strong `ETag`. A 429 or a 503 is never publicly cached. A response that carries a cookie is `private` (ADR 0129).
- **Before the first count** the operation answers 503. "Fewer than 10" would be a made-up answer then.

This amends ADR 0074, decision 7, and ADR 0109. A ranking and the rating lookup still hold no count. These stats do hold one, rounded, of a different and wider population: every rated player, not those who may appear in a ranking.

## Consequences

What the numbers can still tell, accepted with the rule:

- **A step.** When a count changes, the true count crossed a multiple of 10 since the last refresh, up or down. It does not say which match, player, Organizer, Event, or application was added or left. Someone who submits matches of their own can work out the true total that way, and then see when another match counts, but not whose.
- **Many at once.** A results file, or a moderator's bulk void, can move the match counts by many tens in one refresh. Someone who already knows which Event or submitter it was learns roughly how many matches it had. It names nobody, and a signed-in Account can already work out about the same from players' match histories.
- **Two counts together.** The total minus the last 30 days gives the number of older matches, to within 10.
- **Compared with public lists.** More active Organizers than the public listing shows (ADR 0124), or more approved applications than partners announce, says that some are not listed. It does not say which.
- **Compared with rankings.** More rated players than a ranking could show says that some players are not in rankings. It says about how many, never who. A player who left rankings is not marked in any way.

Also:

- A count can be up to about 20 minutes old: 15 minutes between refreshes, and five in a cache. If the task stops, the last stats stay, and `generated_at` shows their age. OPEN reports a beat entry that is late or keeps failing (ADR 0169).
- The counts read the whole ledger 96 times a day, in the worker and never in a request. If that gets slow, count less often before counting less.
- After a fresh database's first deploy, the operation answers 503 for up to 15 minutes.

## Alternatives considered

- **Exact counts.** Rejected: a small count points at people, and a change of one is a change of one person.
- **Showing zero as zero.** Rejected: an answer that tells 0 from "fewer than 10" shows when the first one arrives.
- **Random noise, or holding a step until the count is well past it.** Not done: the decided rule is simple to explain and to check, and what a step tells names nobody.
- **Counting in the request, with a cache.** Rejected: an anonymous request could make the database count the whole ledger.
- **Keeping a history of the counts.** Rejected: nothing needs it, and a series shows each step with its time.
