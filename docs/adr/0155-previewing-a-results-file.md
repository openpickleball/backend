# 0155. Previewing a results file without recording it

- Status: Proposed
- Date: 2026-12-22

This answers issue #760. It builds on ADR 0036 (CSV results files), ADR 0092 (the partner bulk check), and ADR 0148 (repeat matches on one day).

## Context

An upload records every good row right away and reports the rest afterward. Out of the Organizer's trial those matches count at once, so an organizer who sent the wrong file, or wrote the wrong player's ID, learns it too late. Partner applications can already check a batch first (#296).

The owner decided on 2026-12-21 that the answer comes in the request and that nothing is stored. A check in the background would have to keep the file, with its names and player IDs, until it ran. The organizer sends the same file again to record it.

A results file is harder to check than a partner's request. A row is judged against the rows before it: two rows can be one match sent twice, or two matches by their numbers, and a match can be held beside another (ADR 0148). Those earlier rows are not in the Ledger when nothing is recorded. And a file has up to 1000 rows, where a request of a partner has up to 100 matches.

## Decision

- **One operation.** `POST /api/v1/organizer/events/{code}/results-files/preview` (`preview_results_file`) takes the upload's form and gives the report the upload would give, as `ResultsPreviewOut`: the error of a file that would fail as a whole, the counts, and the rows. `recorded` means the row would be recorded.
- **The upload's own access checks,** in the upload's order: a recent two-factor step (ADR 0057), one 404 for anyone who may not manage the Event, the size and option limits, and the change window (ADR 0126). The request body limit also covers the new path, so an oversized body is refused before it is read.
- **Shared code, not a copy.** The option checks, the parser, the player lookups, the mapping of each outcome to a row result, and the held-match warning are functions the upload calls too. In place of `record_match()`, the preview runs its model rules (`draft_match`) and its duplicate decision (`check_duplicates`, through `check_file_row`). It never runs `record_match()` and rolls back.
- **The rows before a row are kept in memory.** `repeats.DayLedger` holds what is stored for the file's lineups and dates, and each match the file would add, with the flags it would get and the holds a refused row would end. A `Claim` that carries one is judged by the same rules as any other. The hold rule has a form in Python for these unsaved matches (`MatchFlag.holds`), and a test compares it with `holding_flag_q`.
- **Read once.** What is the same for every row, and the stored matches of every lineup, are read once for the file. In the ordinary cases the number of queries does not grow with the rows.
- **Nothing written, no lock.** Once the options pass, everything runs in ADR 0092's read-only transaction, always rolled back. Tests count every table's rows and look for signals, callbacks, tasks, and locks.
- **The one difference from the upload's report** is the OPEN Code of a match that does not exist yet. A `recorded` row names none, and neither does a duplicate of a match that an earlier row of the file would add.

## Consequences

- A preview is advisory. The Ledger, a player, the Event, or the member's access can change before the upload, whose own report is the one that counts.
- A rule added to `record_match()` or `check_match_submission()` must also reach the preview. A test runs both on the same files, fixed and random ones, and compares each row.
- A preview of 1000 rows took under a second in the ordinary cases when this was built, and about 4 seconds for 1000 rows of one lineup and date beside 1000 stored matches, against a request limit of 30 seconds. That was on a developer's machine, not on a production-size instance. The parser reads a file with more rows than the limit to its end, but checks and keeps no row past it.
- **It shows whether a stored match exists,** as the upload does and as ADR 0092 accepted for partners: a member can learn that some match with these players and date is stored, and a preview leaves no record and is not audited. It names a code only where the upload would (ADR 0011). Asking needs a member of the Event's verified Organizer with a recent two-factor step and the players' OPEN Codes. The Account throttle counts each preview once.

## Alternatives considered

- **Run the upload and roll back.** Rejected by the issue and by ADR 0092: it takes locks, issues OPEN Codes, and runs signal receivers.
- **A pending upload the organizer then confirms.** Rejected by the owner: OPEN would keep the file, with its names, until the organizer comes back.
- **A `dry_run` option on the upload.** Rejected for ADR 0092's reason: a client that dropped it would record matches.
- **Check each row with the upload's own queries.** Rejected: about 20 queries a row do not fit in one request.
