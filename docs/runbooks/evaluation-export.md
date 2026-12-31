# Make an evaluation export

How the maintainer exports the counted matches for the evaluation of the ratings ([ADR 0157](../adr/0157-evaluation-export.md), issue #789). `METHOD.md` of [openpickleball/evaluation](https://github.com/openpickleball/evaluation) says when an export is needed and what is done with it.

The files are identifiable personal data. They hold no names, but they hold OPEN Codes, and any signed-in player can look up an active player's name by their code. The files of a scoring export also hold the estimated ratings that players gave at signup (#862). This is not the volunteers' [Engine Dataset](engine-dataset.md), and it is never given to anyone.

## Rules

They come from the [privacy review](../privacy/evaluation-export-review.md):

- Only the maintainer runs it, on their own machine, with their own superuser Account.
- The files stay on one encrypted disk, with one encrypted backup that the maintainer holds offline. The folder is outside every repository and every synced folder, and only its owner can read it.
- No file, row, or code goes into an issue, a pull request, a chat, an online tool, or an AI service. That includes a coding assistant working in the evaluation repository.
- Both copies are deleted on the same date ([below](#delete-the-files)).

## Before the first export ever

**Nothing may be exported yet.** The first export also waits until January 30, 2027, when Privacy Policy version 31 takes effect, even if everything else is done sooner. These conditions are still open: the corrected pilot notice (2), the release in production (3), the matches of Accounts deleted without accepting (4), and the policy's line that no file has been made (5). The command does not check that they are met, and it can run before they are. Only this list stops an early export. When a condition is met, mark it here: this is the only list of what is open.

1. Done: `METHOD.md` and `open-eval` read this format (openpickleball/evaluation#31).
2. Two texts are published:
   - Done: the Privacy Policy section "Checking how well ratings predict matches". Version 29, published on openpb.org on 2026-12-24, is the first with it.
   - **Open:** the corrected pilot notice, `PILOT.md` in `openpickleball/.github`. Today's text describes only the copies for volunteers.
3. The backend asks for that version:
   - Done on `main`: `MIN_PRIVACY_VERSION` in `apps/ratings/evaluation_export.py` is 29, and the default `PRIVACY_POLICY_VERSION` is a later one.
   - **Open:** a release that holds this number, and asks for version 29 or later, runs in production.

   A scoring export needs version 32 or later (`MIN_SCORE_PRIVACY_VERSION`), the first that names the players' estimated ratings. It takes effect on February 6, 2027, and no scoring export may run before then. The command does not check that date. It refuses to score while OPEN asks for an older version.

   When a new field needs a later version, never set the number of one that is not published.
4. **Open:** what to do about the matches of an Account that was deleted without accepting the policy version. OPEN is not reset before the pilot opens (#711, decided on 2026-12-28) and Accounts stay, so an Account can be older than that version. The command refuses to run while a player or a submitter who still has an Account has not accepted it (`MIN_PRIVACY_VERSION`, and `MIN_SCORE_PRIVACY_VERSION` for scoring). For scoring that version is 32, so there the decision also covers an Account that accepted 29 to 31 and was then deleted. It cannot check a deleted Account, because its acceptance is gone. So the decision covers every deleted Account with a counted match, unless another way is found to tell which of them had accepted. The owner decides this before the first export.
5. **Open:** the published Privacy Policy has to stop saying "No file has been made yet" (in `openpickleball/frontend`, with the version raised there and in this repository; the wording is collected on openpickleball/frontend#778). That line must be gone before the first export.
6. Make the key for the `S-` codes, the private codes of submitters who have no Player:

   ```bash
   openssl rand -hex 32
   ```

   Keep it in your password manager, with one offline copy, and use it for nothing else. Never put it in a settings file, the export folder, a repository, or a command. If it is lost, new exports get other `S-` codes, and only the check by submitter across exports breaks. Change it only between cycles, or at once if it leaks.

## For each export

1. **Find your Account's row id** in the admin: the number in its admin URL.
2. **For scoring only, look up the daily expiry job.** Beat sends it at 03:30 UTC. In the worker's runtime logs (`doctl apps logs <app-id> worker --type run`), find the lines `Task apps.matches.tasks.expire_disputes_and_holds[<id>] received` from the 48 hours before the export. Give the `time` of the first one for each id. Give it whether the run succeeded or failed: a failed run may have voided matches first. If the next line for that id is `Discarding revoked task`, the message expired and did not run: leave that id out. The logs start at the last deployment, so note the times before any deploy in those 48 hours, or do not deploy in them. If the logs do not reach back to a day's 03:30, they cannot show whether the job ran: look for `match.expire` events in the audit log, which a run writes when it voids a match, and write what stays unknown in your private notes. Use `--no-expiry-runs` only when you know that the job did not run at all, never because a line is missing.
3. **Open the database to your address** as [data store access](data-store-access.md), section 1, describes. Unset every `PG*` environment variable first (`env | grep '^PG'` prints nothing), since one can send the command to another database.
4. **Run the export** from a checkout of the deployed commit. Name the production database on the command itself: without `DATABASE_URL`, it reads the database in your local `.env`, and exports made-up data without saying so. The export reads no encrypted field, so most settings can stay local. Three cannot: `PRIVACY_POLICY_VERSION`, `MATCH_DISPUTE_EXPIRY_DAYS`, and `MATCH_DUPLICATE_HOLD_DAYS` must be production's, since the last two decide how many matches a scoring export calls overdue. The commands below leave them empty, which gives the defaults that production uses. If production sets one, write its value there. `--output-dir` is a new directory on the encrypted disk.

   For the weekly count, or with `--purpose lock` for a lock:

   ```bash
   DATABASE_URL='postgresql://open_app:<password>@<pg host>:25060/open?sslmode=require' DIRECT_DATABASE_URL= DATABASE_POOLED= PRIVACY_POLICY_VERSION= MATCH_DISPUTE_EXPIRY_DAYS= MATCH_DUPLICATE_HOLD_DAYS= uv run python manage.py export_evaluation_data --run-by 45 --purpose count --output-dir /mnt/encrypted/evaluation/export-1
   ```

   For scoring, at 12:00 UTC on export day. Repeat `--expiry-run` for each run, or give `--no-expiry-runs` when the job did not run at all:

   ```bash
   DATABASE_URL='postgresql://open_app:<password>@<pg host>:25060/open?sslmode=require' DIRECT_DATABASE_URL= DATABASE_POOLED= PRIVACY_POLICY_VERSION= MATCH_DISPUTE_EXPIRY_DAYS= MATCH_DUPLICATE_HOLD_DAYS= uv run python manage.py export_evaluation_data --run-by 45 --purpose score --output-dir /mnt/encrypted/evaluation/export-2 --window-start 2027-03-09 --stopping-date 2027-04-10 --expiry-run 2027-05-11T03:30:00+00:00 --expiry-run 2027-05-12T03:30:00+00:00
   ```

   It asks for the key and does not show it. Paste it, never type it: a key with one wrong digit is accepted and gives other `S-` codes. When standard input is not a terminal, it reads the key from its first line.
5. **Close the database** to your address again.
6. **Copy the directory** to the encrypted offline backup.

It writes `matches.csv`, and for scoring also `window_counts.json` and `estimates.csv`. `estimates.csv` has only its header row when no player in the matches has an estimate. It prints counts only. "Counted matches left out" are the matches of a player removed for being under 13.

## When it refuses or fails

- **A player or a submitter who still has an Account has not accepted the policy version.** That is version 29 or later for a count or a lock, and 32 or later for scoring. This can happen: Accounts are not erased before the pilot opens, so one can be older than that version. Do not work around it: find out whose acceptance is missing and why. An Account that was turned off, but not deleted, cannot sign in to accept a newer version. The command does not refuse for a deleted Account, because it cannot check one ([condition 4](#before-the-first-export-ever)).
- **"OPEN does not ask players to accept the Privacy Policy version that describes this export".** `PRIVACY_POLICY_VERSION` in the environment of the command is lower than `MIN_PRIVACY_VERSION`, or for scoring than `MIN_SCORE_PRIVACY_VERSION`. Use production's value. Never raise it only for the run: if production's own value is lower, the export may not run.
- **"The export failed".** Nothing was exported. If a directory is left at the output path, delete it, and run it again.
- **"The export was recorded, but its files could not be written".** The Audit Event stays, for an export that does not exist. Free the disk, and run it again. If the message says that some files may be left, delete the directory first.
- **The run was killed, or stopped with Ctrl-C.** Its Audit Event may stay. Delete the directory it started, whatever it holds. It may be empty, cut short, or whole.

## Delete the files

| Export | Delete both copies |
| --- | --- |
| A weekly count that nothing else uses | Once the next count is recorded |
| Any other, with everything made from it that holds codes | 90 days after the report of the last cycle that used it |
| Every export | At the latest on `delete_by` in its Audit Event, 18 months after the export, even if a rule could still use it |

Each export records one `evaluation.export` Audit Event with a random id (`export`), the purpose, the number of matches, the sha256 of each file, and `delete_by`. To find the event of a file, compare `sha256sum matches.csv` with `matches_sha256`, or `sha256sum estimates.csv` with `estimates_sha256`. Two exports with the same estimates have the same `estimates_sha256`. No event records the deletion.

## If a file is lost or leaks

Treat it as a breach: [incident response](../security/incident-response.md), "Recover an Evaluation Export".
