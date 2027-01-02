# 0145. One daily email about a player's rating changes, off until the Privacy Policy lists it

- Status: Proposed
- Date: 2026-12-19
- Amends: [ADR 0048](0048-account-deletion.md) (Account deletion deletes the player's Rating Notice), [ADR 0127](0127-notice-digest-and-daily-email-budget.md) (a second email uses the digest share of the daily budget)
- Amended by: [ADR 0167](0167-no-provisional-label-for-readers.md) (#864: the email no longer calls a rating provisional)
- Amended by: [ADR 0174](0174-finished-features-have-no-switch.md) (2026-12-28, #900: `RATING_CHANGE_EMAILS_ENABLED` is gone and the email is always on)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: each rating sent is the shown one, never below 2.0)
- Amended by: [ADR 0178](0178-load-parameter-set-v2.md) (#881: the email gives only the new rating when the one before is from another parameter set)

This answers issue #58.

## Context

A player wants to know when their rating changes. A rating can change several times a day, and the email provider caps how many emails go out each day. Every replay also moves stored values without any new match: the scheduled replay makes reliability decay, and a change to other players' matches ripples through. An email for each of those would be noise, and it would use up the day's sends.

The Privacy Policy lists every email OPEN sends. It does not list this one yet.

## Decision

- **Off by default in production.** Unset, `RATING_CHANGE_EMAILS_ENABLED` is off with DEBUG off. With DEBUG on it is on (#840, since 2026-12-25), and email prints to the console unless `EMAIL_BACKEND` is set. It is off in tests. While it is off nothing is stored or sent. It is turned on in production only after a published Privacy Policy lists the rating change email. When the sender runs with it off, it clears what waited, so old news is not sent when it goes on again.
- **One row per player.** `ratings.RatingNotice` holds, for singles and for doubles, the first rating history row the player has not been told about, when the oldest one was stored, and the UTC day of the last email. It holds no rating: the email reads the stored history and the current rating.
- **What makes a notice.** A change to an official rating (singles or doubles) whose number of matches changed, or a first rating. A doubles category never does, and the email never names one, since it can reveal a gender division (ADR 0024). A replay under another engine version, spec version, or parameter set makes none for a rating the player already has: everyone's numbers move then, and that news is for OPEN to announce. A live update is not held to that, since the first one after an engine release always names a new version.
- **Stored with the rating change.** The `rating_changed` receiver stores it in the rating transaction, in a savepoint. A failure is logged with the player's row id and the error class and never undoes the rating change. Only a task's soft time limit passes through. The checks that need no query come first, so a replay that changed no match count runs no query for this.
- **One email a day.** The `send_rating_notices` task runs at 23:20 UTC, on the `email` queue. Each player gets at most one email per UTC day, with the rating before the first change and after the last one. A rating that comes back after a replay removed it shows only what it is now. A change stored after the email waits for the next day.
- **Checked again at send time.** An inactive Account, a deletion's placeholder address, a login address that is not verified, a player who turned the email off, and a change that does not show at two decimals send nothing, and the notice is cleared.
- **The same labels as the API.** Each rating carries its reliability level and the demonstration label, and is called provisional when it holds live updates or is not established yet, as on the rating card. Values are formatted to two decimals and never computed (hard rule 2).
- **A setting for every player.** `players.Player.rating_change_emails`, on until the player turns it off, at any age, like `recorded_match_emails` (#303). It covers only this email.
- **The digest share of the budget.** Each email reserves a send as a match notice digest does. The late hour lets the digests, which can have deadlines, take the day's share first. When the share is used up, the rest wait for another day, oldest first. Account emails never wait for either.
- **Nobody else is named.** The email names no other player, match, Event, Club, or Organizer. It links to the player's own page and to the settings.

## Locks

The sender takes the Account (`FOR KEY SHARE`), then the notice row, and no Player or rating row after it. The sender never waits for the notice row (`SKIP LOCKED`): a replay can hold it for minutes, and the Account held meanwhile would hang the player's email confirmation, MFA, and passkey requests. A held notice keeps its markers, uses no send, and is counted as busy. A rating change takes the Player, then the notice row, even when its marker is already set: one that arrives during a send waits and marks the notice again, so it is never lost. Account deletion takes the Account, the Player, then the notice row.

## Consequences

- A player hears about a change up to a day later. The app shows it at once.
- A rating that moved only because of other players' matches, or only in reliability, sends no email. The player sees it in the app.
- The numbers in the email can include such a move when it happened while the notice waited, a recalculation under a new engine included.
- One replay that drops one of a player's matches and counts another, as after a corrected score, leaves the number of matches the same, so it sends no rating email. The player sees the new rating in the app.
- On a day when the digests use the whole share, no rating email goes out. A long wait shows in the log once a day.
- A player whose notice a rating change holds when the sender reaches it gets the email from the next run, a day later, with that change in it.

## Alternatives considered

- **An email for every change.** Rejected: ten matches would send ten emails, and one replay could use the whole budget.
- **A section in the match notice digest.** Rejected: that email runs hourly, and the issue asks for one rating email a day at most.
- **Store the rating in the notice.** Rejected: the history already holds it, and a copy is one more thing to delete and correct.
- **An in-app notification too.** Not done: the issue asks for an email only.
