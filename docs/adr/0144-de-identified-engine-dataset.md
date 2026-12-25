# 0144. Volunteers tune the engine on a de-identified copy of the counted matches

- Status: Proposed
- Date: 2026-12-19
- Amends: [ADR 0009](0009-personal-data.md) (a new purpose, and who may receive a copy)

This answers issue #485.

## Context

The rating engine has to be tuned on real matches before OPEN ratings can be official (#548). OPEN has no paid staff, so volunteers do that work. ADR 0009 says why OPEN collects each field, and this purpose was not in it.

The Privacy Policy states the purpose and its limits in "Improving the rating engine", since version 15 (the Terms since version 5). Version 22 changed two things there: it added how a match was scored (side-out or rally) to what a copy holds, and it shortened what it says about deleted players to the new random code in every match. The maintainer decided the rest on #485 on 2026-12-05, and on 2026-12-07 that matches of players aged 13 to 17 are included (#535, ADR 0123). Where they differ, the policy wins.

## Decision

**The purpose.** OPEN uses match results to test and improve the rating engine and the rating spec. This is added to ADR 0009 for the fields below, and for nothing else.

**What a copy holds.** `manage.py export_engine_dataset` writes an Engine Dataset. It is built from a fixed list, never from the models' fields, so a new field is not exported by accident.

| In the Ledger | In the copy |
| --- | --- |
| A Player | A random code made for this copy. A new copy has new codes. |
| A Player whose Account was deleted | A new random code in every match. Nothing marks it. |
| `played_on` | The date moved by one secret random number of days for the whole copy. The number is never stored, printed, or logged. |
| `format` and `rating_format` | `singles` or `doubles` only. A men's, women's, or mixed doubles category would show gender divisions. |
| `scoring_type` | Kept: `side_out` or `rally`. A new match sent in without one is stored as `side_out`, and the copy can't tell the difference. |
| `match_type` | Kept: `tournament`, `league`, `rec_verified`, or `self_reported`. |
| Teams | Kept, with the two sides and the players in each in random order. |
| Game scores | Kept, in game order. The engine rates on the points of each game. |
| The order of matches | By moved date, and random within a date. |
| Everything else | Left out: names, email addresses, OPEN Codes, row ids, birth data, gender divisions, places, Clubs, Events, Organizers, labels, submitters, external IDs, times of day, who confirmed, and the other scoring rules (points to win, win-by margin, score cap, and number of games). |

**Which matches.** The matches that count toward ratings, except:

- a match with a player a moderator removed for being under 13 (`player.underage_remove`, ADR 0059). The policy says this is not decided, and that OPEN will update the policy first. A child who deleted their own Account before a moderator acted has no such event, so OPEN can't tell them from any other deleted player;
- a match with a player who has not accepted Privacy Policy version 22 and Terms version 5, or later ones. Version 22 is the first that lists everything a copy holds, so a player who accepted only an earlier one was told of a copy without the scoring type. Deleting an Account deletes its acceptance rows, so a deleted player is not checked. The policy says their matches are included.

**When it refuses.** The command writes nothing if the Privacy Policy version in settings is below 22 or the Terms version is below 5, or if the copy would hold fewer than 50 players who still have an Account. In a smaller group, people know each other's matches.

**Who gets a copy, and for how long.**

- Only a named volunteer working on the engine or the rating spec. The maintainer approves each one (later, the governance body), and each signs the agreement in [the runbook](../runbooks/engine-dataset.md).
- Each copy is made for one person, encrypted to that person, and never sent through GitHub.
- Each copy is deleted within 90 days of the export. There is no extension: whoever still needs the data gets a fresh export, so later deletions apply.
- A copy is never published and never goes into a repository, issue, pull request, or chat. Public tests and engine work use synthetic data.
- Each export records one `engine_dataset.export` Audit Event: who approved it, who it was for, the copy's random id, how many matches it holds, and when it must be deleted.

**The opt-out.** None exists yet, and one is planned. When it does, a match with a player who opted out is left out, next to the check for under-13 removals.

## What can still be traced

A copy is not anonymous. The policy says so: "Someone who knows a match well might still recognize it, so we treat each copy as personal data." Nothing in the file names a player, but a person who already knows something can work out more:

- **One known match opens the rest.** Who played whom, the scores, and the gaps between dates can fit a published tournament result or somebody's memory. That shows which codes are which players, and a code leads to all of that player's matches in the copy. A rare combination, such as a rally match where most are side-out, an unusual score, or a small group that plays only itself, is easier to find.
- **The real dates can be worked out.** One known match gives the number of days. Without one, the newest match is usually close to the export day, and busy weekends show through. Moving dates keeps them out of the file. It is not a lock.
- **Two copies can be lined up.** Their codes and dates differ, but the pattern of matches and scores is the same.
- **A deleted player can often be followed.** For a deleted player, the policy promises only a new random code in every match. If they usually played with one partner, the partner keeps one code, and the unknown player next to it is probably the same person. Nothing marks a deleted player's codes, but each is in only one match, which is a hint when most players have several.
- **An older copy undoes a deletion.** Whoever still holds a copy made before the deletion can line it up with a newer one, see who was deleted, and follow that player through every match in both. This is the main reason to delete a copy before handing the same person a new one.
- **Two copies can show a removal for being under 13.** All of that player's matches are gone from the newer copy, while a deleted player's matches stay. Deleting the older copy first is what covers this too.

We tried these on made-up data (60 players, 140 matches in one month, games to 11, one deleted player with a regular partner). Format, match type, and scores alone were unique for 105 of the 140 matches, and for 136 with the gaps between dates. Two copies lined up for 136 matches and for all 59 players who still had an Account. From one copy, the partner's code gave away 20 of the deleted player's 25 matches. An older copy gave all 25. Real data will differ, but this shows the risk is not a rare case. The copies we tried did not hold the scoring type, which can only make a match easier to tell apart.

The agreement, the short list of people, the deletion date, and the rule against publishing are what cover these. The file alone does not.

## Consequences

- The engine can be tuned without anyone outside OPEN seeing a name.
- The engine has a separate scale for side-out and rally scoring, and the copy holds the type stored for each match, so both can be tuned. Some `side_out` matches may be rally matches whose sender left the type out. The other scoring rules are left out, because the policy does not list them. Adding one needs a new policy version first.
- Category ratings (mixed, men's, and women's doubles) cannot be tuned from a copy.
- A moderator removal or an Account deletion does not reach a copy already handed over. The 90 days bound that.
- The policy says "No copy has been made yet". It must change before the first handover.
- A change to what a copy holds, or to who is in it, needs the policy to say it first.

## Alternatives considered

- **Coarser dates, such as the month.** The engine rates matches in date order and uses the gaps between them.
- **Noise in the scores.** It would spoil what is being measured.
- **Leaving out the newest and oldest matches, to hide the end points.** One known match still gives the offset, so it costs data and protects little.
- **Leaving out matches of deleted players, or giving their partners new codes too.** Both would close the last gap above. The policy says the matches are included because other players' results depend on them, and a partner with a new code each time has no results to learn from.
- **Leaving out unusual matches or small groups.** The policy says everyone's matches are included, and a rule for "unusual" would skew the data. The floor of 50 players covers the smallest case.
- **Volunteers send code, and OPEN runs it on the data.** Better for privacy, since no copy leaves OPEN. The maintainer wants it once the group of volunteers grows.
