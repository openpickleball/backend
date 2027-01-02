# 0009. Personal data: what OPEN collects and how it is protected

- Status: Accepted
- Amended by: [ADR 0019](0019-gender-division-required-at-signup.md) (gender division required for every new Player), [ADR 0020](0020-signup-age-check.md) (the app asks for the email and password before the age, and checks the age before it takes a name or a location), [ADR 0022](0022-name-and-place-at-signup.md) (signup takes the first and last name, stored as the legal name and starting display name, and an optional city and region), [ADR 0023](0023-birth-and-division-set-once.md) (the birth year and month and the gender division are set once, when the Player is created), [ADR 0026](0026-legal-agreements-at-signup.md) (signup records the version of each legal agreement an Account accepted, and when), [ADR 0031](0031-rating-lookup-and-history.md) (the current Ratings of a player aged 13 to 17 start hidden behind a privacy setting the player cannot widen before 18), [ADR 0046](0046-encrypt-personal-data-fields.md) (legal name, birth year and month, and gender division are encrypted, and staff see them only through an audited reveal), [ADR 0048](0048-account-deletion.md) (how Account deletion removes the data, and what a kept Player and Account hold), [ADR 0051](0051-player-data-export.md) (the data export is stored encrypted in the database, its link lasts 24 hours, and what it holds and leaves out), [ADR 0059](0059-moderator-removal-of-an-under-13-player.md) (a moderator with `players.remove_underage_player` removes an under-13 player's personal data with Account deletion's steps), [ADR 0062](0062-display-name-from-signup-names.md) (the legal name and the first and last name are set once, at create; the display name is built from the names and a `name_format` privacy setting, and the player cannot change either name)
- Amended by: issue #157, 2026-11-29 (the home club, and the first and last name from ADR 0062, are identifying personal data fields)
- Amended by: issue #66, 2026-12-08 (runtime logs are kept at most 30 days, not exactly 30, and are not forwarded to an outside provider)
- Amended by: [ADR 0183](0183-application-logs-go-to-sentry-from-the-pilot.md) (#956: Sentry is accepted as the one outside provider for runtime logs, off until the pilot opens)
- Amended by: [ADR 0080](0080-profile-age-group-and-gender-division.md) (a player's profile shows signed-in Accounts an age group, from the bands `18+`, `35+`, `50+`, and `65+`, and the gender division, each behind its own privacy setting)
- Amended by: [ADR 0018](0018-player-search-by-display-name.md), amendment for issue #323 (a player aged 13 to 17 cannot widen the city and region setting before 18, and starts out of player search)
- Amended by: [ADR 0074](0074-player-rankings.md) and [ADR 0077](0077-leaving-rankings.md) (player rankings show signed-in Accounts the OPEN Code, display name, and established rating of players who show their current Ratings, an area ranking shows who lives in a region or city, and a men's or women's doubles ranking shows divisions in bulk; three privacy settings let a player leave them)
- Amended by: [ADR 0018](0018-player-search-by-display-name.md), amendment for issue #383 (player search results show signed-in Accounts the city and region and the current singles and doubles ratings, each behind the player's own setting for it)
- Amended by: [ADR 0094](0094-keep-signup-details-until-the-player-exists.md) (a new Account's signup details are kept, encrypted, in a `players.SignupHold` row until the Player exists, at most 30 days)
- Date: 2026-11-14
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: confirmed matches, rating history, and current ratings are always shown to signed-in Accounts, players aged 13 to 17 included; their other settings keep their defaults and locks, and partner sharing is unchanged)
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: no ranking lists men's or women's doubles any more, so no ranking shows gender divisions in bulk; `division_ranking_visibility` is deprecated)
- Amended by: [ADR 0107](0107-profile-pictures-behind-a-setting.md) (#169: a player's profile picture is an identifying personal data field, shown to signed-in Accounts behind `picture_visibility`, never to partners, and never uploaded before 18)
- Amended by: [ADR 0119](0119-no-derived-legal-name.md) (no legal name, stored or derived: the first and last name serve identity checks and Organizer verification, and only the player and the audited reveal see them)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: players aged 13 to 17 are shared with partners like adults, outside their privacy settings; a Player under 13 or with a removed birth year and month still is not)
- Amended by: [ADR 0132](0132-a-players-age-and-what-partners-see.md) (#563: a profile shows signed-in Accounts the age of a player 18 or over and the one age group, `50+`, behind `age_group_visibility`; a partner reads the age and gender division of a player, aged 13 to 17 included, only with that player's own Log in with OPEN token holding `eligibility:read`)
- Amended by: [ADR 0140](0140-public-rating-card.md) (#96: an adult can turn on a public rating card, which shows anyone their OPEN Code and their singles and doubles ratings)
- Amended by: [ADR 0144](0144-de-identified-engine-dataset.md) (#485: match results are also used to test and improve the rating engine and the rating spec, from de-identified copies that approved volunteers hold for at most 90 days)
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: `public_card` goes; a Linked App with `ratings:read` can show the player's rating card, with their ratings, to whoever the app lets see it, with no OPEN sign-in, players aged 13 to 17 included)
- Amended by: [ADR 0150](0150-no-external-ratings.md) (#746: no External ID or external rating is ever stored for a player)
- Amended by: [ADR 0018](0018-player-search-by-display-name.md), amendment for issue #384 (player search can list the players in a region or city, with no name needed, only players who are in search and show their city and region)
- Amended by: [ADR 0153](0153-rules-for-community-stats.md) (#720: community stats use the birth year, gender division, and region of adults who show them, in groups only; the birth year and month are also read to leave out anyone under 18; the charts by age and by gender division are built, #733, and the state chart, which uses the region, is not yet)
- Amended by: [ADR 0157](0157-evaluation-export.md) (#789: the maintainer keeps private files of counted matches, with OPEN Codes and real dates, to evaluate the ratings; built, and the Privacy Policy describes it since version 29, with the players' estimated ratings in a scoring export since version 32; no export may run yet, see its runbook)
- Amended by: [ADR 0150](0150-no-external-ratings.md), note for issue #862 (a player may give their own estimated rating at signup, stored with the time given; it is not an identifying field)
- Amended by: [ADR 0172](0172-a-club-has-a-picture.md) (#885: a Club's picture is treated as identifying personal data: it can show people. It belongs to the Club, so it stays when its uploader's Account is deleted)
- Amended by: [ADR 0173](0173-players-join-clubs.md) (#884: which Clubs a player is in is identifying personal data, and a Club's member list shows it to signed-in Accounts while the player's settings allow it, which a player aged 13 to 17 cannot do before 18)
- Amended by: [ADR 0175](0175-a-club-ranks-its-members.md) (#886: a Club's ranking shows signed-in Accounts the members with an established rating, so also that they are in the Club, while the player's ranking, Club, and search settings all allow it)
- Amended by: [ADR 0176](0176-a-club-lists-its-matches.md) (#887: a Club's match list shows signed-in Accounts who played in the matches that name the Club, and when, only for matches in which every player shows their Clubs and is 18 or older; the birth year and month are read to check that)
- Amended by: [ADR 0177](0177-a-clubs-match-list-has-its-events-matches.md) (#905: that list also has the matches of the Events the Club shows, such as those from an Organizer's results file, under the same rule for the players)

## Context

OPEN never charges players, so it stores no payment data (issue #93). It still needs a name, an age for age divisions and the 13-and-older rule, a gender division, and a city. A full name, birthdate, gender, and city together are what identity thieves want.

These choices are hard to change once players exist. So they are fixed before the first Player migration (#19).

ADR 0002 already decided two things. There are no unclaimed Player records: every Player is created by its own Account. And there is no opt-out: once Ratings are published, the display name and current Ratings of an active Account's Player are visible to every signed-in Account.

## Decision

### Principle

- Collect a field only for a stated feature need.
- Every personal data field is listed in [`docs/privacy/personal-data-inventory.md`](../privacy/personal-data-inventory.md), with its purpose, who can see it, retention, and whether it is encrypted.
- A pull request that adds a personal data field updates the inventory in the same pull request.
- Adding a field this record says OPEN will not collect needs a new ADR.

### Fields for a Player

Only the player sets these, on their own Player. No Organizer, Partner, CSV upload, or moderator sets them. A moderator may only remove them (#114, #116).

- **Display name.** Required. Visible as ADR 0002 sets out: once Ratings are published, the display name of a Player whose Account is active is visible to every signed-in Account, players aged 13 to 17 included. Partners see it too, except for players aged 13 to 17 (below). Not encrypted: it is public within OPEN.
- **Legal name.** Optional. The player adds it when an identity check or Organizer verification needs it. Seen by the player, and by staff whose role needs it, with an Audit Event each time (ADR 0046). Encrypted at the field level (ADR 0046). Never returned by any API except to the player themselves (their own profile and data export, #39).
- **Birth year and birth month.** Required to create a Player. Never the day. Seen by the player, and by staff whose role needs it, with an Audit Event (ADR 0046). Encrypted (ADR 0046). Never shown to others and never returned to Partners. Others see an Age Group instead (below).
- **Gender division.** Men's, women's, or empty. Optional. Used for the men's and women's doubles Rating Formats (`doubles_men`, `doubles_women`) and for mixed doubles eligibility (`mixed_doubles`). There is no raw gender field. Who may enter which division is a governance and event rule, not a backend rule. A Rating in `doubles_men` or `doubles_women`, shown under ADR 0002, reveals the division. This is accepted. The field itself is encrypted (ADR 0046) and is not shown as a profile field.
- **City and region.** Optional. It helps signed-in players tell apart players with the same display name, and find players near them. No street address, postcode, or exact location. A profile detail under the player's privacy settings (#19). Not encrypted.
- **Profile picture.** Optional, and only from age 18, while profile pictures are on (ADR 0107). Stored as two square WebP images rebuilt from the pixels, with no metadata, in a private bucket under a random key; the original file is never kept. Shown to signed-in Accounts behind the player's `picture_visibility` setting, never to Partners. Removed by the player, by a moderator, or by Account deletion. Not encrypted (ADR 0107).

### Age

- **Age Group.** A band derived from birth year and month, shown instead of them wherever an age matters to others. The bands follow the age divisions events use. The issue that first shows one defines them. A band never reveals the birth year or month.
- **End-of-month rule.** Wherever an age limit decides something, treat the player as born on the last day of their birth month. Example with made-up values: birth month May 2013 counts as born 31 May 2013, so the player turns 13 on 31 May 2026. Any error leans toward the younger, more protected answer.

### Players must be 13 or older

- Every path that creates a Player applies the 13-and-older rule by the end-of-month rule. It refuses anyone under 13 and keeps nothing from the attempt (#114).
- Signup asks for birth year and month first, on a neutral screen that does not hint at the limit. The age the signup screen collects is the one stored on the Player. Until the Player exists, the signup age may be held only in the signup session, on the server. It is deleted when the Player is created or the session ends. #114 decides the mechanics. (ADR 0094: the details are also kept, encrypted, in a `players.SignupHold` row for the new Account, at most 30 days.)
- Under-13 players are out of scope. US COPPA would require verifiable parental consent, separate consent for partner sharing, parent review and deletion rights, and legal review. The email-only consent method does not apply, since OPEN shows ratings to every signed-in Account and shares them with Partners.
- Parent-managed child profiles may come in a later milestone, with legal counsel, through a new ADR.
- Organizer CSV uploads name every player by OPEN player ID, which only a player 13 or older can have, so they ask for no age confirmation. They first carried the Organizer's confirmation that every player is 13 or older (#71); #565 dropped it as redundant.
- A player found to be under 13 has their personal data removed by a moderator. Their Matches stay in the Ledger without it (#114).

### Players aged 13 to 17

- Their display name and current Ratings stay visible to signed-in Accounts (ADR 0002).
- Their other profile details (city and region, match history, rating history, stats, home club) start at the most restrictive privacy setting #19 offers. The player can widen them, except the city and region, which the player cannot widen before 18 (ADR 0018, amended for issue #323).
- They are left out of all partner sharing until they turn 18. Partner API responses, batch lookups, webhooks, and Log in with OPEN authorizations never carry their data (#32, #75, #83, #85).
- Matches a Partner submits that name them still count. Only the response withholds their identity and Rating (#32).
- At 18 (by the end-of-month rule) their privacy settings stay as they are. They only become eligible for partner sharing.

### Unknown age

- A live Player always has a birth year and month. A Player cannot be created without them.
- An Account with no Player (for example a staff Account made with `createsuperuser`) stores no age on the Account row and holds no Player data.
- ADR 0002 removed unclaimed players, so unknown ages from organizer uploads never arise.
- A Player loses its birth year and month only by removal: when its Account is deleted (#116), or when a moderator removes an under-13 player's personal data (#114). Such a Player is excluded from all partner sharing, permanently.
- When #114 or #116 removes a required field (display name, birth year and month), that issue decides how the Player is shown.

### Account data

- **Email address.** The login (ADR 0003). Seen by the player, and by staff whose role needs it. Never returned by any API except to the Account itself. Not encrypted, because login lookups and the case-insensitive unique constraint compare it (ADR 0003). Protected by access control, and by the rule that it never appears in logs or error reports (#65, #66).
- **Password.** Only Django's salted hash is stored.

### Identifying personal data fields

The identifying personal data fields are the email address, display name, legal name, first and last name (ADR 0062), birth year and month, gender division, city and region, home club (#157), the profile picture (ADR 0107), an Organizer's name, which may be a person's (#20), External IDs (#49), and platform player IDs (#82). The set holds every field that names, ages, locates, or points to the person outside OPEN, since any of them in an old Audit Event would re-identify a deleted Player. Rules in this record that name this set apply only to the set. Account deletion is wider and removes all personal data (Retention). All personal data, identifying or not, is listed in the inventory. Audit Events may record the values of other personal data: Ratings and Matches (ADR 0007), permissions, privacy settings (#19's privacy change audit task), and Organizer verification (#20: when, and which Account verified).

### What OPEN does not collect

- Payment data, such as cards and billing addresses. OPEN never charges (charter).
- Street address, postcode, or exact location.
- Full birthdate (the day).
- Raw gender identity.
- Phone number, unless a later ADR adds it.

### Where personal data must not appear

- Logs, error reports, and traces (#65, #66).
- Celery task arguments and return values (`CLAUDE.md`, Settings).
- API error messages (`CLAUDE.md`, API).
- Fixtures, seed data, and factories, beyond made-up Faker data (hard rule 1).
- Audit Event `before`, `after`, and `reason` values, for the identifying personal data fields. An Audit Event about an identifying personal data field records the field's name, never its old or new value.
- Partner APIs, webhooks, and OpenAPI examples never include legal name, birth year, or birth month (#115). The seed command (#41) sets only made-up values for them.

### Retention

Personal data stays while the Account exists. There is no automatic deletion of active or inactive Accounts.

- A refused under-13 attempt to create a Player keeps nothing.
- Deleting an Account removes all of its personal data from the live database at once, and ends and deletes its sessions (#116), except what this list names. What stays, and why:
  - The Player, with its OPEN Code, Matches, and Ratings (the Ledger, ADR 0002, hard rule 3).
  - Audit Events, which are append-only (ADR 0007) and never hold an identifying field's value (the audit rule in this record).
  - For an Account that has acted, its row with the identifying fields cleared (`PROTECT`, ADR 0007), and the links that point to it, such as `clubs.Organizer.verified_by`.
  - None of these keeps a name, email, or age.
- Everything else the inventory lists for that Account or Player goes, with two exceptions below: uploaded results files age out within 30 days, and copies held by outside processors follow #35. Examples of what goes: home club, privacy settings, Organizer memberships and Club Roles, the name of an Organizer that is that person, External ID and external rating (#49), platform player IDs (#82), email addresses, MFA authenticators, and Log in with OPEN grants.
- Deleting platform player IDs at Account deletion settles the #82 half of ADR 0002's open question on whether new Matches can name a deleted Player. The OPEN Code half stays with #116.
- An uploaded CSV results file is deleted within 30 days of processing (#71). Its results live on in the Ledger. The 30 days let the Organizer review the validation report. Because the file is gone within 30 days, Account deletion does not scrub players from stored files.
- Copies held by outside processors, such as the email provider (#35), follow that provider's retention. #35 records it and keeps it as short as the provider allows.
- Emails about handing a Club over to its real owner, and the proof in them, are deleted 90 days after the decision (#927, [steps](../runbooks/club-handover.md)).
- A player found to be under 13: a moderator removes their personal data the same way (#114).
- Backups age deleted personal data out within 30 days (#67). [ADR 0089](0089-off-platform-backups-pull-model.md) sets it: managed backups are kept seven days, and the off-platform copy is deleted 29 days after it is written, with versioning off.
- Logs (#66) hold no personal data. Runtime logs are kept at most 30 days. App Platform keeps them only until the next deployment. From the day the pilot opens, a copy of the app's log lines also goes to Sentry, which keeps it 30 days ([ADR 0183](0183-application-logs-go-to-sentry-from-the-pilot.md)). Sentry is the only outside provider for logs. Build and deploy logs are DigitalOcean's record of each build and deploy, not the app's runtime logs, and DigitalOcean keeps them 90 days. Evidence for an incident comes from the audit log, Sentry's error reports, and, once they are on, Sentry's logs. Another provider for logs would be reviewed as a processor first.
- Error reports (#65) hold no personal data and are kept 30 days.
- Audit Events are kept indefinitely (they are append-only, ADR 0007). They never hold the value of an identifying personal data field.
- Expired sessions are removed by a scheduled task (#116). Deleting an Account also deletes its sessions (#116).
- A data export file (#39) is deleted when its download link expires, or at Account deletion, whichever comes first.

## Consequences

- #19 adds the Player fields above, its privacy settings, and its OPEN Code, and no other personal data field. It drops nothing beyond what ADR 0002 dropped. `Player.__str__` returns the Player's OPEN Code (see the admin log rule below). Its privacy settings need a most-restrictive level for players aged 13 to 17.
- #114 builds the age screen, the 13-and-older refusal, the end-of-month rule, and the removal of an under-13 player's personal data. Its task "Players aged 13 to 17 start with profile visibility set to private" means the other profile details only (ADR 0002).
- #115 encrypts legal name, birth year and month, and gender division ("gender" in #115 means the gender division). It audits staff access, and adds the check that every personal data field is in the inventory. Its task "the seed command (#41) never includes these fields" now means the seed command sets only made-up values for them, since a Player needs a birth year and month.
- #116 deletes all personal data on Account deletion and runs the session cleanup. Its criterion "no personal data about the player remains" means all personal data except the "What stays" list and the exceptions in Retention (uploaded results files and outside processors' copies). It has no unclaimed records to age out (ADR 0002) and no inactivity deletion to run. `AuditEvent.actor_user` uses `PROTECT` (ADR 0007), so an Account that has acted is kept as a deactivated row with its identifying fields cleared. Any other Account row may be deleted. #116 decides the mechanics.
- #67 sets backup retention so deleted personal data is gone from backups within 30 days. ADR 0089 does.
- #39's export includes every field in the inventory that belongs to the player.
- #71 deletes each raw uploaded CSV results file within 30 days of processing, so Account deletion needs no per-player scrubbing of files.
- Every planned personal data field goes in the inventory when it lands.
- No model's `__str__` returns an identifying field, so Django's admin log (`django.contrib.admin.models.LogEntry.object_repr`) and admin messages never hold one. For example, `Player.__str__` returns the OPEN Code.
- `accounts.User.__str__` returns the email address today (`self.email`). This is the known exception. #116 clears every admin log entry tied to the deleted Account: its own, and any for a record that belongs to it.
- allauth's `EmailAddress` returns the email address from `__str__`. #30 unregistered its admin, so the admin log never holds it.
- Partner integrations cannot look up or receive data about players aged 13 to 17 until they turn 18. Matches a Partner submits that name them still count (#32).
- The age bands are not fixed here.

## Alternatives considered

- **Full birthdate.** The day adds little for divisions or the age limits, and it is what makes a birthdate useful for identity fraud.
- **Birth year only.** Up to a year of error at the 13 and 18 limits.
- **Under-13 players with parental consent now.** COPPA consent, partner-sharing consent, and legal review are out of reach at launch.
- **A raw gender field plus a derived division.** More sensitive data to protect, for no feature need.
- **Treating an unknown age as 13 to 17, or as an adult.** Rejected in favor of requiring birth year and month before a Player exists, so a live Player never has an unknown age. A Player whose birth year and month were removed is excluded from all partner sharing, the most protected answer.
- **Deleting inactive Accounts after a fixed period.** More machinery, and a risk of surprising players. A player can delete their Account at any time.
- **Encrypting the email address.** Login lookups and the case-insensitive unique constraint compare it (ADR 0003).
