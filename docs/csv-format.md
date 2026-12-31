# CSV results format

This page describes the CSV file an organizer uploads to send match results to OPEN. It is for organizers and for the people who maintain the upload (#71).

OPEN reads the 22 column layout that a standard external rating system's export uses. An organizer can upload the same file to both systems, with no edits, as long as the player ID columns hold OPEN player IDs. OPEN adds two optional columns at the end, `matchNumber` and `playedAt`. Leave them out of a file for another system.

A template with made-up players is in [`csv-results-template.csv`](csv-results-template.csv).

## One submission schema, one set of rules

The CSV is an input layout for OPEN's one match submission schema (#80). It is not a second format. Each row becomes one match submission, and each row goes through the same validation as an API submission (`validate_match`). The column-to-field table below gives the field each column fills. The field names are `validate_match`'s and `record_match`'s argument names. `format`, `scoring_type`, `played_on`, `team_a`, `team_b`, and `games` are also the field names of the first-party `POST /api/v1/matches/` body (`MatchSubmitIn`). `event_label` and `played_at` are `record_match` arguments only, like the upload's `event`, `location`, and the row's `sequence`.

A CSV file always belongs to an Event. A match with no Event goes through the partner API only.

The partner payload for the same fields, with every field and its rules, is `docs/partners/match-payload.md` (the open submission format, version 1).

`apps/matches/csv_format.py` reads the file (`parse_results_csv`). The upload (#71) then looks up the players and records each match.

## The columns

Every file has a header row and then one row per match. The columns come in this order.

| # | Column | Field | Required | What to enter |
| --- | --- | --- | --- | --- |
| 1 | `matchType` | `format` | Yes | `S` for singles or `D` for doubles. |
| 2 | `scoreType` | `scoring_type` | Yes | `SIDEOUT` or `RALLY`. |
| 3 | `event` | `event_label` | No | A short label, such as a round or a bracket name. At most 200 characters. |
| 4 | `date` | `played_on` | Yes | The date played, as `YYYY-MM-DD`. |
| 5 | `playerA1` | none (a name check, see below) | No | Team A's first player's name. |
| 6 | `playerA1Id` | `team_a` | Yes | Team A's first player's OPEN player ID. |
| 7 | `playerA2` | none (a name check) | No | Team A's second player's name. Empty in singles (see Singles below). |
| 8 | `playerA2Id` | `team_a` | Doubles | Team A's second player's OPEN player ID. Empty in singles. |
| 9 | `playerB1` | none (a name check) | No | Team B's first player's name. |
| 10 | `playerB1Id` | `team_b` | Yes | Team B's first player's OPEN player ID. |
| 11 | `playerB2` | none (a name check) | No | Team B's second player's name. Empty in singles. |
| 12 | `playerB2Id` | `team_b` | Doubles | Team B's second player's OPEN player ID. Empty in singles. |
| 13, 14 | `teamAGame1`, `teamBGame1` | `games[0]` | Yes | Game 1's points for Team A and Team B. |
| 15, 16 | `teamAGame2`, `teamBGame2` | `games[1]` | No | Game 2. |
| 17, 18 | `teamAGame3`, `teamBGame3` | `games[2]` | No | Game 3. |
| 19, 20 | `teamAGame4`, `teamBGame4` | `games[3]` | No | Game 4. |
| 21, 22 | `teamAGame5`, `teamBGame5` | `games[4]` | No | Game 5. |
| 23 | `matchNumber` | `match_number` | No | Your own number for the match, from 1 to 999999. The whole column may be left out (see "Two matches on one day"). |
| 24 | `playedAt` | `played_at` | No | The time the match started, with the UTC offset of the place, such as `2026-04-11T18:30-05:00`. The whole column may be left out (see "Start times"). |

`matchType` and `scoreType` are compared without regard to case or spaces around them, and must use only ASCII characters.

`matchType` is the match's format (singles or doubles). It is not OPEN's Match Type (tournament, league, and so on). The Event chosen at upload sets the Match Type.

## The header

- The header must be the first row that is not blank, with the 22 columns in the order above, and `matchNumber` and `playedAt` after them if you use them. Blank rows before it are skipped.
- A file has 22 columns, 23 with `matchNumber`, or 24 with `matchNumber` and `playedAt`. To use only `playedAt`, keep the `matchNumber` column and leave its cells empty.
- Header names are compared without regard to case or spaces around them. They must use only ASCII characters.
- Each player ID column header may have any letters, digits, or underscores between the slot and `Id`. For example `playerA1Id`, `playerA1ExternalId`, and `playerA1RatingId` are all accepted in column 6. So the header from another system's export works unchanged.
- Empty cells after the last header column are ignored.
- A header that does not match is refused with `bad_header`. The message names the column number and the expected column, never the text in the file.

## Player IDs and names

- Each player ID column holds an OPEN player ID, such as `P-Z06Z-RMX0`. Case, spaces, and hyphens do not matter, and the `P-` prefix may be left out.
- Mapping another system's player IDs to OPEN players is not supported yet (decision F13 in #1).
- A player ID that is not a valid OPEN player ID fails the row with `unknown_player`. The upload (#71) also fails a row whose ID is valid but belongs to no player, or to a player whose account is closed, with the same code. The report names the row and the ID column (such as `playerB1Id`). It never repeats the ID itself.
- A name with no player ID fails the row with `missing_player_id`.
- Names never find or create a player. They are only a check. When a name does not match the player's display name, the upload's report shows a warning and the row still counts (#71).
- In singles, fill the first player of each team and leave the second empty (both the name and the ID). A team whose only player is in the second slot is also accepted.

## Dates

- Enter the date played as `YYYY-MM-DD`, such as `2026-04-11`. Other forms, such as `04/11/2026` or `20260411`, fail with `invalid_date`.
- A date in the future fails with `future_date`.
- The upload also fails a row played more than 30 days before the day the file was uploaded, by the UTC date, with `too_old` (#594, ADR 0133). It is the day of the upload that counts, not the day the file is processed. The Event's dates do not change this limit, so upload a long Event's results as it goes. The dates on this page and in the template are examples: use the dates your matches were played.
- The upload (#71) also fails a row dated before its Event's start date or after its end date with `outside_event_dates`.

## Start times

The `playedAt` column is optional, and so is each cell in it. An empty cell means no start time.

- Enter the local time where the match was played, then the UTC offset of that place on that day, such as `2026-04-11T18:30-05:00`. You may add seconds.
- Never enter a time in UTC. A time with no offset, or one that ends in `Z` or `-00:00`, fails with `utc_offset_required`. OPEN reads `+00:00` as the offset of the place, so use it only where that is true.
- The date in `playedAt` must be the row's `date`. Another date fails with `played_at_not_on_played_on`. Any other form fails with `invalid_played_at`. A spreadsheet may change how a time looks, so check the file before you upload it.
- **Fill it in for all of a day's matches, or for none.** Within one day, OPEN plays the matches with no start time first, in the order of the rows, then the matches with a start time, from the earliest to the latest. So a day with only some times can be in the wrong order, and the order can change ratings. If you do not know the times, put the rows of a day in the order the matches were played.
- A start time does not tell two matches apart. Use `matchNumber` for that. A row that is a `duplicate` does not add its time to the match OPEN already has.

## Scores

- Each score is a whole number made of the digits 0 to 9, such as `11` or `9`, with at most 9 digits. A longer one fails with `invalid_score`. No plus signs, decimals, spaces inside, or other characters: these fail with `invalid_score`, as does `-0`. A minus sign before another number is read, and the row then fails with `negative_score`.
- Enter games in order from game 1. Leave the cells of games not played empty. Empty cells at the end of a row may also be left out entirely.
- Both teams' cells of a played game must be filled.
- A game is won at the game target by the win-by margin or more, or past the target by exactly the margin (for example 11-9, 11-4, or 13-11 with a target of 11 and win by 2). With a score cap, a game that reaches the cap ends there, won by 1 up to the margin (for example 15-14 or 15-13 with a target of 11 and a cap of 15). A score above the cap fails with `above_score_cap`, and a capped game the loser could not have reached (such as 15-12) fails with `capped_score_unreachable`.
- With win by 1, a game past the target ends when one team leads by 1 (for example 11-10 or 12-11 with a target of 11). 13-11 fails with `played_past_target`.

## Two matches on one day

The same two teams may play more than once on one day, such as a pool match and a medal match.

- **Different scores.** List both in one file. Both count, with or without numbers.
- **The same scores.** Give each match its own `matchNumber`. Without numbers, OPEN reads the second row as the first one sent twice, and reports it as `duplicate`.
- **A number belongs to one match.** It must be different for each match of the same two teams on the same day. It is simplest to number every row of the Event once, 1, 2, 3, and to keep those numbers.
- **Uploading again is safe.** The same file adds nothing. If you first upload without numbers and then with them, OPEN pairs the rows with the matches it has and adds only what is missing. The same goes when numbers change places among rows with the same scores. A row that takes a number you already used for other scores is a `duplicate` with the code `match_number_used`, and it is not added. After you change a match on OPEN, change the file too (see below).
- **List every match.** A row with a new number for scores that are already recorded is a `duplicate` when the file does not list the other match too. Upload a file that lists both.
- **A wrong score.** Correct the match on OPEN. A row with a used number and other scores is a `duplicate` with the code `match_number_used`. A row with no number and other scores, in a later file that does not list the first match, is recorded and held as a possible duplicate. A row with a new number and the right score is another match, and both can count: never do that to fix a score.
- **The form of the number.** Digits 0 to 9 only. Leading zeros are dropped. Anything else, such as `1.0`, fails with `invalid_match_number`.
- **Disputed matches.** While a match is disputed, listing it does not tell another row apart from it, whoever sent the disputed match and whatever the numbers. A row with other scores is recorded and held with it. A row with the same scores is a `duplicate`. The hold ends when each side vouches or after the hold period. The end of the dispute does not end it. A score that a dispute took away, also by a later correction, does not come back by uploading it again: the row is held with the other matches of that day, or is a `duplicate` when one has its scores.

A player's own report of one of your matches does not stop yours from counting while the other team has not confirmed the report. Two exceptions: during the Organizer's trial, and when you play in the match yourself, a report with the same scores makes the row a `duplicate`.

Check these before you upload. OPEN cannot see them:

- **One match in two rows with different scores.** Two scorekeepers may each have written it down, or the old row was left beside the corrected one. Both rows count, and nothing warns you. Keep one row per match. A player can dispute the wrong one. This is new since rows of one file no longer hold each other.
- **One match in two rows with the same scores and two numbers.** Both rows count. Number matches, not copies of a row. This is new with match numbers.
- **A wrong score that somebody else sent.** Do not list it beside the right one: then both count. This is new for the same reason.
- **A file you upload again after a change on OPEN.** Change the file first:
  - You corrected a score. Without numbers, the old score is recorded again, and both matches are held, as before. With its number, the row is a `duplicate`.
  - You corrected a date or a player. The row is recorded again as it was, with or without a number, and both count, as before.
  - You voided a match. The row is recorded again and counts, as before. Take it out of the file. If you voided the whole file, see "Voiding a file".

## Checking a file first

You can check a file before you upload it (`POST /api/v1/organizer/events/{code}/results-files/preview`, #760, ADR 0155). Send the same file with the same options. The answer is the report the upload would give now, with the same results, codes, messages, and warnings (see "The report"). OPEN records no match and does not keep the file. To record the matches, upload the file.

- `recorded` means the row would be recorded. It names no match, because there is none yet. A `duplicate` of a match that an earlier row of the file would add names none either.
- `error` is the code of a file that would fail as a whole, such as `too_many_rows`. Then there are no rows.
- The check does not reserve anything. A match, a player, or the Event can change before you upload. The upload's own report is the one that counts.
- The same people may use it, with the same recent two-factor step, size limit, and last day (see "Who may upload, and until when").

## Values set once per upload

The file does not carry these. The upload (#71) sets them for the whole file.

- **Event.** The organizer picks the Event for the upload. The Event sets the Match Type. The `event` column is stored only as the event label.
- **Location.** Optional, a place's name such as a court or park.
- **Game target.** 11, 15, or 21 points. The default is 11.
- **Win by.** 1 or 2 points. The default is 2 (#564).
- **Score cap.** Optional, a score above the game target where a game ends whatever the margin, such as 15 for games to 11. The default is no cap.

## Values OPEN works out

- **Best of.** OPEN infers best of 1, 3, or 5 from the games, with the same rule as an API submission: the smallest best of whose winning number of games the last game reaches, with no game after it. For example 11-5 is best of 1, 11-5, 9-11, 11-6 is best of 3, and 11-5, 11-5, 11-5 is best of 5. A row whose games decide no best of 1, 3, or 5 fails with `cannot_infer`.
- **Order of play.** Each row's position among the match rows is stored as the match's `sequence`. It sets the order of a day's matches that have no start time, or the same one. A start time comes before it (see "Start times"). Blank rows are skipped and take no number. A row that fails still takes its number, so the numbers do not depend on which rows pass.

## Players 13 or older

Every player in the file must be 13 or older (ADR 0009, #114). The file has no age column, and the upload does not ask the organizer to confirm ages (#565). Every row needs an OPEN player ID for each player, and only a player 13 or older can have one. A row with a missing or unknown player ID, or the ID of a player whose account is closed, fails (see Player IDs and names).

## Who may upload, and until when

The upload is for a member of the Event's verified Organizer. It is refused with 409 `change_window_closed` when the Event's stored end date is more than 30 days before today, by the UTC date (#585, ADR 0126), during the Organizer's trial too, and nothing is stored. A member sets the Event's dates and can change them while no match names the Event, so the window is firm only for an Event that already has matches. Each row also has its own limit, which no Event date changes: 30 days from the date played (see Dates). The window is checked when the file is uploaded, not again while it is processed: a file uploaded on the last day can still record rows for a little over 3 days (`PENDING_EXPIRY`, until the sweep expires it) when its processing is retried. A member may upload matches they played in: a row with the uploader's own player is recorded like any other row.

The upload also needs a recent two-factor step (#232): when the organizer's last one is more than a few minutes old, the upload is refused with 403 `reauthentication_required`, before the Event is looked up. The organizer confirms their two-factor method again and uploads the file again.

## File rules

- Save the file as UTF-8, with or without a byte order mark. Other encodings are refused with `not_utf8`.
- Use standard CSV quoting. A name with a comma or a quote goes in double quotes, such as `"O'Nealy, Morgan"`. Apostrophes need no quoting.
- Line endings may be CRLF (Windows) or LF. A trailing newline is optional.
- Blank rows are skipped.
- A file that is not valid CSV is refused with `malformed`: a quote that is never closed, a character right after a closing quote (such as `"Morgan"x`), or a NUL byte. A quote inside a cell that does not start with a quote (such as `Mo"rgan`) is read as part of the cell.
- A file with a header and no match rows is refused with `no_rows`.
- A file is at most 1 MiB (1,048,576 bytes) and at most 1000 match rows. A larger file is refused when it is sent. A file with more rows fails as a whole with `too_many_rows`, and no row is recorded.

## The report

The parser returns one result per match row, in file order. A row that passes has its normalized values. A row that fails has its issues, each with the columns it concerns (canonical names such as `playerB1Id`), a code, and a message. One bad row never stops the rows after it.

A failed row reports every cell issue and the match rule issues that can still be checked. Two limits apply:

- Only the games before the first bad game are checked against the match rules. Issues on later games, and whether the games decide the match, are not reported. For example, games `abc`-5 then 11-11 report only game 1's `invalid_score`, and the tie in game 2 shows up only after game 1 is fixed.
- When `matchType` is bad, the team size check does not run. For example, `matchType` `X` with one player on Team A reports only `invalid_choice`.

Each result names its row by its CSV record number. Records count from the start of the file, blank ones included, so when the header is the first record it is row 1, and the row numbers match a spreadsheet's for an ordinary file. A quoted name or event that spans more than one line is one record, so the rows after it are numbered one less per extra line.

Messages are fixed text. They name columns, game numbers, and allowed values, and never repeat what the file holds. The upload (#71) adds its own per-row results (player lookups, name warnings, duplicates) to the report. Only the good rows are recorded: there is no all-or-nothing mode yet (ADR 0036).

The upload's report gives each row one result:

- `recorded`, with the new match's OPEN Code. A `name_mismatch` warning on a name column means the name differs from the player's display name. A `possible_duplicate` warning means the match is held from counting until it is vouched for, because another match has the same two teams and date with other scores, and the file does not list that match too.
- `duplicate`, when the same match is already recorded, or waits for confirmation. The report gives its OPEN Code when you may know it. The upload never confirms a waiting match. A match that only a player reported does not make a row a duplicate while it is not confirmed, or while a match you uploaded already stands for it, except during the Organizer's trial, or when you play in it. When the row may be a second match with the same scores, the message says how to use `matchNumber`. The code is `match_number_used` when the number belongs to a match with other scores. A row that is too old by the day of the upload is `failed` with `too_old` instead, even when the match is already recorded.
- `failed`, with each reason. Besides the codes below, `forbidden` means you may not submit for this Event, and `voided` means the row's match was voided.

During an Organizer's trial (ADR 0064), the matches an upload records wait for a player on each team to confirm them, or for a moderator's release, before they count. Each player gets one email asking them to confirm.

An upload of more than 100 match rows (by default, `UNUSUAL_SUBMISSION_BATCH_SIZE`), counting every row, failed ones included, has each of its matches flagged as an unusual submission. So are an Organizer's first matches after it is verified and a submitter's matches past a daily number (ADR 0049), and a match that takes one of its players past a daily number of matches on its date (`UNUSUAL_SUBMISSION_PLAYER_DAILY_MATCHES`, 30 by default, ADR 0052). These flags are signals only: they do not stop a match counting, and the report does not show them.

A whole file can also fail: `too_many_rows`, the file errors above, `expired` when it could not be processed within three days, or `voided` when the organizer or a moderator voided the upload while it was still being processed, or a moderator voided the uploader's matches then. The rows processed before it stopped stay in the report as they were then: after a void, a row can still read `recorded` though its match is voided.

Every member who may manage the Event's matches can list its results files, also after the upload closes, newest first, with each file's status and counts (`GET /api/v1/organizer/events/{code}/results-files`, #762). The list says whether you can read each report: only the member who uploaded the file can. It never says who that was.

To see the matches a file recorded, as they are now, list the Event's matches with `results_file` set to the file's OPEN Code (`GET /api/v1/organizer/events/{code}/matches`). They come in the order of the file, with the file's `event` column as `event_label`. A match that was corrected later shows as voided. The match that replaced it is not part of the file, and neither is one recorded when a disputed void was restored. A row that was a duplicate, or that failed for any reason but `voided`, adds no match there.

## Voiding a file

When you uploaded the wrong file, you can void all its matches at once (`POST /api/v1/organizer/results-files/{code}/void`, #761, ADR 0154). Any member who may manage the Event's matches can do it, not only the member who uploaded the file. It needs a reason and a recent two-factor step, and works until 30 days after the Event's end date (UTC). Nothing is deleted: a voided match stays on OPEN and no longer counts.

1. Void the file. If OPEN is still reading it, it stops first and records no more rows.
2. Wait until the void has finished (`GET` on the same path shows `status`, `total`, and the counts). It runs in the background. Until it has finished, a row of your new file can still be a duplicate of an old match.
3. Upload the right file.

Check these first:

- **Matches played more than 30 days ago.** They can be voided, but a new upload refuses them with `too_old`, so you cannot get them back this way. Correct those matches instead of voiding the file. During your organizer's trial, and for a match recorded in it, you cannot correct a match.
- **Refused matches.** A match you may not void stays as it is and is counted as `refused`. That is a match you played in that is disputed, or whose dispute was settled: another member can void it. During your organizer's trial, and for a match recorded in it, only a match still waiting for confirmation is voided. One that players confirmed or disputed stays. If you lose your access, or the 30 days end, while the void runs, the rest is refused too.
- **Corrected matches.** A match you corrected before is voided already, and the match that replaced it keeps counting. `corrected_matches` lists the OPEN Codes of those that still stand. Void each one by hand if it is wrong too.

When the void has finished, each player gets one email for all their matches in the file. A player can dispute the void of a match for 30 days, unless the void settled a dispute. If a void stops partway, it goes on by itself. You can void a file again, for example after another member's void refused some matches: a match already voided is only counted.

## Common errors

Each example starts from a valid doubles row and changes one thing.

| Problem | Example | Code | Columns |
| --- | --- | --- | --- |
| Unknown `scoreType` | `scoreType` is `TIMED` | `invalid_choice` | `scoreType` |
| Unknown `matchType` | `matchType` is `X` | `invalid_choice` | `matchType` |
| Match not decided | Games 11-5 and 9-11 only | `cannot_infer` | the game columns |
| Game after the match was decided | Games 11-5, 11-5, then 5-11 | `cannot_infer` | the game columns |
| Unknown player ID | `playerB1Id` holds an ID that is not an OPEN player ID | `unknown_player` | `playerB1Id` |
| Name without an ID | `playerA2` has a name, `playerA2Id` is empty | `missing_player_id` | `playerA2Id` |
| Same player twice on a team | `playerA1Id` and `playerA2Id` hold the same ID | `duplicate_player` | `playerA1Id`, `playerA2Id` |
| Same player on both teams | `playerA1Id` and `playerB1Id` hold the same ID | `player_on_both_teams` | `playerB1Id`, `playerB2Id` |
| Invalid score | A score of `abc`, `+9`, or `9.5` | `invalid_score` | that game's two columns |
| Negative score | A score of `-3` | `negative_score` | that game's two columns |
| Tied game | 11-11 | `tie` | that game's two columns |
| Winner short of the target | 9-7 with a target of 11 | `target_not_reached` | that game's two columns |
| Game played past the target by more than 2 | 15-10 with a target of 11 | `played_past_target` | that game's two columns |
| Only one score in a game | `teamAGame3` filled, `teamBGame3` empty | `incomplete_game` | that game's two columns |
| A game skipped | Game 2 empty, game 3 filled | `missing_game` | game 2's columns |
| No games | Every score cell empty | `no_games` | the game columns |
| Future date | A date after today | `future_date` | `date` |
| Date too old | A date more than 30 days before the upload | `too_old` | `date` |
| Date outside the Event | A date after the Event's last day | `outside_event_dates` | `date` |
| Wrong date form | `2026/04/11` or `2026-02-30` | `invalid_date` | `date` |
| Wrong team size for `matchType` | `D` with one player a side, or `S` with two | `team_size` | the ID columns of that team that hold a player (both of the team's ID columns when it has none) |
| Event label too long | More than 200 characters | `too_long` | `event` |
| Bad match number | `matchNumber` is `1.0`, `0`, or `A` | `invalid_match_number` | `matchNumber` |
| Start time in the wrong form | `playedAt` is `6:30 pm` or `2026-04-11 18:30` | `invalid_played_at` | `playedAt` |
| Start time with no offset | `playedAt` is `2026-04-11T18:30` or `2026-04-11T23:30Z` | `utc_offset_required` | `playedAt` |
| Start time on another date | `date` is `2026-04-11`, `playedAt` is `2026-04-12T18:30-05:00` | `played_at_not_on_played_on` | `playedAt` |
| Match number used twice | The same `matchNumber` for two matches of the same teams and date, with different scores | `match_number_used` (the row is a `duplicate`) | `matchNumber` |
| Cells past the last column | A note in a column with no header | `extra_columns` | none (the whole row) |

## How the upload works (#71)

The upload is `apps/matches/results_files.py` (ADR 0036). It does what this section asks, records each row as one match of the upload's Submission Batch, and reports an exact duplicate of an existing match as `duplicate`, except beside a player's unconfirmed report: an upload never confirms a pending match. `apps/matches/repeats.py` decides it (ADR 0148).

- Read files only through `apps.matches.csv_format.parse_results_csv(data, game_target=...)`. It raises `CsvFileError` (with `code` and `message`) for a file it cannot read or, with `max_rows`, one with more match rows than that, and `ValueError` for a game target outside 11, 15, and 21.
- Each `CsvMatch` holds the row number, `sequence`, format, scoring type, event label, date, both teams as `CsvPlayer` (ID column, name, normalized OPEN Code), games, inferred best of, game target, match number, and start time. Look up each code, report an unknown one as `unknown_player` on its column, and compare each name with the player's display name as a warning.
- Record each row with `record_match()` in its own transaction, passing `sequence`, `event_label`, the start time and its UTC offset, and the upload's Event and location.
- A parsed `CsvMatch` can still be refused by `record_match()`: the model's limits (such as the largest score a Game stores), the submitter's permission, or a duplicate. Handle `MatchValidationError`, `DuplicateMatchError`, and `MatchPermissionDenied` (and `record_match()`'s batch refusal, a `ValueError`, as `forbidden`) for each row and report them on that row.
- The parser does not check players' ages or file size. The upload checks the size, and passes the row limit as `max_rows`. It asks for no age confirmation: a player ID it finds names a player 13 or older (#565).
- Change this page, the template, and the parser together.
