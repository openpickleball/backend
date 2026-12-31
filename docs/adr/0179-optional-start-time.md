# 0179. Partners and results files may give a start time

- Status: Proposed (built in issue #941)
- Date: 2026-12-31
- Amends: [ADR 0036](0036-csv-results-files.md) (a second optional column after the layout's 22) and [ADR 0090](0090-partner-match-correction-and-void.md) (a correction may give the start time)

This is the decision record for issue #941.

## Context

A Match can store when it started: `played_at`, with `played_at_utc_offset`, the UTC offset of the place. The engine uses the time to order the matches of one day, and the order can change ratings. But no partner and no results file could send it, so OPEN did not know the order of a day's matches that a partner sent.

Platforms often know the start time of each match.

## Decision

The partner format has one new optional field, `played_at`, on a submission and on a correction. The CSV format has one new optional column, `playedAt`. Both take the same text and go through one parser, `apps/matches/start_time.py`.

### The form

`YYYY-MM-DDTHH:MM`, with optional seconds, then the UTC offset, such as `2026-06-01T18:30-05:00`. The date written in it must be `played_on`.

- **`Z` and `-00:00` are refused.** They give the instant, but not the offset of the place, and many programs write `Z` for every time. Reading `Z` as an offset of zero would be a guess, and it would store a wrong local hour. OPEN can accept `Z` later without breaking anybody. It could not refuse it later. `+00:00` is accepted, because some places use it.
- **The API document says `string`, with no `format: date-time`.** A client generated from that format turns the value into a date object. Many of those write `Z` and lose the offset.
- **It is not checked against the clock.** A `played_on` in the future is refused already. A match may start before its scheduled time, so a check of the hour would refuse real matches.

### Corrections

A correction that leaves `played_at` out keeps the stored time while `played_on` stays the same, and clears it when `played_on` changes. Null does the same as leaving it out. Many clients write null for every field they did not set, and a time lost that way could not be recovered. So a partner cannot remove a time and keep the date.

### The column

`playedAt` comes after `matchNumber`. A file has 22, 23, or 24 columns, and the number alone says which layout it is. A file that uses only `playedAt` keeps an empty `matchNumber` column. Files made before this read as they did.

### What it does not do

- No partner response shows the time, not even to the application that sent it. A field can be added later without a breaking change.
- It does not tell two matches apart. The external ID and the match number do (ADR 0148). A duplicate does not add its time to the stored match.
- The evaluation export still leaves `played_at` empty (ADR 0157).

## Consequences

- The engine plays the matches of a day that have no start time first, then the others by time. So a day where only some matches have a time can be in the wrong order. OPEN does not change this, because it is the engine's order. The docs ask for the time of all of a day's matches, or of none.
- A start time with its offset says more about where a player was, and when, than the date alone. Staff can see it, and each player of the match gets it in their own data export (ADR 0051). The personal data inventory says who sends it and who sees it.
- A partner that already sent a key named `played_at` was ignored until now, and is read from now on. No partner was in production when this was built.

## Alternatives considered

- **Two fields, a time and an offset.** Refused: one text holds both, and the two could disagree or one could be missing.
- **A time zone name, such as `America/Chicago`.** Refused: it needs the time zone rules of that day to give an offset, and one hour a year is ambiguous.
- **Accept a time with no offset and use the Event's place.** Refused: an Event has no time zone.
- **Refuse a day with only some times.** Refused: matches of one day arrive in separate requests and from several senders, so no request can tell.
