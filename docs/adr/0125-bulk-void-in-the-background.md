# 0125. The moderator bulk void runs in the background

- Status: Proposed
- Date: 2026-12-10
- Amends: [ADR 0032](0032-submission-batches-and-bulk-void.md) (how the admin runs a bulk void, and what a run that stops partway does)
- Amended by: [ADR 0128](0128-approved-apps-submit-matches-directly.md), 2026-12-13 (#559: revoking an app stores a run too, with a third scope, `revocation`, for its trial matches still waiting for confirmation; that run does not check that the moderator is still a match moderator, and voids even a match they played in, or one that holds a match they played in)
- Amended by: [ADR 0154](0154-organizers-void-a-results-upload.md) (issue #761: a member of an Event's Organizer stores a run too, with a fourth scope, `organizer`, for one results file; each match follows the Organizer's rules, never the moderator's, and the run tells each player once when it finishes)

This answers issue #542.

## Context

ADR 0032 gave moderators two bulk void actions: every match of an upload batch, or every match one submitter recorded on or after a day. The admin ran the whole loop in one web request. A large scope could pass the server's request timeout. The voids done so far stayed, but that run recorded no `match.bulk_void` Audit Event, and the moderator had to run it again until it finished. This is the cleanup OPEN depends on when a bad submitter gets through, so it must finish at any size.

## Decision

- **A stored run.** When the moderator confirms, the admin checks the action as before (moderator first, then the reason, then a stored batch or submitter), fails the pending Results Files in scope as before, and stores a `matches.BulkVoidRun`: the scope, the batch or the submitter and date, the moderator, the reason, and the largest match row id in scope at that moment. Nothing is voided in the request.
- **A task with the run id only.** The admin queues `apps.matches.tasks.run_bulk_void` with the run's row id, on commit, on the `default` queue. No reason, name, or email passes through the broker.
- **The scope is fixed when the run is stored.** The run voids only matches in scope with a row id up to the stored one, so matches recorded later are left for a later run, as ADR 0032's "reads its list once" did.
- **The moderator is checked again inside the task.** Before any match is read, the task checks that the moderator is still a moderator (`is_moderator`, an active Account with `matches.moderate_match`). If not, no match is voided, every match left in scope that is not voided counts as refused, and the run finishes. Each match still goes through `_void_as_moderator`, with `moderates` and the linked hold rule (#326), so the per-match rules are unchanged.
- **Progress is stored with each void.** Each match is voided in its own transaction, which first locks the run's row and then stores the run's progress (the last match done, the three counts, and the time). A run that stops partway resumes where it stopped, with exact counts, and a match it already did is never counted twice, even if two parts of one run ever overlapped.
- **Parts.** The task stops taking new matches after one minute (or at its soft time limit) and queues the next part of the same run at the back of the queue. Production runs one worker process for every queue, so short parts let email, push, and rating tasks run between them. Each part's time limits (4 and 5 minutes) stay far under the broker's one-hour visibility timeout. A run of any size finishes without the moderator.
- **One lock per scope.** A part runs only while it holds a cache lock for its batch, or for its submitter whatever the date. When another run holds it, the part is queued again a minute later, and the wait counts as progress, so the sweep does not queue it a second time. The lock expires after the hard time limit, so a killed part cannot leave it held.
- **Exactly one event per finished run.** A run finishes under its row lock: it records one `match.bulk_void` Audit Event with the same shape as before (the target, scope, date, the three counts, and the reason), sets `finished_at`, and queues the recorded match notices for the batches whose Results Files the run failed, all in one transaction, the notices on commit. A finished run does nothing when run again, so a repeated or redelivered task records no second event and sends no second notice.
- **Errors.** Any other error in a part is logged with the run id and the error class only, and the part is tried again up to three times, a minute apart, then fails with a fixed-text error that carries no other error. A broker error when queueing a part is logged the same way.
- **A sweep.** Every 15 minutes, beat runs `sweep_bulk_void_runs`, which queues again every unfinished run with no progress for 15 minutes (a part killed by its time limit or the system, retries that ran out, or a part that was never queued), and marks it so the next sweep waits another 15 minutes. A run still going only waits on its lock.
- **Where the moderator sees it.** The admin's message says the run is queued, and the match's detail page lists the bulk void runs for its batch and its submitter, with their state and counts (row ids, dates, and counts only, never a name, an email, or the reason). Moderators do not have the audit log permission, so the page, not the audit log, is where they look.
- **The services stay.** `void_submission_batch` and `void_submitter_matches` keep their checks and results: each stores a run and runs it at once in the caller. The admin uses `start_submission_batch_void` and `start_submitter_void` and the task.

## Consequences

- A bulk void no longer depends on the web request's timeout, and a crashed or killed part loses at most the match it was voiding.
- A run that stalls finishes after the next sweep, without the moderator. A run that keeps failing is tried again every 15 minutes and logs each failure; the runbook says what to look for.
- The recorded match notices for the left-counting matches of a failed Results File wait for the run to finish.
- A run row links to the submitting Account and the moderator's Account with `PROTECT`. Both are already kept by their matches and Audit Events at Account deletion. The run is not in the data export (ADR 0051): the submitter's export already shows each voided match, and the moderator's shows their `match.bulk_void` event.
- Two runs on the same scope wait for each other. A second run on a scope another run already voided skips every match, as a second run did before.
