# 0184. Email moderators when a review opens

- Status: Proposed
- Date: 2027-01-01
- Amends: [ADR 0049](0049-flag-unusual-submissions.md) (an email to moderators now gives a count of flags), [ADR 0064](0064-organizer-and-application-vetting.md) (a Re-review now sends an email to moderators, and the flags are counted every 15 minutes), and [ADR 0128](0128-approved-apps-submit-matches-directly.md) (the same for an app review)

This answers issue #977.

## Context

Unusual submission flags hold nothing (ADR 0049). Enough of them open a Re-review of a verified Organizer (ADR 0064) or an app review of a Partner Application (ADR 0128). Both opened only in a daily task, and nobody got an email. A moderator learned of one only by looking at the queue.

After its trial, an Organizer's matches count at once. If someone takes over an account of the Organizer, the wrong matches count too. OPEN can undo that: a moderator removes the verification and voids the matches in bulk. What was missing is telling a moderator in time.

Holding flagged matches is not the answer. ADR 0049 rejected it, because a normal large tournament gets flags too.

## Decision

- **The flag check runs every 15 minutes.** `open_unusual_reviews` opens Re-reviews and app reviews, then emails moderators. The daily task keeps only the work on stale verification requests.
- **One email to each moderator for each review that opens, whatever opened it.** Flags that come later send no more while the review is open, with one exception, below. An added admin sends nothing at that moment. The next check tells the moderators, within about 15 minutes.
- **Flags that follow an added admin are told too.** Someone who took over an admin's account can add an admin first. Without this, the flags that follow would reach nobody, and clearing the review would discard them. So when flags reach the threshold while a review for an added admin is open, the flag check stores the count on that review, with an Audit Event (`organizer_rereview.flags`), and moderators get one more email that names both causes. Flags found before the first email give a single email with both causes. So a review sends each moderator at most two. An admin who is added while a review for flags is open sends nothing more: a moderator is already looking.
- **The review stores that moderators were told** (`moderators_told_at`, and `flags_told_at` for flags on a review for an added admin), in the transaction that queues the emails. A failure leaves it empty, so the next check tries again. A review that is closed before the check sends nothing. A review that was already open when this was released is told at the first check.
- **Who gets it.** Each active staff Account that may act on that review, by the rules of the services that close it. So no member of the Organizer under review gets one, in any role. For an app review, neither does the app's owner or a member of its owning Organizer. The Account also needs the permission to open the list, a two-factor method that opens the admin, and a verified login address.
- **Nobody else is told.** The Organizer, the app's owner, and the players get no email, notification, or webhook event. A review would tell a bad sender which submissions to spread out.
- **What it holds.** The Organizer's OPEN Code, or the words "a partner application", why the review opened, the flag count, and the time. No name, no `client_id`, no link, and not where the admin is. Email can be forwarded, and the admin's address is private.
- **The emails never wait for the daily email budget,** and they count toward it. Instead, moderators are told at most 10 times on one UTC day, a second telling about one review included. At most 5 of the 10 are about a review with no flags, which only an added admin opened, so that these cannot hold back a review with flags until the next day. Both are constants in the code. The rest wait for the next day and are never dropped. Reviews with flags go first. An error in the log says how many wait, once a day.
- **A review with no moderator to email is an error in the log,** once a day, with the count. It stays as it is, so it is told once a moderator can be.

## Consequences

- A moderator hears of a possible takeover within about 15 minutes of the third flag, not within a day. Matches still count until the moderator acts.
- A large tournament sends an email too. The runbook says how to tell the two apart.
- A moderator who clears a review while a large event is still sending results can get another email, because new flags open a new review.
- Nothing is sent a second time. If the email provider refuses an email, that moderator does not get it. The review queues on the Activity tab still show the review.
- Two checks that run at the same time never email twice about one review. They can together tell of a few more than 10.
- Someone who becomes a member of the Organizer at the same moment as the check can still get the email.
- With one moderator who is also a member of the Organizer, nobody is emailed, and only the error in the log says so.

## Alternatives considered

- **Queue the email when the review opens.** Rejected. A failure would lose the email for as long as the review is open, and the accept of an admin invite would do email work under its locks.
- **One shared address.** Rejected. It cannot leave out a member of the Organizer under review.
- **Drop the emails past a limit.** Rejected. The one that is dropped may be the one that matters.
- **A setting that turns it off.** Rejected. There is no case for having it off.
- **An in-app notification as well.** Not built. Moderators work in the admin.
