# Privacy review: the evaluation export

- Status: **approved, and the 20 questions are answered.** The project owner accepted every recommendation and approved the review on 2026-12-24. [ADR 0157](../adr/0157-evaluation-export.md) records the answers. The export is built, and the Privacy Policy describes it since version 29. No export may run yet: the [runbook](../runbooks/evaluation-export.md#before-the-first-export-ever) lists what is still open.
- **Settled after the 20 questions, on the same day:** the Audit Event holds the last possible day of deletion ([question 17](#17-what-does-the-audit-event-record)), and METHOD.md will allow the real game rules (win by 1, and a score cap). **Still open:** how METHOD.md describes the matches confirmed without a player on each team. The export does not depend on it. See [Differences found](#differences-found).
- **Added on 2026-12-31:** [question 21](#21-do-the-files-hold-the-players-own-estimated-ratings), about the players' own estimated ratings (#862), and its answer.
- Date: 2026-12-23, answers added 2026-12-24, question 21 added 2026-12-31
- Issue: [#789](https://github.com/openpickleball/backend/issues/789)
- Reviewed against: [METHOD.md](https://github.com/openpickleball/evaluation/blob/491cc1e5c69e142a25bbcc03114f47a481192a62/METHOD.md) of `openpickleball/evaluation` (a draft, "not locked"), Privacy Policy version 28 and Terms version 9 as openpb.org showed them on this date, [ADR 0009](../adr/0009-personal-data.md), and [ADR 0144](../adr/0144-de-identified-engine-dataset.md)

No lawyer has reviewed this. "Recommended" marks what the review proposed. The line "Decided" under each question gives the owner's answer. The options that were not chosen stay, with their reasons.

## In short

The evaluation checks how well OPEN's ratings predict real matches. For that it needs a file of every match that counts, and METHOD.md says what the file holds. Evaluation cycle 1 cannot lock until the export exists.

- **The file is identifiable personal data.** It has no names, but it holds OPEN Codes. Any signed-in player can look up the name behind the code of an active player.
- **The published Privacy Policy does not cover it.** It describes another kind of copy, with random codes and moved dates, and it says that OPEN Codes, events, and clubs are left out. A new version is needed first.
- **The existing command cannot be used.** `export_engine_dataset` protects a copy that is handed to a volunteer. The same protections break the evaluation.
- **Some fields can hold less.** Leaving out the time of day and who confirmed changes no rating. Leaving out the gender category of doubles matches changes no singles or overall doubles rating, but the category stats can then not be scored.
- **METHOD.md sets no end date for the files.** Question 16 sets one.
- **METHOD.md and the backend disagree on the game rules.** A counted match can be win by 1 or have a score cap, and METHOD.md allows neither. The owner decided that METHOD.md will allow the real values, and it has to change before cycle 1 locks. See [Differences found](#differences-found).

There were 20 questions, and one was added later. [Questions for the project owner](#questions-for-the-project-owner) lists them with the answers.

## What the export would hold

This part describes METHOD.md as it was before the answers. Answers 4, 5, 6, 11, and 19 change what the files hold.

METHOD.md, section 2, defines two files and a few counts. A new copy is made every Monday for the weekly count, and at 12:00 UTC on export day for scoring. Each copy holds the whole history, not only what is new.

"Seen today" says who can already see the value, apart from staff whose role needs it. Sources: the [personal data inventory](personal-data-inventory.md) and `MatchOut` in `apps/matches/schemas.py`.

### `matches.csv`, one row per counted match

| Column | What it tells about a person | Seen today |
| --- | --- | --- |
| `match_id` | The match's OPEN Code. It leads to the match and so to its players | Every signed-in player, in the match history of a player with an active Account |
| `played_on` | The real day a person played | The same |
| `played_at` | The time of day and the UTC offset, so also a rough location | The player only, in their data export |
| `sequence` | The order within the day. Little on its own | Nobody |
| `rating_format` | `mixed_doubles`, `doubles_men`, or `doubles_women` gives the gender division of all four players | The players of the match, for their own matches (rating history and data export). Others can sometimes work it out (ADR 0156) |
| `match_type` | Tournament, league, club play, or self-reported | The player, in their data export. Others can mostly tell from the event |
| `event`, `club` | Where a person plays, and with which group | Every signed-in player, with the match |
| `scoring`, `points_to`, `win_by`, `cap`, `best_of` | Nothing on their own. A rare format makes a match easier to find | Every signed-in player, with the match |
| `team_a`, `team_b` | Who played with and against whom, by stable OPEN Code | Every signed-in player. The code of a deleted or inactive player is not shown |
| `games` | The scores | Every signed-in player |
| `confirmed_by` | Which players agreed with the result | Each player sees their own. The players in the match see only whether each team confirmed |
| `submitted_via`, `submitter`, `submitter_team` | Who sent the match in, and whether they played in it | Nobody else. A direct match shows the name of the app that sent it |

Most of this is on the screen for any signed-in player, one match at a time. The export is different in three ways: it is everything at once, it adds fields that nobody else sees today, and it leaves the database, so a later deletion does not reach it.

### `withheld.csv` and the counts

`withheld.csv` has one row for each match of a correction chain that was once confirmed and does not count now: `match_id`, `played_on`, `chain_id`, and `status_at_export`. It has no teams and no scores. With a match code and access to the database, a row leads to a disputed or voided match, which today only its players, its event's organizer, and staff see.

The counts (unconfirmed, corrected, and disputed chains in the window) hold no codes. Making them reads the audit log for the cause of each void, and the dispute records. METHOD.md defines the counts but no file format for them, which is noted on openpickleball/evaluation#9.

### What the evaluation makes from the files

These count as personal data too, because they hold codes:

- `history.csv`, the list of matches that `open-eval lock` keeps for each lock. It holds who played, the date, time and order of play, the rating format, and the game format. It has no scores, confirmations, or submitters.
- The private notes METHOD.md asks for: the largest rating changes (section 10), the matches per submitter (section 13), and the weekly monitoring output (section 12).

Only totals and averages are published, with the checks of METHOD.md, section 15. Each lock also publishes sha256 hashes, counts, and the first and last match date. A hash cannot be turned back into the file. But the hash of the history covers no scores and no private key, so while there are only a few matches, someone who knows them could test a guess, such as a time of play or a category, against it. The answers to questions 4 and 5 take both out of the file.

## Why `export_engine_dataset` does not meet METHOD.md

Checked against `apps/ratings/engine_dataset.py`. The command does what ADR 0144 asks. The purposes differ.

| METHOD.md needs | The command does | What breaks |
| --- | --- | --- |
| Player codes that never change | Draws a new random code for each player in each copy (`_Codes`) | No export can be compared with the next |
| A deleted player keeps their code | Gives a deleted player a new code in every match | Their matches no longer add up. The rule of 5 earlier matches fails for anyone with a deleted partner or opponent |
| The real `played_on` | Moves every date back by one secret number of days, between 3,650 and 36,500 | The lock date, the window, and the weekly count cannot be read |
| `match_id` | Leaves it out | A correction, or a match voided after a lock, cannot be traced |
| `confirmed_by` | Leaves it out | Engine 1.0.0 with `v1` rates a self-reported match only when a player on each team confirmed it, so every self-reported match drops out |
| The order of play within a day | Shuffles the matches of a day | Each prediction rests on the matches before it, so a changed order gives other ratings |
| Team A and team B as recorded | Swaps the sides at random, and shuffles the players in a team | `submitter_team` has no meaning, and the same match differs between two copies |
| `points_to`, `win_by`, `cap`, `best_of` | Leaves them out | The engine's win probability depends on the game format |
| `rating_format` with the doubles categories | Writes `singles` or `doubles` only | The category matches cannot be scored as METHOD.md defines (but see question 5) |
| `event`, `club`, `submitted_via`, `submitter`, `submitter_team` | Leaves them out | The checks by club and by submitter cannot be made |
| Every match in `Match.objects.counted()` | Leaves out a match with a player who has not accepted Privacy Policy 22 and Terms 5 or later, or whom a moderator removed for being under 13 | The file is not the set of matches that OPEN counts |
| An export at any size | Refuses below 50 players with an Account | Cycle 1 may need to lock with fewer |
| `withheld.csv` and the chain counts | Writes neither | The report cannot say which matches were kept out |

Changing the command would remove what protects volunteers' copies. The evaluation needs its own command.

ADR 0144 also limits its purpose to its own list of fields, "and for nothing else". So it does not allow this export either.

## What the published policies say

### Privacy Policy version 28, "Improving the rating engine"

The purpose is there: "OPEN will use match results to test and improve the rating engine and the rating spec". The rest describes only the volunteers' copies. It does not fit this export:

| The policy says | This export |
| --- | --- |
| "Each player is a random code made for that copy, and every date is moved by the same random amount, so the real dates don't show." | Uses stable OPEN Codes and real dates |
| "What it will leave out: names, email addresses, birth months and years, gender divisions, OPEN Codes, cities, places, events and clubs." | Holds OPEN Codes, events, and clubs. A doubles category shows gender divisions |
| "What it will hold": who played, scores, side-out or rally, singles or doubles, the kind of match, and dates | Also holds the time and order of play, the other game rules, who confirmed, who submitted, and which matches were disputed or voided |
| "A deleted player gets a new random code in every match." | Keeps the deleted player's OPEN Code |
| "Players removed for being under 13: we haven't decided yet whether their matches will be included. We will update this policy before they are." | METHOD.md includes every counted match |
| "How long: each copy must be deleted within 90 days." | A window alone can last 12 months |
| "Who will get a copy: only volunteers who work on the engine or the rating spec, each approved by OPEN. Each will sign an agreement" | The maintainer keeps the files. Nobody signs anything |
| "No copy has been made yet." | Untrue after the first export |

Three statements hold for this export as they are: "We will never publish these copies", that OPEN treats each copy as personal data, and "You can't opt out yet."

### Terms version 9, "Your information"

"You let OPEN store it, show it and use it to run OPEN, calculate ratings, and test and improve the rating engine and the rating spec, as the Privacy Policy describes." This covers the purpose and leaves the details to the policy. The Terms need no change if the policy is updated.

### The pilot notice

[PILOT.md](https://github.com/openpickleball/.github/blob/main/PILOT.md) says: "Volunteers approved by OPEN do that work on copies with names, OPEN Codes, places, events, and clubs taken out, and with the dates moved." This export would make that untrue. Public comments on the notice are open until January 19, 2027.

### Versions

openpb.org shows Privacy Policy 28 (effective January 9, 2027) and Terms 9 (effective January 2, 2027). The backend asks players to accept 25 and 8 (`config/settings.py`). A player counts as told only once the backend asks for the version that describes this use.

## Questions for the project owner

"METHOD.md change" says whether the answer needs an edit there. The edits have to merge before cycle 1 locks, because a lock fixes METHOD.md. Until then they are cheap.

### 1. How is this use covered in the policies?

**Decided: A** (2026-12-24).

- **A. A new Privacy Policy version with its own section, published and asked for by the backend before the first export. The Terms stay as they are.** Recommended. [Suggested text](#suggested-privacy-policy-text) is below. It can go in a weekly batch (openpickleball/frontend#778).
- B. Treat the current section as enough. The table above shows that it says the opposite on several points.
- C. No export. Cycle 1 cannot lock.

METHOD.md change: none.

### 2. When does the pilot notice change?

**Decided: A** (2026-12-24).

- **A. Correct it now, while comments are open, and say so in the discussion.** Recommended. People can still comment on what will really happen.
- B. Correct it after January 19 with the other changes from the comments. Those who commented did not know about this use.
- C. Leave it, and start the evaluation only on matches played after a later notice. Cycle 1 is delayed.

The sign-up note for leagues ("OPEN also uses match results, with names taken out, to improve its rating engine") stays true. METHOD.md change: none.

### 3. Stable codes: OPEN Codes, or private codes made for the evaluation?

**Decided: A** (2026-12-24).

This covers players, matches, events, and clubs.

- **A. OPEN Codes, as METHOD.md says.** Recommended, as long as only the maintainer holds the files (question 14). The maintainer can already read the database, so the file shows them nothing new. The risk is a lost or copied file, and encryption covers that (question 15). A leaked file gives names to anyone with an OPEN account.
- B. Private codes from a keyed hash, the same in every export. A leaked file no longer leads straight to a profile. But real dates, scores, and clubs stay in it, and any signed-in player can search match histories for them, so this slows someone down and does not stop them. `open-eval` accepts only codes in OPEN's form, so the private ones would have to look the same. Choose this if anyone other than the maintainer will ever hold a file.
- C. New random codes in each export. The evaluation cannot work.

With B, the last tie-break in the order of play, `match_id`, would sort differently from the engine's own, unless the export also gives the order (question 4, option B).

METHOD.md change: none for A. B changes section 2 (the "From the backend" cells of `match_id`, `event`, `club`, `team_a`, `team_b`, `confirmed_by`, and `submitter`, the codes in `withheld.csv`, and the paragraphs that start "User accounts and partner applications", "The file holds no names", and "A player's code never changes") and the first point of section 15.

### 4. Dates: the real day, and the time too?

**Decided: B** (2026-12-24).

- A. The real date and the time of play with its UTC offset, as METHOD.md says.
- **B. The real date, and the match's place in the order of that day instead of the time.** Recommended. Lock dates, windows, and counts need the real day. METHOD.md uses the time only for "ordering within a day", and so does engine 1.0.0 (`ledger_order`). When and where a person usually plays is among the most revealing things in the file, and some of these players are 13 to 17.
- C. Moved dates. The weekly count and the lock compare match dates with today's date, so this does not work.

B needs no change to the evaluation's code: `played_at` may be empty and `sequence` may be any whole number. Two costs: a match's place can change between exports when another match of that day is confirmed late or voided, so two exports have to be compared by `match_id` and not by whole rows. And a later engine that used the time itself could not be tested.

METHOD.md change: none for A. For B, section 2, the `played_at` and `sequence` rows, and the paragraph that starts "`played_at` carries its UTC offset".

### 5. Doubles categories, which show gender divisions?

**Decided: B** (2026-12-24).

- A. All five rating formats, as METHOD.md says. The policy must then say that a copy can show a player's gender division. That includes players who hide it, and players aged 13 to 17, who cannot show it.
- **B. `singles` and `doubles` only.** Recommended. OPEN has two official ratings, singles and overall doubles, and the categories are stats (ADR 0103). The policy's promise to leave gender divisions out stays true. The engine gives the same overall doubles ratings either way (see [What was checked](#what-was-checked)).

What B costs: the evaluation cannot score the category stats. Mixed, men's, and women's matches are predicted from overall doubles ratings. More matches meet the rule of 5 earlier matches, because all doubles count together, so a window reaches 400 sooner.

METHOD.md change: none for A. For B, the `rating_format` row in section 2, and in section 3 "(`rating_format` is `doubles` or one of the doubles categories)" and the sentence that starts "A category match". Section 6 ("each baseline keeps one rating per player per rating format") and the experience groups in section 11 rest on the categories too.

### 6. Confirmations: who confirmed, or only which teams?

**Decided: B** (2026-12-24).

- A. The codes of the players who confirmed, as METHOD.md says.
- **B. Only which teams confirmed: `A`, `B`, or both.** Recommended. The engine checks only that a player on each team confirmed, so no rating changes. OPEN shows nobody which partner confirmed, and the file would not either. The gain is small: in singles, the team is the player.
- C. Leave confirmations out. Every self-reported match drops out of the replay.

B needs a small change to `open-eval`, which has to name one player of each team to the engine.

METHOD.md change: none for A. For B, the `confirmed_by` row in section 2 and the paragraph below the table that starts "`confirmed_by` is added".

### 7. Submitters: the player's code?

**Decided: A** (2026-12-24).

- **A. The submitting player's OPEN Code, else an `S-` code, as METHOD.md says.** Recommended, with the policy naming it.
- B. An `S-` code for everyone. This hides little: `submitter_team` gives the player away in singles, and often in doubles over a few matches.
- C. Leave out `submitter`, and keep `submitted_via` and `submitter_team`. Two things are lost: the private check for one submitter who sends far more than the rest, or invents matches, and the published summary of matches per submitter. The check of one-sided submission stays.

B and C need a change to `open-eval`. It requires a submitter, and it refuses a `submitter_team` that does not match the submitter's own code.

METHOD.md change: none for A. B and C change the `submitter` row and the paragraph that starts "User accounts and partner applications". C also changes the paragraph that starts "`event`, `club`, `submitter` and `submitter_team` are there" and section 13.

### 8. Where is the key for the `S-` codes kept?

**Decided: A** (2026-12-24).

The codes are a keyed hash of an account's or an application's id. Ids are small numbers, so whoever has the key can work out every id.

- **A. A new random key, used for nothing else, in the maintainer's password manager with one offline copy. It is given to the command for each run.** Recommended. The key is never in the database, a repository, the export folder, or production's settings.
- B. A secret in production's settings. The export runs on the maintainer's machine, so the key would be in two places for no gain.
- C. Made from an existing key, such as `FIELD_ENCRYPTION_KEYS`. When that key changes, every code changes.

If the key is lost, new exports get new `S-` codes, and only the check by submitter across exports breaks. The key should change only between cycles. An account and an application with the same id must not get the same code. METHOD.md change: none.

### 9. Players who have not accepted the policy version that describes this?

**Decided: A** (2026-12-24).

**Note, 2026-12-29:** the reset that option A names is withdrawn (#711), and Accounts stay. So the order of the steps no longer rules this out. The refusal still holds for Accounts that are not deleted: the export does not run while such a player or submitter in it has not accepted the version (`MIN_PRIVACY_VERSION`, and since question 21 `MIN_SCORE_PRIVACY_VERSION` for scoring). It cannot check a deleted Account, whose acceptance is gone. What to do about those matches is open, in condition 4 of the [runbook](../runbooks/evaluation-export.md#before-the-first-export-ever).

METHOD.md wants every counted match. ADR 0144 leaves these players' matches out of the volunteers' copies.

- **A. Order the steps so that it cannot happen, and have the export refuse to run if it does.** Recommended. OPEN will erase everything once before the pilot opens (#711). If the backend already asks for the new version by then, every later Account accepts it at signup. This needs no gap in the data.
- B. Leave out their matches, as ADR 0144 does. This also drops the match for the other players in it, and matches come and go as people accept.
- C. Include them anyway. Some players would be in the file without having been told.

With A, a policy version that later adds a field sets a new minimum, and the same question comes back. A deleted player's acceptance is gone, so it cannot be checked.

METHOD.md change: none for A or C. B changes section 2, "Which matches `matches.csv` holds".

### 10. Players who deleted their Account?

**Decided: A** (2026-12-24).

- **A. Keep their matches under the same OPEN Code, as METHOD.md says.** Recommended. The policy already says that matches, who played, and the OPEN Code stay in the Ledger, and that these matches can be used to improve the engine. It must stop saying that every copy gives them a new code. The cost: someone who noted the code before the deletion can still follow the player through a file.
- B. Keep the matches with one private code from the deletion on. An older file still links the two codes, and the method's rule that a code never changes has to go.
- C. A new code in every match, as in the volunteers' copies. The counts of earlier matches become wrong.
- D. Leave out their matches. This removes results that other players' ratings rest on.

METHOD.md change: none for A. B and C change the paragraph that starts "A player's code never changes". D changes "Which matches `matches.csv` holds".

### 11. Players a moderator removed for being under 13?

**Decided: B** (2026-12-24).

The policy promises an answer before their matches are used, so this needs a decision whatever else is chosen.

- A. Include their matches, as METHOD.md says. OPEN counts them, and the player's details are already gone.
- **B. Leave out every match they played in, from both files and all counts.** Recommended. The evaluation does not need a child's matches, and there should be few. The cost: the people they played with have fewer earlier matches in the file, some of their later matches may no longer be eligible, and the replay differs from OPEN's own ratings.

With B, a file made before the removal keeps the match until that file is deleted, because a lock cannot change. OPEN cannot recognise a child who deleted their own Account first. The policy text should say both.

METHOD.md change: none for A. For B, section 2, "Which matches `matches.csv` holds": "Every such match is in the file, whoever submitted it and whatever its format or match type" gets this exception, and "The file `withheld.csv`" gets the same one. Section 3 says that "every row is a match the backend counts", which stays true, but no longer the other way round. Section 14's list of reported deviations gets a new item: a window match left out after its export because of such a removal.

### 12. Players aged 13 to 17?

**Decided: A** (2026-12-24).

- **A. Include their matches like everyone else's, and say so.** Recommended. This is what the policy, the pilot notice, and ADR 0123 say about the volunteers' copies. Questions 4 and 5 take out the two most sensitive fields.
- B. Leave them out. That drops the matches of every adult they played with, and the export would have to read birth dates, which it otherwise never touches.

This is a new question and not settled by ADR 0123, because that decision was about a copy without OPEN Codes. METHOD.md change: none for A. B changes "Which matches `matches.csv` holds".

### 13. Can a player opt out?

**Decided: A** (2026-12-24).

The policy says: "You can't opt out yet. We plan to add a way to."

- **A. Not for now. The policy says that the evaluation uses every match that counts. Decide again when the opt-out is designed.** Recommended.
- B. The planned opt-out will cover the evaluation too. METHOD.md then needs a rule for matches that leave, and players with poor results could opt out and tilt the result.
- C. The evaluation never has an opt-out, and the policy says so plainly.

METHOD.md change: none for A or C.

### 14. Who may run the export?

**Decided: A** (2026-12-24).

- **A. Only the maintainer, today the interim steward, with a superuser Account and on their own machine.** Recommended. One person, no handover, and no agreement needed.
- B. The maintainer and one named deputy. A missed Monday becomes less likely, but a second person holds the files. A missed Monday is only a reported deviation (METHOD.md, section 14).
- C. A scheduled job on the server. Nobody has to be there on a Monday, but the files still have to reach the machine that runs `open-eval`, and production would hold them for a while.

With A, each run opens the database to the maintainer's address for a short time and closes it after ([data store access](../runbooks/data-store-access.md)). That is about once a week, so a database user that can only read, and add its Audit Event, would be safer than `open_app`. When the board is seated, control passes to it, and this answer should be looked at again.

METHOD.md change: none for A. B and C change "on the maintainer's machine" in section 2, "Privacy".

### 15. Where are the files kept?

**Decided: B** (2026-12-24).

METHOD.md says "outside this repository, on the maintainer's machine".

- A. One encrypted disk, and no other copy. If the disk fails during a cycle, the lock's files are gone and the cycle cannot be checked.
- **B. One encrypted disk and one encrypted backup that the maintainer holds offline. Both are deleted on the same date.** Recommended.
- C. Cloud storage. Another company holds the files, and the policy must name it.

These rules go with any answer. They follow the volunteer agreement in the [Engine Dataset runbook](../runbooks/engine-dataset.md):

- the folder is outside every repository and every synced folder, and only its owner can read it
- no file, row, or code goes into an issue, a pull request, a chat, an online tool, or an AI service. That includes a coding assistant working in the evaluation repository
- the command prints counts only, and never a code or the path
- a lost or leaked file is handled as a breach ([incident response](../security/incident-response.md))

METHOD.md change: none for A. For B, section 2, "Privacy", names the backup. C changes the same sentence.

### 16. How long are the files kept?

**Decided: B** (2026-12-24).

METHOD.md, section 14, keeps every export "while any rule of this method can still use it", and then it "may be deleted". It sets no last day, and `open-eval` never deletes an export. Each file holds the whole history, so about 50 full copies a year would pile up.

- A. As METHOD.md says. The policy could then give no time limit.
- **B. A fixed limit.** Recommended:
  - a weekly export that nothing else uses: deleted once the next Monday's count is recorded. "Nothing else" means it set no stopping date, was used for no lock and no fit for a plan, and reached no monitoring checkpoint
  - every other export, and everything made from it that holds codes: deleted 90 days after the report of the last cycle that used it is published
  - nothing is kept more than 18 months after it was exported, even if a rule could still use it
- C. 90 days for everything, as in the policy today. A window can last 12 months, so a cycle could lose the files its lock rests on.

Why 18 months: a file from a lock can be needed through a 12-month window, the wait of about 32 days, the scoring, and 90 days for checks, which is about 16 to 17 months.

Two things METHOD.md allows today would have to fit inside that limit:

- **A value fitted for a plan (section 9).** A plan may merge long before its cycle locks, so its export could be needed for more than two years. With B, such a plan has to be fitted again on a newer export before the lock, or its fit can no longer be reproduced after 18 months.
- **The check of an engine release against a scored window (section 9).** It has to be done within 90 days of the report.

METHOD.md change: A none. B changes the whole "Retention" paragraph in section 14, and in section 9 the sentences about keeping the export of a fit and about the engine-release check. `open-eval` needs a way to delete.

### 17. What does the Audit Event record?

**Decided: A** (2026-12-24).

- **A. One event for every export, the Monday ones included.** Recommended. The actor is the superuser who ran it. It holds a random export id, the purpose (count, lock, or score), the number of matches, the sha256 of the files, and the last possible day of deletion (see below). It never holds a code, the path, or anything about the `S-` key. As in ADR 0144, the event is stored before any data is written.
- B. Only for lock and scoring exports. Most copies would leave no trace.
- C. No event. Nobody could check later which copies were made.

**Which day the event holds.** The event is stored before the export, and Audit Events do not change. With answer 16 B, the day of deletion usually depends on what happens later: whether something else uses the export, and when a report is published. Only the 18-month limit is known at that moment. The project owner chose between three ways on 2026-12-24:

- **A. The event holds the last possible day, 18 months after the export. No second event is stored for the deletion.** Decided. It is always true, and the time limits of question 16 still apply, so most files go earlier.
- B. As A, and a second event records the deletion itself.
- C. The event holds no day of deletion.

In the same way, a Monday count can turn into a lock later. Because Audit Events do not change, the event keeps the purpose that the export was made for.

METHOD.md change: none.

### 18. Is the published table by club safe enough?

**Decided: B** (2026-12-24).

METHOD.md, section 10, publishes figures for each club with "at least 50 scored matches in the window", labelled Club 1, Club 2, and so on by number of matches. The limit counts matches, not people: eight regular players can play 50 matches. People who know the local scene may guess which club it is.

- A. Leave the rule as it is.
- **B. Also ask for at least 20 different players, for a club and for the two pooled groups ("other clubs" and "no club").** Recommended. Without the second part, a club with 60 matches and 8 players could be the only one in "other clubs", and its figures would be published there. METHOD.md already asks for 20 members in its other summaries, and community stats have the same floor (ADR 0153, CS10).
- C. Publish nothing by club.

METHOD.md change: none for A. B and C change section 10, from "Segment calibration by club is published only for clubs with" to the end of that point. C also takes "by club" out of the start of that point, and out of the reasons for the `club` column in section 2.

### 19. Does `withheld.csv` need match codes?

**Decided: B** (2026-12-24).

- A. Yes, as METHOD.md says: one row per match, with codes and dates.
- **B. No. The export writes only the number of these chains in the window by state, as it does for the other counts.** Recommended. The report uses only the numbers. A list of matches that were disputed or voided says something about the people in them, and nobody needs it by code to publish a count. The cost: a figure cannot be traced back to its matches from the file, only from the database.
- C. Rows with dates and states, but no codes. The rows then need a plain chain number, because METHOD.md counts chains and not matches.

B and C need a change to `open-eval`, which reads the file as it is defined today.

METHOD.md change: none for A. B and C change "The file `withheld.csv`" in section 2. B also changes "Dependency" in section 2, and "never appears in either export file" in section 13.

### 20. Is there a smallest number of players?

**Decided: A** (2026-12-24).

The volunteers' command refuses to make a copy with fewer than 50 players. METHOD.md has no such limit.

- **A. No limit.** Recommended. The limit protects a copy that someone else gets, and here nobody else gets one. METHOD.md publishes totals only.
- B. No export below 50 players. Cycle 1 locks later.
- C. Export at any size, but publish a cycle's report only when its scored matches have at least 50 different players. A cycle that ends after 12 months with few matches might never be reported.

METHOD.md change: none for A. B adds a condition to section 8, "Order of lock, wait and score", and C to sections 8 and 14.

### 21. Do the files hold the players' own estimated ratings?

**Decided: A** (2026-12-31, on #862).

Signup asks for an optional estimate of the player's own rating, from 2.00 to 8.00 ([ADR 0150](../adr/0150-no-external-ratings.md)). It is kept only to compare it with the scores of real matches. [METHOD.md](https://github.com/openpickleball/evaluation/blob/7eb60ccdf344b71e9c7e44b9896ce4a122553846/METHOD.md), section 2, defines a second file for that, `estimates.csv`: the OPEN Code and the estimate of each player in that export's `matches.csv` who gave one and has not removed it. This question was not one of the first 20, because the estimate did not exist yet.

- **A. Yes, in scoring exports only, once Privacy Policy version 32 or later names it and is accepted.** Recommended. Weekly counts and locks do not need it, so they stay at version 29. Nobody else gets the files, and only totals are published.
- B. Yes, but with the policy text in a later version than 32.
- C. No. The cycle report then has no comparison, and signup should stop asking, because nothing else uses the estimate.

What A includes:

- Players aged 13 to 17 are in it, as their matches are (question 12).
- The time when the estimate was given is not in it.
- A player who removes the estimate, or deletes their Account, is in no later file. A file made before keeps it until its own day of deletion (question 16).
- The Audit Event also holds the sha256 of the file. The hash of a file with no estimate is always the same, so it tells that there was none. While very few players in an export gave an estimate, someone who can read the audit log and knows who they are could test guesses against that hash. The Audit Event never holds the estimates or their number.

METHOD.md change: none. It defines the file already.

## Suggested Privacy Policy text

This fits the first 20 answers. The words for question 21 are in version 32 of the policy (openpickleball/frontend#986). The text below is a draft for openpickleball/frontend, and is not published anywhere.

A new part at the end of "Improving the rating engine":

> **Checking how well ratings predict matches**
>
> OPEN also tests its ratings on real matches and publishes the results as totals and averages. For this, the person who runs OPEN keeps private files of match results. These files are different from the volunteers' copies above: they hold OPEN Codes and real dates, so they can be linked to you.
>
> - **What they hold:** every match that counts, with its code, its date and its order on that day, whether it was singles or doubles, the kind of match, how it was scored (side-out or rally, the points to win, the margin, any score cap and the number of games), the event and club, who played on which team, the scores, which teams confirmed it, and who or which app submitted it. They also hold the number of matches that do not count, and why.
> - **Notes made from them:** private lists for checking the results, such as which players' ratings would change most and how many matches each player or app sent in. They follow the same rules as the files.
> - **What they leave out:** names, email addresses, birth months and years, gender divisions, cities, places and times of day.
> - **Who has them:** only the person who runs OPEN, on an encrypted disk with one encrypted backup. They are never shared or published.
> - **Players aged 13 to 17:** their matches are included, like everyone else's.
> - **Deleted accounts:** their matches stay in the files under the same OPEN Code.
> - **Players removed for being under 13:** their matches are left out of every file made after the removal. If someone deleted their own account first, we can't tell.
> - **How long:** a file made only for the weekly count is deleted after the next one. The others are deleted 90 days after the results they were used for are published, and none is kept longer than 18 months, the backup included. If you delete your account, files made before that stay until their own date.
> - **What we publish:** totals and averages only, never a name or a code, and nothing about a single player.
> - **You can't opt out yet.**

Changes to the text that is there:

- "Volunteers will do this work, from copies of match results with the names taken out." becomes "Volunteers will do part of this work, from copies of match results with the names taken out." The items that follow need a lead-in such as "The volunteers' copies:", so that the 90 days, the random codes, and the list of what is left out are read as theirs only.
- "Players removed for being under 13: we haven't decided yet whether their matches will be included. We will update this policy before they are." stays for the volunteers' copies. The matching sentence in "Ages" ("we haven't decided yet whether their matches will be used to improve the rating engine") has to say that it means the volunteers' copies.
- "No copy has been made yet." must be about the volunteers' copies only.
- "Deleting your account", under "What stays": add that files already made for testing the ratings are kept until their own date.

## Suggested METHOD.md text

This also fits the answers. Nothing in `openpickleball/evaluation` has been changed.

| Question | Where | Now | Suggested |
| --- | --- | --- | --- |
| 4 | Section 2, `played_at` row | The time of play with its UTC offset | What it holds: "Not used. The export leaves it empty, so that no time of play leaves the backend". Allowed: "Empty" |
| 4 | Section 2, `sequence` row | "The order within a day given at submission", from "`Match.sequence`" | What it holds: "The match's place in its day". From the backend: "Counted from 0 over the day's counted matches, in the engine's order of play" |
| 4 | Section 2 | The paragraph that starts "`played_at` carries its UTC offset" | "`sequence` can change between exports when another match of the day is confirmed late or voided, so exports are compared by `match_id`." |
| 5 | Section 2, `rating_format` row | The five formats, from `Match.rating_format` | Allowed: "`singles`, `doubles`". From the backend: "`Match.format`. The doubles categories are left out, because they show gender divisions" |
| 5 | Section 3 | "it is doubles (`rating_format` is `doubles` or one of the doubles categories) with side-out scoring" | "it is doubles with side-out scoring" |
| 5 | Sections 3, 6, and 11 | The sentence in section 3 that starts "A category match", the clause "a category match also updates the players' overall doubles ratings" and "OPEN rates five" in section 6, and "with category matches feeding overall doubles" in section 11 | Removed. Section 6 then says: "each baseline keeps one rating per player for singles and one for doubles, as the engine does on this file". The clause "and a baseline that pooled them would be judged on a different question from the engine" goes with "OPEN rates five" |
| Game rules | Section 2, `win_by` and `cap` rows | `2` only, and empty only, each "The backend's game rule" | `win_by`: `1` or `2`, from `Match.win_by`. `cap`: a whole number or empty (no cap), from `Match.score_cap` |
| 6 | Section 2, `confirmed_by` row | Player codes | A column `confirmed_teams`. What it holds: "The teams with a player who confirmed". Allowed: "`A`, `B`, `A;B`, or empty" |
| 6 | Section 2 | The paragraph that starts "`confirmed_by` is added" | The same, with `confirmed_teams` as the column's name |
| 11 | Section 2, "Which matches" | "Every such match is in the file, whoever submitted it and whatever its format or match type." | Add: "The one exception is a match with a player whom a moderator removed for being under 13. It is left out of every file and count." |
| 11 | Section 14, "Reported deviations" | No such item | Add: "a window match left out after its export because a player in it was removed for being under 13" |
| 15 | Section 2, "Privacy" | "The data stay outside this repository, on the maintainer's machine." | Add: "The maintainer also holds one encrypted backup offline." |
| 16 | Section 14, "Retention" | "After that it may be deleted." and the sentence after it | "After that it must be deleted, with everything made from it that holds a code: a weekly export that nothing else uses once the next count is recorded, and any other 90 days after the report of the last cycle that used it. None is kept more than 18 months after the export, even if a rule could still use it." |
| 16 | Section 9, "Which rule a candidate uses" | "That export is kept under the retention rule of section 14, so the fit can be reproduced." | Add: "If the export would pass 18 months before the cycle's report, the value is fitted again on a newer export before the lock." |
| 16 | Section 9, the check of an engine release against the scored window | No deadline | Add: "The check is made within 90 days of the report, while the export is still held. A release that comes later is tested as a normal candidate in a later cycle." |
| 18 | Section 10 | "Segment calibration by club is published only for clubs with at least 50 scored matches in the window." | "Segment calibration by club is published only for clubs with at least 50 scored matches and at least 20 different players in the window." "Smaller clubs are pooled" becomes "All other clubs are pooled", and "a pooled segment with fewer than 50 matches" becomes "a pooled segment with fewer than 50 matches or fewer than 20 different players" |
| 19 | Section 2, "The file `withheld.csv`" and "Dependency" | One private row per match | In place of the text on the file: "The export writes the number of withheld chains in the window by state at export. These are counts only, with no rows and no identifiers." The heading becomes "The chain counts", the list of states stays, and "Dependency" no longer names `withheld.csv` |
| 19 | Section 13, "One-sided submission" | "never appears in either export file" | "never appears in the export file" |

## Suggested pilot notice text

This fits the answers too. It rests on questions 3, 4, 10, 12, and 14.

In "How matches are used", "Volunteers approved by OPEN do that work on copies" becomes "Volunteers approved by OPEN do part of that work, on copies". Then add a new paragraph at the end of the section, so that "These copies include matches of players aged 13 to 17" still means the volunteers' copies:

> The person who runs OPEN also keeps private files of match results to check how well the ratings predict matches. Those files hold OPEN Codes, events, clubs, and real dates. They include matches of players aged 13 to 17 and of players who have deleted their accounts. They are not shared or published. Only totals and averages are.

## Differences found

- **Issue #789 and METHOD.md.** The issue says that the scoring export at 12:00 UTC "also feeds the Monday counts, which run before 10:00 UTC". In METHOD.md, sections 2 and 8, these are separate runs at their own times. METHOD.md is the source.
- **METHOD.md and the backend.** METHOD.md says that a player-submitted match is confirmed once a player on each team confirms it. There is one more way: when a member of an event's organizer sends exactly the same match, the backend confirms the player's pending report ("Matches" rules, duplicate detection). Such a match can be in `counted()` without a confirmation from each team. The engine then does not rate it, but the rule of 5 earlier matches would count it.
- **Game rules, METHOD.md and the backend.** METHOD.md allows only `2` for `win_by` and only an empty `cap`, and calls both "the backend's game rule". The backend stores both for each match, and a submitter can send win by 1 or a score cap (#564, `docs/partners/match-payload.md`). `open-eval` refuses a file with such a row, but only when it reads the whole row, as `open-eval validate` does. `count` and `lock` skip both columns and assume win by 2 and no cap. So a cycle could be locked with such a match in its history, and the problem would come up only later, when METHOD.md allows no change to a locked cycle without marking its result as evidence only. Writing `2` and empty instead would be false. The owner decided on 2026-12-24 that METHOD.md will allow the real values, and that only formats the engine can predict are scored (openpickleball/evaluation#9, openpickleball/evaluation#31). So the export writes the values the backend stores.
- **METHOD.md's retention rule does not name the private notes** made from an export (the largest rating changes, the matches per submitter, the monitoring output). They can hold codes too (question 16).

## What was checked

- The Privacy Policy, the Terms, and METHOD.md were read on 2026-12-23, and the quotes here come from those versions.
- 600 made-up doubles matches in all four doubles formats were run once through `openpickleball-engine` 1.0.0 with the parameter set `v1`. Each change below gave exactly the same overall doubles rating for every player:
  - no time of play, and the place in the day's order in `sequence` (question 4)
  - `doubles` in place of the categories (question 5)
  - one confirming player per team in place of all of them (question 6)
- The first run had no singles. Five more, each with 500 made-up singles and doubles matches and many repeats, gave the same singles and overall doubles ratings for each of the three changes.
- In the first run, leaving out all confirmations dropped every self-reported match.
- No export was run, and no real data was read.

These were single passes in order of play, without the weekly replays that METHOD.md uses. The evaluation should repeat the check with its own code before METHOD.md changes.

## Before the export can run

In this order, except that the pilot notice can be corrected now. The questions its text rests on (3, 4, 10, 12, and 14) are answered. No export may run yet: the [runbook](../runbooks/evaluation-export.md#before-the-first-export-ever) lists what is still open.

1. Done on 2026-12-24: the owner answered the questions, and [ADR 0157](../adr/0157-evaluation-export.md) records the answers. It amends ADR 0009 with this purpose.
2. Done on 2026-12-26: METHOD.md and `open-eval` changed where an answer needs it, and to allow the real game rules (openpickleball/evaluation#31).
3. The Privacy Policy and the pilot notice are published, and the backend asks for that policy version. Version 29 of the policy, published on 2026-12-24, is the first with the new section.
4. Done ahead of steps 2 and 3: the export is built, with tests on made-up data ([runbook](../runbooks/evaluation-export.md)). `MIN_PRIVACY_VERSION` (`apps/ratings/evaluation_export.py`) is 29, so it refuses to run when a player or a submitter in the export who still has an Account has not accepted version 29 or a later one. For scoring, `MIN_SCORE_PRIVACY_VERSION` asks for version 32 or a later one (question 21). It does not check every step.
5. The pilot opens. (Changed on 2026-12-29: this step also had a reset of OPEN, which is withdrawn, #711.)
6. The first Monday export runs, and cycle 1 can lock.
