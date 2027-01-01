# 0171. Players report Clubs, and moderators rename them or take them down

- Status: Proposed
- Date: 2026-12-28
- Amended by: [ADR 0172](0172-a-club-has-a-picture.md) (#885: a Club that is taken down keeps its picture, which its admins still see and can remove; a take down leaves the reports of the picture open)
- Amended by: [ADR 0173](0173-players-join-clubs.md) (#884: what a take down does to memberships is decided, as recommended here; members and home players do not stop a rename)
- Amended by: issue #927, 2026-12-31 (staff hand a Club over to its real owner, below)

This is the decision record for issue #888. It amends [ADR 0055](0055-club-self-service.md) (staff no longer handle duplicate and impostor Clubs alone), [ADR 0029](0029-moderator-review-in-the-admin.md) (the `Moderator` group also acts on Clubs), [ADR 0030](0030-api-throttling.md) (reporting a Club has a day limit of its own), [ADR 0048](0048-account-deletion.md) (deletion removes the Account's Club Reports), [ADR 0051](0051-player-data-export.md) (the export lists them), [ADR 0057](0057-organizer-and-club-admin-security.md) (two more security notices), and [ADR 0147](0147-club-events-list.md) (the Events of a Club that is taken down).

## Context

Anyone with a verified email address can create a Club with any name, and OPEN does not verify Clubs. A Club is about to get a page with a picture, members, and rankings (openpickleball/frontend#993), so a copy of a real Club could collect its players. Players had no way to report one, and only staff could act, in the admin.

The maintainer decided on 2026-12-27 that players can report a Club, that a moderator handles the report, that the page says OPEN has not verified the Club, and that there is no badge and no review before a page shows, for now.

## Decision

### Reports

Club Reports follow [ADR 0037](0037-organizer-reports.md). What differs:

- Any Club that is not taken down can be reported, at `POST /api/v1/clubs/{code}/reports`.
- The reasons are `pretends_to_be_another_club`, `duplicate`, `offensive_name`, `not_a_real_club`, and `other`.
- The day limit is `API_CLUB_REPORT_THROTTLE_PER_DAY` (default 5).
- A moderator is an active Account with `clubs.moderate_club` and no Club Role at that Club. A moderator who has one does not see the Club's reports and cannot act on the Club.
- Taking the page down closes the Club's open reports. A rename leaves them open, because it may not settle them.
- Nothing tells the Club's admins that a report exists, or who made it.

### What a moderator does

In the admin, each with a typed reason:

- **Rename** the Club. Its admins cannot change the name after that, or they could type the refused name again. They can still change the city and region.
- **Take its page down.**
- **Put it back.**

Renaming in the admin goes only through this action. Each action records an Audit Event that never holds the Club's name.

### What taking a page down does

Nothing stored is removed, so putting the page back restores everything. Until then:

- Other players get the 404 of an unknown Club.
- It is no one's home club on any profile, the player's own included, and nobody can choose it.
- Its grants to Organizers and Partner Applications give no consent. No new Event or match names it. An Event that already names it takes no new result or correction, as when a Club removes a grant. Voids still work.
- It cannot help verify an Organizer.
- Nobody can become its admin through an invite. Staff can still add one in the admin.
- It still counts toward the number of Clubs its admins may create.
- Recorded matches and existing Events keep naming it, and no rating changes.
- A player's data export still lists it, since the export shows what OPEN stores.

The rule is in one place, `apps/clubs/visibility.py`. Every read of a Club goes through it. A test lists the exceptions, but does not see a read through a relation, such as a player's home club.

### What the Club's admins see

- They get an email when a moderator renames the Club or takes its page down. It says how to reach OPEN and nothing about reports. A put back sends no email.
- They still get the Club from `GET /clubs` and `GET /clubs/{code}`, with `taken_down` true. That tells them only what the email did, and without it the app would show a Club that nobody else can open and not say why.
- They can read its admins and grants, and remove them. They cannot change the Club, invite an admin, or add a grant: 409 `club_taken_down`.

### Members

Decided with #884 ([ADR 0173](0173-players-join-clubs.md)), as this record first recommended:

- Nobody can join a Club that is taken down.
- Its memberships are kept, but do not count toward a player's 10 and are left out of the player's own list, with nothing said.
- A player can still leave it by its OPEN Code.
- Putting it back restores its memberships, even when that takes a player past 10. They cannot join another Club until they are under the limit.

### Handing a Club over to its real owner

Decided by the maintainer with issue #927. The steps and the emails are in [`docs/runbooks/club-handover.md`](../runbooks/club-handover.md).

- Only staff decide. The change is made by staff in the admin, or in the app by a current admin who agrees. A Club made to mislead people is taken down, and one made in good faith is handed over.
- Proof is an email from an address at the club's own domain, or a code from OPEN that the Club itself posts on its website or official social account. For a club with neither, it is a document that names both the club and the person, with everything else blacked out. Without proof, nothing changes unless the current admin agrees.
- The current admin has 14 days from OPEN's email. After that, staff decide on the proof. An admin added after that email gets no new period when there is proof.
- If the current admin objects, staff ask them for the same proof and decide. If neither side can prove it, nothing changes.
- The current admin stays an admin only if the owner agrees. Their membership stays either way.
- Clubs are not merged (ADR 0055). An owner who already made a second Club picks one.
- Neither side learns who the other is from OPEN's emails, unless the person who asks allows it, and OPEN never says whether anybody reported the Club.
- The proof is deleted 90 days after the decision.
- A handover does not verify the Club, and changes no match and no rating.

## Consequences

- An Event created, or a result of an Event submitted, at the same moment as a take down may still name the Club, as with a removed grant (ADR 0055).
- A player who saves another home club, or none, while theirs is taken down has replaced it. Putting the Club back does not change that. The player's own profile reads null meanwhile, so an app sends `home_club` only when the player changed it.
- A verified Organizer that runs an Event at a Club that is taken down cannot add results to it until the Club is put back. A moderator should look at the Club's Events first.
- A Club cannot be deleted while a report of it is stored, open or closed (`PROTECT`). A report goes only when its reporter's Account is deleted. An admin of a Club cannot delete it in OPEN's admin, reported or not, so the refusal tells them nothing.
- A moderator's typed reason is stored in the audit log for good, so it must not hold the Club's name. The admin says so, but cannot check it.
- The name of a Club that is taken down still shows on recorded matches. Rename it as well when the name itself is the problem.

## Alternatives considered

- **Hiding a Club from its own admins too.** Refused: the email already tells them, and they would have no way to see its state.
- **Merging a duplicate into the real Club.** Not here. ADR 0055 says why it is hard with recorded matches.
- **Removing the Club's grants and home clubs on a take down.** Refused: a mistake could not be undone.
- **Taking a page down after a number of reports.** Refused: anyone could then remove a Club by asking friends to report it.
- **Letting existing Events keep taking results.** Refused: a Club that pretends to be another one would keep its name on new matches.
