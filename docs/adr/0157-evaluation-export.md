# 0157. The evaluation reads a private export with OPEN Codes and real dates

- Status: Accepted
- Date: 2026-12-24
- Amends: [ADR 0009](0009-personal-data.md) (a new purpose, and private files that hold OPEN Codes outside the database)

This answers the privacy review that issue #789 asks for. It records the project owner's answers of 2026-12-24 and nothing more. The export is built (`manage.py export_evaluation_data`), and the Privacy Policy version of answer 1 is 29, published on 2026-12-24 (`MIN_PRIVACY_VERSION`). No export may run yet: the [runbook](../runbooks/evaluation-export.md#before-the-first-export-ever) lists what is still open.

Amended in place on 2026-12-29, by the owner's decision on #711: the pilot reset is withdrawn ([ADR 0152](0152-pilot-reset-recreates-the-database.md)) and Accounts stay. The order of the steps for question 9 counted on it, so an Account can now be older than the policy version. The refusal in that answer still holds, but only for Accounts that are not deleted: the export does not run while such a player or submitter in it has not accepted the version. A deleted Account's acceptance is gone, so it cannot be checked. What to do about those matches is an open question, tracked in condition 4 of the [runbook](../runbooks/evaluation-export.md#before-the-first-export-ever).

Amended in place on 2026-12-31, by the owner's decision on #862: a scoring export also writes `estimates.csv`, the players' own estimated ratings (answer 21).

## Context

The evaluation in `openpickleball/evaluation` checks how well OPEN's ratings predict real matches. Its METHOD.md needs an export of every counted match with codes and dates that do not change. ADR 0144 covers only the de-identified copies for volunteers. Its command removes what the evaluation needs, and the published Privacy Policy describes only those copies.

The [privacy review](../privacy/evaluation-export-review.md) lists each field, 20 questions with their options, and the reasons. The project owner accepted every recommendation and approved the review. No lawyer has reviewed it.

## Decision

The numbers are the review's questions. Question 21 came later than the other 20. Each row is a short form: the full text of the chosen option in the review applies.

| # | Subject | Answer |
| --- | --- | --- |
| 1 | Policies | A: a new Privacy Policy version with its own section, published and asked for by the backend before the first export. The Terms do not change |
| 2 | Pilot notice | A: corrected now, while comments are open, and said so in the discussion |
| 3 | Codes | A: OPEN Codes |
| 4 | Dates and times | B: the real date, and the match's place in the order of that day. No time of play |
| 5 | Doubles categories | B: `singles` and `doubles` only |
| 6 | Confirmations | B: only which teams confirmed |
| 7 | Submitters | A: the submitting player's OPEN Code, else an `S-` code |
| 8 | Key for the `S-` codes | A: a new random key used for nothing else, in the maintainer's password manager with one offline copy |
| 9 | Players who have not accepted the policy version | A: the steps are ordered so that there are none, and the export refuses to run if there is one |
| 10 | Deleted accounts | A: their matches stay, under the same OPEN Code |
| 11 | Players removed for being under 13 | B: every match they played in is left out |
| 12 | Players aged 13 to 17 | A: included, and the policy says so |
| 13 | Opt-out | A: none for now. Decided again when the opt-out is designed |
| 14 | Who runs it | A: only the maintainer, with a superuser Account and on their own machine |
| 15 | Where the files are | B: one encrypted disk and one encrypted offline backup, both deleted on the same date |
| 16 | How long | B: a weekly export that nothing else uses goes after the next count, any other, with everything made from it that holds codes, 90 days after the report of the last cycle that used it, and none is kept more than 18 months |
| 17 | Audit Event | A: one for every export. It holds the last possible day of deletion, 18 months after the export, and no second event records the deletion |
| 18 | Published table by club | B: a club also needs at least 20 different players, and so do the pooled groups |
| 19 | `withheld.csv` | B: no rows, only the number of chains by state |
| 20 | Smallest number of players | A: none |
| 21 | Players' own estimated ratings (#862, decided 2026-12-31) | A: a scoring export has them in a file of their own, by OPEN Code, once Privacy Policy version 32 or later is accepted. Weekly counts and locks do not |

The handling rules under question 15 of the review apply too.

**The game rules** were not one of the 20 questions, and are decided too: METHOD.md will allow the real `win_by` and `cap` values that the backend stores, and only formats the engine can predict are scored (openpickleball/evaluation#9, openpickleball/evaluation#31). The export writes the stored values.

**Not decided:** how METHOD.md describes the matches confirmed without a player on each team, when an organizer sends the same match (openpickleball/evaluation#9). They count in OPEN, so the export holds them.

## Consequences

- The export is a new command. `export_engine_dataset` and ADR 0144 stay as they are.
- METHOD.md changes for answers 4, 5, 6, 11, 15, 16, 18, and 19, and for the game rules, before cycle 1 locks. The review has the wording.
- Nothing is exported before the new Privacy Policy version is published and the backend asks for it. The command does not check every condition for the first export. The [runbook](../runbooks/evaluation-export.md#before-the-first-export-ever) has the full list, and what is still open.
- An Account deletion, an under-13 removal, or the removal of an estimated rating does not reach a file made before it. The time limits bound that.
- The evaluation cannot score the category stats, or test an engine that uses the time of play.

## Alternatives considered

The review keeps every option that was not chosen, with its cost.
