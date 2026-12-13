# 0091. Partner bulk match submission

- Status: Proposed
- Date: 2026-12-03
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: the reads name a player aged 13 to 17 like an adult)
- Amended by: [ADR 0133](0133-matches-older-than-30-days-are-refused.md) (issue #594: a request sent again lists a match played more than 30 days ago as `too_old`, not as a duplicate)

This answers issue #72. It amends ADR 0086 (the request line limit in front of the app) and ADR 0030 (how a bulk request counts against the partner throttle).

## Context

Platforms that already send results in bulk to a standard external rating system want to send OPEN many matches in one request, with a list of the matches recorded and a list of those that failed (decisions F3 in #1). The single partner endpoint (#32, ADR 0085) fixes the per-match check order: the Event, the application's authority for it before any player is looked up, the players and Club, then `record_match()` in its own transaction. Several rules constrain a bulk path:

- `record_match()` takes advisory locks that last until the outermost transaction ends, so a path that records several matches must record each in its own transaction (ADR 0011). An all-or-nothing mode is deferred (ADR 0036).
- A batch path creates one Submission Batch and passes it for every match, so a moderator can void the request in one action (ADR 0032). A batch never confirms a pending match (ADR 0036). A large batch is flagged, not held (ADR 0049).
- Every request body is limited to 2.5 MiB before Django reads it (ADR 0040).
- A partner re-checks a request's matches with one GET of the match list by external ID, up to 100 values (ADR 0085). gunicorn's default request line limit, 4094 bytes, fits about 80 UUID-length IDs (fewer at 128 characters), and gunicorn answers a longer line with its own error before Django runs (noted on #72 and in ADR 0086).

## Decision

- **One operation.** `POST /api/v1/partner/matches/bulk` (`submit_partner_matches_bulk`), with `PartnerAuth` for `matches:write` and `partner_throttle` only.
- **The throttle counts the request once.** A bulk request counts once against the application's `partner_throttle` budget (#119, ADR 0030), like any other request, whatever the number of matches in it. This was decided on #72 from the note #119 left for it. Per-match budgeting is not done: the 100-match cap bounds one request, and the unusual submission rules (ADR 0049) watch daily volume.
- **1 to 100 matches.** The body is `{"matches": [...]}`. An empty list or more than 100 is refused as a whole with a fixed-text 422 on `body.matches`, before any item, Event, or Player is read. The issue asked for 400; every other validation error, and the sibling caps of 100 on the match list's `external_id` filter and the rating lookup, are 422 (CLAUDE.md, API), so this one is too.
- **Per match, never all or nothing.** Each item is parsed on its own (`MatchSubmissionIn.model_validate`), so a malformed item fails only itself, then checked in the single endpoint's order and recorded in its own transaction. Both endpoints share these steps in `apps.matches.partner_submissions`: `check_partner_submission` (the Event, the authority check, and the players) and `record_partner_submission` (the record in its own transaction), which the single endpoint calls through `submit_partner_submission`. `record_match()`'s own pre-write checks are one public function, `apps.matches.services.check_match_submission`, so the coming dry run (#296) can reuse both.
- **One answer shape.** 200 with `succeeded` (`external_id` and the new match's OPEN Code) and `failed` (`SubmissionFailureOut`: the `external_id` when it passes the format's `external_id` rules, else null, and the error body the single endpoint returns for that match), both in request order. Body field paths are under `body.matches.<index>`; a duplicate's item keeps its `match` or `external_id` field. The bodies come from one pure function, `config.api_errors.error_body`, which the exception handlers use too, so the two endpoints cannot drift. The answer names no player.
- **Duplicates.** A repeated `external_id`, from an earlier request or earlier in the same one, fails as `duplicate_match` and names the earlier match. Sending the same request again records nothing new and lists every match as a duplicate, so a partner retries a request that failed partway by sending it again. A batch never confirms a pending match (ADR 0036): an exact duplicate of a player's pending report fails, with `existing_code` only under ADR 0011's rule.
- **One batch per request, created lazily.** The Submission Batch (the application as submitter, no Event and no Club, so a request may span Events, and `expected_size` the number of items) is created in the transaction of the first match that records. A request that records nothing leaves no batch. The batch's recorded match notices are scheduled once, after the last item (`schedule_batch_notices`), so each player gets one notice for the request. They are scheduled in a `finally` block, so they are also scheduled when an unexpected error ends the request after some matches recorded: a batched match gets no notice of its own, and a retry reports it as a duplicate, so this is the only time its players are told.
- **Ratings after commit.** Matches recorded in bulk queue their rating update through the existing `match_confirmed` receiver after each commit. No rating work runs in the request.
- **The request line.** `gunicorn.conf.py` sets `limit_request_line` to 8190, gunicorn's non-zero maximum, with `limit_request_fields` (100) and `limit_request_field_size` (8190) set explicitly at their defaults. That fits a GET of the match list with 100 external IDs of up to 68 characters that need no percent encoding, with room for `limit=100` but little more; other filters or longer IDs fit fewer IDs. The list's and the rating lookup's descriptions say so; a longer line gets gunicorn's 414.

## Consequences

- A request of 100 matches runs 100 recordings one after another in one web request. Locally, 100 matches took about 2 to 3.5 seconds, well inside gunicorn's 30-second worker timeout, but a slow database could push a full request close to it. A request cut off partway keeps the matches it recorded; a retry reports them as duplicates and records the rest.
- An unexpected server error on one item ends the request with a 500, and the items before it stay recorded. Their players are still sent the batch's notices, scheduled as the request ends. The same retry recovers the rest.
- At its timeout gunicorn first aborts the worker, which raises `SystemExit` in the request, so the `finally` block still schedules the notices. A worker killed outright (gunicorn's later `SIGKILL`, or out of memory) runs no `finally` block, so the notices for the matches that request recorded can be lost. Unlike the CSV path, which processes in a task and can be run again, nothing sweeps for a bulk batch whose notices were never sent. The matches still count and the players see them in their match list.
- The largest valid request (100 doubles matches with every text field at its limit in characters whose JSON escapes are longest) is about 1.5 MB, under the 2.5 MiB body limit. A body of 100 items with 10 players a team and the longest platform IDs can pass the limit, but no such item can be recorded.
- An application's partner throttle counts requests, not matches, so one request may record 100 matches. The unusual submission rules (ADR 0049) flag daily volume. They flag a batch as large only when its `expected_size` is over `UNUSUAL_SUBMISSION_BATCH_SIZE`, 100 by default, so with the default no bulk request (at most 100 matches) is ever flagged as large; only a lower setting would flag one.
- A player aged 13 to 17, or one whose birth year and month were removed, is recorded as in a single submission; the bulk answer names only external IDs and match codes, and the reads follow `shared_with_partners`.
- A moderator's bulk void of a request's batch (`void_submission_batch`) does not stop the request while it is still running: the later items of that one request still record into the voided batch, and the moderator voids the batch again to catch them. A CSV upload differs: the void fails its pending Results File, and processing stops. The window is one request, a few seconds.
- App Platform's proxy in front of gunicorn may have its own request line limit. That limit is not OPEN's to set (ADR 0086); the 8190 here is OPEN's server limit.

## Alternatives considered

- **A typed list body (`list[MatchSubmissionIn]`).** Rejected: one malformed item would refuse the whole request with a 422.
- **All or nothing.** Deferred by ADR 0036. Each match still needs its own transaction (ADR 0011).
- **Create the batch before the first item.** Rejected: a request where every item fails would leave an empty batch.
- **A POST variant of the match list for long external IDs.** Not needed for IDs up to 68 characters; left open.
- **400 for over 100 matches**, as the issue wrote. Rejected for 422, the API's status for every validation error.
