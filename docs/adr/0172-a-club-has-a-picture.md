# 0172. A Club has a picture

- Status: Proposed
- Date: 2026-12-28
- Amended by: [ADR 0174](0174-finished-features-have-no-switch.md) (2026-12-28, #900: `CLUB_PICTURES_ENABLED` is gone and Club pictures are always on; with DEBUG off and none of the storage variables set, the app now starts and refuses every picture call)

This is the decision record for issue #885. It extends [ADR 0107](0107-profile-pictures-behind-a-setting.md) to Clubs. It amends [ADR 0009](0009-personal-data.md) (a Club's picture is treated as personal data), [ADR 0029](0029-moderator-review-in-the-admin.md) (the `Moderator` group also reviews Club pictures), [ADR 0030](0030-api-throttling.md) (two more day limits), [ADR 0048](0048-account-deletion.md) (deletion removes the Account's Club Picture Reports), [ADR 0051](0051-player-data-export.md) (the export lists them), [ADR 0055](0055-club-self-service.md) (a Club's profile has a picture), [ADR 0057](0057-organizer-and-club-admin-security.md) (two more security notices), and [ADR 0171](0171-players-report-clubs-and-moderators-act-on-them.md) (what a take down does to the picture).

## Context

A Club's page shows a name, a city, and a region. OPEN already takes, checks, stores, and moderates pictures for players (ADR 0107), so a Club's picture can reuse all of that. Two things differ. A Club's picture belongs to a group, not to the person who uploads it, and it can show people who never agreed to be in it, players aged 13 to 17 included.

## Decision

### The picture

- One square picture per Club. A Club admin with MFA uploads, replaces, or removes it. There is no recent two-factor step: the picture does not change who may act for the Club.
- Every signed-in Account that can read the Club can see it. There is no public address, and no partner operation, webhook, or player's profile carries it.
- The upload is checked and rebuilt exactly as a player's (ADR 0107), and stored in the same place, with the same random keys, deletion queue, and daily sweep. A stored object is kept while a Player or a Club names its key.
- The operation's text asks for a logo or a photo of the place, not of people. OPEN cannot check that, so the picture is **treated as personal data**: the storage is private, and Audit Events name the field `picture`, never its key, version, or address.
- The picture **belongs to the Club**. It stays when its uploader deletes their Account, and when the Club has no admin left. Only the audit log says who uploaded it.

### Its own switch

`CLUB_PICTURES_ENABLED` turns Club pictures on. It is off in production until someone sets it. Unset, it is on only with DEBUG on. It is separate from `PROFILE_PICTURES_ENABLED`, which is already on in production: following that one would show Club pictures as soon as a release deploys, before the Privacy Policy describes them.

While it is off, `picture` is null, the picture's address answers 404, and an upload or a report answers 403. Every removal, the deletion task, the sweep, and a moderator's review keep working.

To turn it on in production: publish the Privacy Policy that describes Club pictures, then set `CLUB_PICTURES_ENABLED=true` in the app's variables. It uses the bucket that profile pictures already have, and the app refuses to start without one.

### Reports

- Any active Account with a Player reports a picture it can see, at `POST /api/v1/clubs/{code}/picture/reports`. An Account has one open report per Club.
- The reasons are `sexual_content`, `violence_or_hate`, `not_this_club`, `shows_a_person`, and `other`, with no free text. `shows_a_person` is new: it is how somebody in the photo, or their parent, asks for its removal.
- Replacing or removing the picture closes no report, so an admin cannot dodge one.
- Nothing tells the Club's admins that a report exists, or who made it.
- They are their own model, `clubs.ClubPictureReport`, apart from Club Reports: a take down closes Club Reports, but leaves these open, since a put back would show the picture again.

### What a moderator does

A moderator is the one of ADR 0171: `clubs.moderate_club`, and no Club Role at that Club. A moderator who has one sees no report on it and cannot act.

Through an open report, in the admin, a moderator sees the Club's current picture, removes it, or removes it and blocks further uploads. With no picture now, a block alone still works. Each closes every open picture report on the Club. A moderator can also close a report with a typed reason and no removal.

The Club's admins get one security notice of a removal, which says whether uploads are blocked too and nothing about a report. A block with no picture sends none.

Nothing here lifts a block.

### Refusals

An upload to a Club that is taken down gets 409 `club_taken_down`, and to one whose uploads are blocked 409 `picture_upload_blocked`, both only after the admin check. A player's own block is a 403, but every refusal about a Club's state is a coded 409.

While a Club is taken down, everyone but its own admins gets the 404 of an unknown Club for its picture and for a report of it. Its admins still see the picture and can remove it. It stays stored, and shows again after a put back.

### Limits

Uploads and reports have day limits of their own per Account: `API_CLUB_PICTURE_THROTTLE_PER_DAY` (default 10) and `API_CLUB_PICTURE_REPORT_THROTTLE_PER_DAY` (default 5).

## Consequences

- **A rollback can delete Club pictures.** A release without this change knows only players' keys. If its daily sweep runs even once, it deletes every Club picture stored more than a day earlier. So once Club pictures are on, a rollback past this change must be over before the next sweep (04:50 UTC). After the roll forward the Clubs still name the deleted files, so `picture` gives addresses that answer 404 until an admin uploads or removes the picture.
- There is no automated scanning, as for players. A picture shows until someone reports it.
- A Club cannot be deleted while a picture report of it is stored, open or closed (`PROTECT`), as with Club Reports.
- Once a Club is deleted, its picture is deleted by the sweep within about a day.
- A moderator's typed close reason stays in the audit log for good.

## Alternatives considered

- **Use the profile picture switch.** Refused for the reason above.
- **One kind of report for the Club and its picture.** Refused: the reasons and the answers differ, and a take down would close reports of a picture that comes back.
- **Delete the picture with its uploader's Account.** Refused: the Club would lose its logo when an admin leaves OPEN. A person in the photo can report it.
- **A public address.** Refused: a photo can show people, and a removal must take effect at once.
- **A banner, or several pictures.** Not here: issue #885 asks for one picture.
