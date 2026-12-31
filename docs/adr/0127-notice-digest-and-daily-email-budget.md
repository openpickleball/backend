# 0127. Match notices go out as one hourly digest, within a daily email budget

- Status: Proposed
- Date: 2026-12-10
- Amends: [ADR 0016](0016-email-outbox.md) (every email is counted against a daily budget; #955: an email given up for a used up limit logs a WARNING line, not an ERROR line), [ADR 0041](0041-recorded-match-notices.md) (recorded match notices wait for the digest), [ADR 0075](0075-in-app-notifications-and-web-push.md) (a notification is made when the notice is stored, not when its email is queued), [ADR 0126](0126-organizer-match-management.md) (the void notice waits for the digest)
- Amended by: issue #303, 2026-12-19 (a player who turned off recorded match emails gets no recorded match entry; see "Amendment: recorded match emails turned off")
- Amended by: [ADR 0145](0145-rating-change-emails.md) (#58: the daily rating change email also reserves its sends from the digest share, and waits when the share is used)
- Amended by: issue #955, 2026-12-30 (each budget warning also sends a Sentry event, and so do the month's limit and an email refused for a limit; see "Amendment: alerts for the email limits")

This answers issue #37.

## Context

Each match notice (a confirmation request, a dispute, a hold, a recorded match, a void) queued its own email as soon as the change committed. A large Event, a CSV upload, or a moderator's bulk action could send hundreds of emails in minutes. The email provider's plan has a daily sending cap. Once it is reached, every later email that day fails, a password reset or a sign-in alert included. A player who plays ten matches in a day also got ten emails.

## Decision

- **Store, then send.** A notice no longer queues an email. It stores one `matches.NoticeDigestEntry` per Account, notice kind, and match (a unique constraint, so a repeat adds no row: it raises the entry's `revision` and keeps the later hold end date), under the Account's share lock. The in-app notification and push are still made at once, as before.
- **One email per Account per hour.** The `send_notice_digests` task (beat entry `send-notice-digests`, at minute 5 of every hour, `email` queue, `expire_seconds` 3600) sends each Account with waiting entries one email. When the Account has only one kind of notice and that notice's own email can list them (a confirmation request or a recorded notice lists many matches; a dispute, hold, or void notice one), it is that email, unchanged. Otherwise it is the notice digest (`matches/email/notice_digest`): one section per kind, each match with its OPEN Code, date, scores from the recipient's side (team A first for an Organizer member), the date a dispute or hold ends on its own, and its link. It names no player, Event, Club, or Organizer, as before.
- **Checked again at send time.** Each entry is checked against the rule that made it: the match is still in the state the notice is about, and the recipient is still one the same permission rule allows. A dispute notice still goes only to the team that did not open the current dispute. A stale entry is dropped without email, and so are an inactive Account's entries. These are the only drops: each run counts them by category and logs the counts. An entry that cannot be checked, built, or sent stays for the next run, and the Account's other entries still go out. Stale entries are deleted in the transaction that queues the Account's email, or alone when nothing can be sent, so every drop that commits is counted. Account deletion deletes its entries.
- **A daily budget.** Every email is counted once it is queued, in Valkey, per UTC day (`apps/emails/budget.py`, key `email-budget:<date>`, kept two days). `EMAIL_DAILY_BUDGET` (default 100) is the day's budget, and `EMAIL_DIGEST_RESERVE` (default 20, or one less than a budget under 21) is kept for other emails: a digest is sent only while the day's count is below the budget less the reserve. Other emails (account emails, security notices, invites, the data export) always send, past the budget too, since missing one is worse than passing a soft limit. At `EMAIL_BUDGET_WARNING_PERCENT` (default 80) of the budget, and again at the budget, one warning is logged per day.
- **Nothing is dropped for the budget.** Once the digest share is used, the run stops, logs once a day how many Accounts wait, and the rest wait for a run after the UTC day changes. Accounts go in the order of their oldest entry, so nobody waits behind newer notices. When the cache cannot be reached, digests wait too, and other emails still send.
- **Safe to run twice.** One run at a time, under a cache lock that outlives the task's hard time limit. Each Account's email is queued and its entries deleted in one transaction, under the Account's share lock and the entries' row locks; entries another run took meanwhile are left alone, and the reserved send is given back.

## Consequences

- A notice email arrives up to about an hour after the change, not at once. The in-app notification and push still arrive at once.
- A burst of notices can no longer use up the day's sends, so account and security emails keep working.
- A busy day can delay digests to the next day. The deferral log line shows how many Accounts wait.
- The budget counts emails queued, not emails the provider accepted. A send that fails and is retried counts once.

## Alternatives considered

- A per-Account limit on notice emails, with no digest. Rejected: notices over the limit would be lost, and a large Event would still send one email per Account per notice.
- Deferring every email once the budget is used, account emails included. Rejected: a player who cannot get a verification or password reset email cannot use OPEN at all, and a missed sign-in alert or security notice hides a real risk.
- Counting sends in a database table. Rejected: Valkey's INCR is atomic across workers with no row lock, and the count only needs to live a day or two.
- A daily digest instead of an hourly one. Rejected: a dispute or hold has a deadline, and the budget already holds the overflow to the next day.

## Amendment: recorded match emails turned off

Amended 2026-12-19 (#303). A player may turn off the recorded match email (ADR 0041, "Amendment: turning off the email"). This changes the first two rules below, and narrows a third that the digest already followed:

- **Store, then send.** A recorded match notice stores no entry for a player who turned the email off. The in-app notification and push are still made at once.
- **Checked again at send time.** A recorded match entry also needs the setting to be on when the digest runs. One that waited when the player turned it off is dropped and counted as stale, and the Account's other notices still go out.
- **A replaced void.** When a new match with the player in it replaced a voided one, a waiting void entry was dropped, since the new match has its own notice. It is now dropped only while a recorded match entry for the new match waits for the same Account and the setting is on.

## Amendment: alerts for the email limits

Amended 2026-12-30 (#955). The two warnings of a day were log lines only, and nobody reads the log each day. The provider also limits the month, which OPEN did not watch. Which emails wait and which always send does not change.

- **An event for each limit.** OPEN sends one Sentry event when the UTC day reaches the warning percent of `EMAIL_DAILY_BUDGET`, and one when it reaches the budget. The UTC month does the same with `EMAIL_MONTHLY_BUDGET` (default 3000). When the provider refuses an email because a daily or monthly limit is used up, OPEN sends one event that day. Each day or month is a new Sentry issue, and so is each new monthly budget, so one alert rule notifies each time.
- **The month's number** is the provider's own, from its answer, when that is a plain number. Otherwise it is OPEN's count of the emails that the provider accepted. The day's count is still of the emails queued.
- **At most once, not at least once.** A claim in Valkey decides who sends an event. When Valkey does not answer, nobody sends it. For the month and for a refusal, the claim names the process that made it, and that process remembers what it sent. So when only the answer was lost, the same process sends the event at a later email. The day's two alerts use the flags of the day's log lines, which name nobody. If the answer to one of these is lost, that alert is missing for the day. A missing alert after an outage is better than one for each try of each email, which would also use up Sentry's free plan.
- **After the email.** The send task looks at the limits last. A failure of Valkey or of Sentry never stops, delays, or repeats an email.
- **Numbers only.** An event holds counts, limits, the period, and the kind of alert. It has no request, task, stack trace, or breadcrumbs.
- **A lost email is a warning in the log** when a limit refused it, not an error. Each error is a Sentry event of its own, and a day over the limit would send one for each email.
