# 0148. Two matches of the same teams on one day both count

- Status: Accepted
- Date: 2026-12-19
- Amends: [ADR 0011](0011-duplicate-match-detection.md) (who decides that two matches are two, and what a hold does), [ADR 0013](0013-match-confirmation-and-changes.md) (which submission confirms a pending report), [ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md) (who confirms a pending report), [ADR 0034](0034-lowest-level-resolution.md) (how a hold ends), [ADR 0036](0036-csv-results-files.md) (the match number column), [ADR 0041](0041-recorded-match-notices.md) (which match the players' notice is about), [ADR 0049](0049-flag-unusual-submissions.md) (a new signal), [ADR 0085](0085-partner-match-submission-and-reads.md) (two IDs are two matches, and what a 200 answers), [ADR 0092](0092-partner-bulk-check.md) (repeats within one request), [ADR 0128](0128-approved-apps-submit-matches-directly.md) (an application no longer confirms a player's report)

This answers issue #712.

## Context

The same two teams often play more than once on one day: a pool match and then a medal match, or a double elimination final. OPEN treated the second match as a copy of the first. With the same scores it was refused. With other scores both stopped counting until each side vouched, and after 14 days the second was voided. This happened even when one organizer sent both.

A copy is almost always two reports of one match by two senders. So the rule should depend on who sent them.

Duplicate detection is security-sensitive. A way to count one match twice is a security bug. So is a way for one party to stop another party's match from counting.

## Words

- An *earlier match* is one that is not voided, with the same two teams in either order and the same date.
- It is *exact* when the game scores are the same too, and *near* when they are not.
- A *player's report* is a match a player sent about their own play, with no Event and no Club.
- A *trusted match* is any other: an organizer's, or an application's.
- A report is *told again* while OPEN links it to a trusted match with the same scores that is not voided. That match is its *twin*. The two are one match, told twice.

## Decision

One sender may say that two matches are two. Nobody's word makes another sender's match a second one. The code is one module, `apps/matches/repeats.py`, used by every path that writes a match.

**An application** says it with `external_id`. Two matches of one application with different IDs are two matches, whatever their scores. The same ID again is refused, as before.

**An organizer** says it with its results file.

- Rows with different scores in one file are two matches, with or without numbers.
- Rows with the same scores need a `matchNumber` each. It is a new, optional, last column. Without numbers the second row is refused, and the report says to add them.
- A number belongs to one match of those teams on that day. A row with a used number is refused.
- The numbers pair up with the matches OPEN already has. So the same file again, and a file sent first without numbers and then with them, add only what is missing. So does a file whose numbers changed places among rows with the same scores. A row that takes a number already used for other scores is refused and not added. Two members who upload the same file, also at the same moment, add each match once.

**A player** says it with `separate_from` on their own report: the codes of the earlier reports it is another match than. Every report with the same scores must be named. An organizer's or an application's match cannot be named. A code that does not fit has no effect and no error, so it tells nothing. The other team sees `another_match` on the report before they confirm it, and each report still needs both teams.

**Between different senders** nothing changes for two trusted matches: an exact one is refused, and a near one holds both. Three things do change:

- *A player's report that is not confirmed no longer stops a trusted match.* The trusted match is recorded beside the report and counts. If the report is confirmed later with the same scores, the trusted match still counts and the report never does. If it is confirmed with other scores, both are held from then on. The report refuses a match with its scores, as before, in three cases: the match waits for its players (an Organizer's or an application's trial, or a repeat under ADR 0128); the Account that sends it plays in the report (ADR 0130); or it has no Event and the report is disputed, or had a dispute that was settled (ADR 0128).
- *A report told again stands in nobody's way.* Its twin counts for both. The report never counts, holds no other match, and refuses no match of a trusted sender. Nobody can vouch that the two are two matches. OPEN works this out each time and stores nothing. When the last twin is voided, or corrected to other scores or another day, the report wakes: it counts again if it is confirmed, and its other links hold again.
- *A hold ends when one sender sent both matches.* Two senders may both send the same two matches. The second sender's first match is held against the first sender's other one, and its second match is refused as a copy. That refused copy says the sender sent both. So OPEN resolves the flag, with the submitter as the actor and the rule `sent_separately` in the audit log.

**Disputes.** A dispute comes before every word. No rule here clears a hold against a disputed match, or keeps one from being made, whoever sent either match. That covers IDs, numbers, a file that lists both, `separate_from`, a refused copy, a correction, and a restored match. The new match is held with the disputed one, and one with the same scores is refused. A report that a player names while it is disputed is not refused: the new report is held with it. Only a vouch, the end of the dispute, or the hold period ends such a hold. A player's report that is disputed now still stops no trusted match, also when both teams had confirmed it before the dispute. That match is recorded beside it, linked to it, and counts, except in the three cases above.

The end of a dispute clears nothing by itself. When it is withdrawn or settled as confirmed, a link made meanwhile stays open and holds both matches. It ends by vouches or at the end of the hold period, as any other hold. When another sender had sent the disputed match, it also ends when the sender of the held one now sends both. A sender cannot end a hold between two matches of its own that way: sent again under a new ID, the disputed match would be a third one.

A score that a dispute took away does not come back by word either. OPEN reads each match of that day with all its corrections, also the versions that had another date or other players. When a version was disputed, and that dispute was not withdrawn, the dispute took its score away unless the score stands: the match is live on that day with that score. So a score is also gone when the first correction kept it and a later one changed it, when the dispute was settled as confirmed and the score was corrected after that, and when the match moved to another day. A dispute of a match's void counts too, once it is settled or runs out. Whoever sends that score again, it is held with every other match of that day, or refused when one has the same scores. Alone, it counts, as before. A dispute of a player's report says this only of other reports, and of any match beside the report's own correction. Else one player who disputes a report could hold an organizer's results. A match that already stood with the same scores when the disputed one was recorded keeps its place. One that was voided by then does not, when it is restored later.

**Confirming a report.** Only a submission with no external ID and no batch, so a member's single added match, still confirms a player's pending report. An application's match is recorded as its own, beside the report. Otherwise OPEN could not tell a second match from a retry. A match an application confirmed before this change still gives its old 200 answer.

**A report and a results file.** A file that lists a report's scores clears the report's link to the file's other rows only when the report stands for the row with its scores, by refusing it. When that row is recorded as a match of its own, the report may still be a copy of any row, so the links stay.

**The hold period.** Between a report and a trusted match with other scores, the period starts when the report is confirmed, whichever came first. After a twin is voided it starts again for the report that wakes. So neither is voided before its players had a whole period to act. For the same reason, an unconfirmed report beside a trusted match with other scores is no longer voided at the end of the hold period, also when it is the newer match. Until it is confirmed it has only its own 30 days: like any pending match, it is voided when nobody confirms it by then (ADR 0013). This changes part of what was decided in #268 (ADR 0034), where the hold period voided the newer match whether or not it was confirmed. Its players are not told of a hold before it is confirmed, so ending it after 14 days would drop it without a word. Two reports still hold each other from the start, so there #268 stands: a newer report beside a confirmed one is voided at the end of the period. With the same scores it is different: the report is the one that is voided, confirmed or not, 14 days after its twin arrived, and only while the twin counts. A trusted match takes the place of a confirmed report it tells again: a result that came between the two is the newer one. It does so only while OPEN links that report and the result. With no link, a player said that the two are two matches.

**Notices.** Nobody is told of a hold that does not hold them. A report's players are told when it is confirmed and holds a trusted match, or when it wakes, and so is the other side. Until then the report is not in the lists of matches to vouch for either. Two reports hold each other from the start, so both are told at once, as before. A change decides once, after it is stored, which matches it asks people to vouch for. Each person gets one notice for each match, however many holds began on it together. Somebody who still owes a vouch for an older hold of that match is not told again. Nor is somebody whose side has already vouched for the match on every hold that the change began.

**Corrections.** A correction with the same teams and date keeps what was decided for the match it replaces. A match that held the old one holds the correction. Any other is another match, unless the correction gives it the same scores and the old match had others. Then OPEN asks again, because the missing link said only that the two were no copies before. Such a pair stays two matches when vouches said so, or when one trusted sender's IDs or numbers do. The sender's own disputed match with the same scores always refuses the correction. Who makes the correction counts, not who sent the match: a member who plays in a report never sets that report aside. When a correction changes the teams or the date, nothing was decided for that day, so every match there is judged as a possible copy. A match restored after a void dispute stands beside the other matches of its own file, and beside those the voided match's sender had told apart from it. When the member corrects it instead, and gives it the scores of another row of the file, the file alone no longer tells the two apart: the rows need match numbers, as in an upload.

**A signal.** `same_scores` marks a match when the same sender already has one with the same teams, date, and scores. It holds nothing. It counts toward the reviews that the other signals count toward.

**The database.** `Match.repeat` numbers the matches that share teams, date, and scores, from 0. The unique constraint covers the scores and that number, so two submissions that skip the locks still collide.

The test of all this is one rule: for one pair of teams and one date, no combination of trusted senders makes more matches count than one of them reported, and a report never adds a match whose scores a counting trusted match already has. Vouches are the exception: they say that two matches are two. Tests run every order in which two senders' sets can arrive, and random orders of reports, submissions, confirmations, voids, and corrections.

## Where the built rules differ from the plan in issue #712

- **"Reports with different scores are not held once both matches are confirmed."** A player must still name the earlier report. Two players who report one match with two different scores are common, and confirming both by mistake would count it twice.
- **A missing report of a second match is not assumed.** The plan did not say what happens when two senders both sent both matches. Without the rule above, the second sender's matches would be held for 14 days and then voided.
- **A refused copy ends a hold only under two limits.** Exactly one match with those scores may be able to count, and one known sender must have reported every match that would then stand together. Without them, three senders who each reported two matches could make three count, and a sender who reported two matches with the same scores could clear a third that nobody reported. When a limit applies, the hold stays.
- **A file speaks for another sender's match only when it lists at least as many rows with those scores as there are matches.** Otherwise one row would speak for two matches.
- **Nobody's word covers a disputed match.** Else a sender could send the result again under a new ID, or through another Event or application, and go around the dispute.

## Matches that are held when this ships

- The flags stay. They end by a vouch or the hold period, as before. Nothing is resolved by a migration.
- The new hold rule applies at once. A trusted match that is held only by a player's unconfirmed report counts from then on, and the next full replay rates it. Nobody is told.
- Two matches of one sender that are already held against each other stay held until each side vouches or the hold period ends, which may void the newer one. OPEN had no word from the sender that it may take back in time: an application's IDs were not a promise then.
- A match that was refused was never stored. The sender can send it again within 30 days of the date played.

## Consequences

- Pool and medal matches count with no vouch.
- One player can no longer stop an organizer's result by reporting another score.
- An application that only ever sent one ID per match needs no change. No field was removed or made required.

What can still go wrong. *New* means new with these rules. *As before* means it was so already.

- **One sender sends one match twice under different IDs.** *New.* Both count. OPEN trusts the sender here. The `same_scores` signal shows it, players can dispute a match, and the application or organizer can void it.
- **An application makes a new `external_id` for a retry, or for a corrected score.** *New.* That is the same case. The partner docs say to store the ID before sending and to correct a wrong score with a correction. With a corrected score the signal does not show it.
- **A corrected file gives the wrong match a new match number.** *New.* Both can count. `docs/csv-format.md` says never to do that.
- **Two matches with the same scores, and the other sender sent one.** *As before.* Both of yours are refused. OPEN cannot tell which one is the new one. The other sender has to send its second match, or the Organizer uploads a file that lists both.
- **Two matches with the same scores and a third with other scores, sent by two senders.** *As before.* In some orders one match stays held until a vouch or the end of the hold period, and then it may be voided. Nothing is counted twice.
- **The players confirmed their report before the application sent anything.** *As before, but sending the refused one again now ends the hold.* The application's match with the same scores is refused, and its other match is held, until it sends the refused one again. The partner guide says to do that.
- **A report voided after the hold period stays voided.** *New.* If its twin is voided later, nothing of that match counts. The players can report it again within 30 days of the date played.
- **Two separate reports with the same scores, both unconfirmed, and one trusted match with those scores.** *New.* One match counts until the sender sends the second.
- *New.* **A trusted sender can end the hold of a player's confirmed report** by sending that result too, or by listing both in one file. Both then count.
- *As before.* **A report with a wrong score that both teams confirm** holds the organizer's match, and voids it after the hold period when the report came first. This was so before. The period now starts when the report is confirmed, and both sides get a notice then.
- **A late notice can be lost.** *As before.* A hold's notice is made just after the change is stored. If a hold ends (a void, a settled hold, or a dispute) before its own late notice runs, and another hold on the same match skipped its notice because of it, nobody is told of the second hold. The match still shows as on hold.
- **A correction waits for the sender's disputed match.** *New.* A sender may have two matches with the same scores, one of them disputed. The other cannot be corrected then, not even only its court. The dispute must end first.
- **An application's match that a member restores loses the application's word.** *New.* The restored match is the member's and has no `external_id`. A later correction that gives it the scores of another of that application's matches is refused. Nothing is counted twice.
- *As before.* **An organizer's single added match** has no match number. It behaves as before: the same scores are refused, and other scores are held.
- *New.* **A member who plays in the match** may now upload a result that counts beside a teammate's or opponent's unconfirmed report with other scores. Members of verified Organizers may already record matches they play in (ADR 0130), and the players can dispute it.
- **One file lists one match in two rows with different scores.** *New.* Two scorekeepers wrote it down, or the old row was left beside the corrected one. Both count, and no signal shows it. `docs/csv-format.md` says to check the file for this. A player can dispute the wrong one.
- **An organizer's file lists another sender's wrong score beside the right one.** *New.* Both count.
- **A player names the earlier report although it is the same match**, and the other team confirms it. *New.* Both count.
- **An application sends its corrected score under a new ID, and another sender already sent the right score.** *New.* The new one is refused as a copy, and that refusal ends the hold on the wrong one. Both count.
- **One match is sent under two match numbers with the same scores**, in one file or a later one. *New.* Both count. The `same_scores` signal shows it. Software that numbers each copy of a row can cause it.
- **Two senders give different dates, or different players, for one match.** *As before.* Both count.
- **Both sides vouch by mistake.** *As before.* Both count.
- **An unchanged file is uploaded again after a change on OPEN.**
  - The score was corrected. Without numbers the old score is recorded again, and both are held. *As before.* With a number the row is refused. *New.* If a dispute led to the correction, the same holds.
  - The date or a player was corrected. The row is recorded again as it was, with or without a number, and both count. *As before.*
  - The row was voided. It is recorded again and counts. *As before.*

The rating engine counts both matches. Its own setting to drop equal matches is off, and a test pins it. Its limit on repeated self-reported matches still applies.

## Alternatives considered

- **Tell matches apart by start time or round label.** Few senders have a start time, and two senders write a label differently. A copy would count twice whenever they differ.
- **Trust different scores from any two senders.** Two people often report one match with different scores. Both would count.
- **Let a vouch settle every case.** It puts work on people for an ordinary tournament day, and the second match is voided when nobody does it.
- **Use the row's place in the file as its number.** Adding one row, or sorting the file, would change every number, and the next upload would record every match again.
- **Store each refused submission.** Then OPEN would know every sender's full set, and could settle the mixed cases. It means keeping records of matches that were refused, with their players, for a rare case.
- **Let a player name an organizer's match.** One player could then make an organizer's result count beside a second copy of it.
