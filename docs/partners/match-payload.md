# Match payload: the open submission format, version 1

This page describes the one schema a partner uses to send OPEN a match (#80). A platform, a club system, or a tournament tool sends this payload. The schema is `MatchSubmissionIn` in the OpenAPI document (`openapi/openapi.json`). The successful response is `SubmittedMatchOut`, and a bulk request's failed item is `SubmissionFailureOut`.

The code is `apps/matches/submission_format.py`. This page and that module change together.

The single endpoint (#32) is live at `POST /api/v1/partner/matches`, with reads, corrections, and voids of your own matches (see "Endpoints" below). The bulk endpoint (#72) is live at `POST /api/v1/partner/matches/bulk` (see "Bulk requests" below), with a check of a bulk request that records nothing at `POST /api/v1/partner/matches/bulk/check` (#296, see "Checking a bulk request" below). The partner docs site (#184) publishes this format as an API specification under Apache-2.0, apart from the integration guides it holds for the owner's sign-off.

## Version

This is version 1 of the format. The API path version, `/api/v1/`, carries it. A breaking change gets a new version. OPEN never changes what an existing field means. A new optional field is not a breaking change. The format is in the partner contract, and the [versioning and deprecation policy](../adr/0121-partner-api-versioning-and-deprecation.md) says when that promise starts.

## One schema, three paths

Every way a partner sends a match uses the same fields and the same rules, and the bulk check applies them without recording anything:

- The single submission endpoint (#32) takes one `MatchSubmissionIn`.
- The bulk endpoint (#72) takes a list of them and reports each one that fails as a `SubmissionFailureOut`. Its check (#296) takes the same list and reports the same failures without recording anything.
- The CSV upload (#71) is a column layout for the same fields. See "CSV columns" below and `docs/csv-format.md`.

All three record each match through the same service, so the same score checks apply everywhere. The bulk check runs that service's checks without recording. There is no second set of rules for any path.

## Fields

| Field | Type | Required | Default | Rules |
| --- | --- | --- | --- | --- |
| `external_id` | string | Yes | none | Your own ID for the match. 1 to 128 characters, with no control character and no space at either end. Unique per partner application. |
| `event` | string or null | Yes, unless approved to submit directly | null | The Event's OPEN Code, such as `E-3W1Y-K8BB`. The Event must belong to the verified Organizer you submit for. Leave it out, or send null, only for a match with no Event (see "Matches with no Event"). |
| `club` | string or null | No | null | A Club's OPEN Code. The Club must have granted the Event's Organizer the right to name it. An empty string is an unknown Club: leave `club` out or send null for none. On a match with no Event, the Club must have granted your application (see "Naming a Club"). A Club that is not available now, because an OPEN moderator took its page down, is refused: with an Event, as an unknown Club (422 `unknown_club`), and with no Event, with 403 `forbidden`. |
| `played_on` | string | Yes | none | The date played, as `YYYY-MM-DD`. Not in the future, at most 30 days before today in UTC (see "How old a match may be"), and within the Event's dates when there is an Event. |
| `played_at` | string or null | No | null | The time the match started, in local time, with the UTC offset of the place, such as `2026-06-01T18:30-05:00`. Its date must be `played_on` (see "Start time"). |
| `location` | string | No | `""` | A place's name, such as a court or park. At most 200 characters. Never a street address. |
| `format` | string | Yes | none | `singles` or `doubles`. |
| `scoring_type` | string or null | No | `side_out` | `side_out` or `rally`. |
| `best_of` | integer or null | No | inferred | 1, 3, or 5. Left out, OPEN works it out from the games. |
| `game_target` | integer or null | No | 11 | 11, 15, or 21. One target for the whole match. |
| `win_by` | integer or null | No | 2 | 1 or 2. The margin a game is won by, for the whole match. |
| `score_cap` | integer or null | No | null | A score above `game_target` where a game ends whatever the margin, such as 15 for games to 11. Null for no cap. |
| `team_a` | list of player references | Yes | none | One player for singles, two for doubles. More than 10 entries are refused. |
| `team_b` | list of player references | Yes | none | The same as `team_a`. |
| `games` | list of game scores | Yes | none | Each item is `{"team_a": <points>, "team_b": <points>}`, in order of play. 1 to 5 games. More than 20 entries are refused. |
| `event_label` | string | No | `""` | A short label, such as a round. At most 200 characters. |
| `bracket_label` | string | No | `""` | A bracket or division name. At most 200 characters. |
| `match_type` | string or null | Only with no Event | null | `tournament`, `league`, or `rec_verified`. Required for a match with no Event. Refused with an `event`: the Event's kind sets the type. |

OPEN ignores any other key. You can send your existing payload's extra keys, and OPEN reads none of them.

## How old a match may be

Send each match within 30 days of the date it was played (#594). A match played more than 30 days before today, by the UTC date, is refused with a 422, code `too_old` on `played_on`. A match played exactly 30 days ago is accepted. This holds with and without an Event, for single and bulk submissions and for the bulk check, whatever the Event's dates. So send a long Event's matches as they are played, not when it ends.

A correction may always keep the match's date, however old. It may change the date only to one that OPEN would have accepted when it first recorded the match (see "Corrections").

The dates in the examples on this page are examples. Use the date your match was played.

## Start time

`played_at` is optional. Send it when you know when each match started. It tells OPEN the order of the matches of one day.

- **Form.** `YYYY-MM-DDTHH:MM`, then the UTC offset as `+HH:MM` or `-HH:MM`, such as `2026-06-01T18:30-05:00`. The `T` is a capital letter. You may add seconds, and a fraction of a second of up to 9 digits. OPEN keeps 6 of them. The offset is from `-12:00` to `+14:00`.
- **Local time, never UTC.** Send the time on a clock at the place, and the offset of that place on that day. If your system stores times in UTC, convert them first. OPEN refuses a time that ends in `Z` or `-00:00`, because it does not say where the match was played. OPEN accepts `+00:00` as the offset of the place, so never send it for a UTC time: OPEN then stores the wrong local time. The date can come out wrong too.
- **Same date.** The date in `played_at` must be `played_on`. A match that starts at 23:30 and ends after midnight is played on the day it started.

### What the start time does to the order

The order in which OPEN plays a day's matches can change the players' ratings. Within one day, OPEN plays them like this:

1. First, the matches with no start time. OPEN does not know their real order. The order you send them in, or list them in a bulk request, does not set it.
2. Then the matches with a start time, from the earliest to the latest.

So a day where only some matches have a time can be in the wrong order: a match in the evening with no time comes before a match in the morning that has one. Send the start time for all of a day's matches, or for none of them.

Ratings first change as matches arrive, and the order within a day takes effect at the next full recalculation.

### What it does not do

- It does not tell two matches apart. Your `external_id` does (see "Two matches on one day"). A submission that is refused as a duplicate does not add its time to the match OPEN already has. If your application sent that match, correct it instead.
- No partner response shows it. Keep your own copy. The players of the match find it in their own data export.

## Player references

Each entry in `team_a` and `team_b` names one player with exactly one of these keys:

- `code`: the player's OPEN Code, such as `P-Z06Z-RMX0`. Case, spaces, and hyphens do not matter, and the `P-` prefix may be left out.
- `platform_player_id`: your own ID for the player, 1 to 128 characters, with no control character and no space at either end. It finds a player through one of two kinds of link. A player who linked their own account through Log in with OPEN (#75) is found for every Event your application may submit for; your application records that link with `PUT /api/v1/me/platform-link` and the player's token. Otherwise a member of the verified Organizer that runs the Event makes and confirms a link (#82), for an application that Organizer owns or granted, and a link made by another Organizer does not count for this Event. When a player's own link and an Organizer's link give your ID to different players, the player's own link wins and the Organizer's link no longer counts. An ID with no such confirmed link fails with `unmapped_player`, and the error names the reference by its place, such as `body.team_b.0`, never by your ID.

An entry with both keys, or neither, is refused.

On a match with no Event, a `platform_player_id` finds only a player who linked their own account to your application through Log in with OPEN. An Organizer's link never counts there, even a confirmed one: the ID fails with `unmapped_player`. You can always name a player by OPEN Code.

A name never finds or creates a player (decision F5). OPEN does not accept player names in this format.

## Matches with no Event

An application that OPEN's moderators approved to submit matches directly (ADR 0128) may send a match with no Event. Leave out `event` (or send null) and send `match_type`, one of `tournament`, `league`, or `rec_verified`, to say what kind of play it was. OPEN stores that label, and the rating engine weighs the match by it.

Your application decides which of its own users may submit. OPEN does not check each person, and it can suspend an application that sends bad results.

### Approval to submit directly

This approval is separate from your application's production approval, and it comes after it. Two different OPEN moderators give it. Your application needs a Scope Set that holds `matches:write` (`results_only` or `submitter`), and a name that is safe to show to players: not a person's name, and with no invisible or text direction characters.

To ask for it, open an issue at https://github.com/openpickleball/partner-docs/issues. Say what your application does and which kinds of matches it would send, and give its `client_id`. The issue is public: never put a client secret or any player's data in it.

The API has no read that shows the approval. To see whether your application has it, send one match with no Event and no `club` to `POST /api/v1/partner/matches/bulk/check`, which records nothing. An item that fails with `forbidden` means your application does not have the approval.

The approval ends when a moderator withdraws it, or narrows your application's Scope Set so that it no longer holds `matches:write`. Widening the Scope Set later does not bring it back: two moderators must approve it again.

If a moderator withdraws this approval, new matches with no Event get 403 `forbidden`, and corrections, voids, and vouches of the earlier ones get 404. You can still read them.

If a moderator narrows your Scope Set to `results_only`, you keep this approval and both match scopes, and lose the others: webhooks and rating reads with your application's own token stop. Players' tokens from Log in with OPEN do not change.

If a moderator narrows it to `read_only`, you lose more than this approval, because that set holds no match scope. A token you already have then gets 403 `insufficient_scope` on every match request: reads, new matches (with or without an Event), corrections, voids, and vouches. Asking `/oauth/token/` for a new token with a match scope gets 400 `invalid_scope`.

If your application is suspended or revoked, its tokens stop working, so every request gets 401.

In every case but a revocation, matches already recorded stay, pending ones included. While your application is suspended, players can still confirm your pending matches.

A revocation is permanent. It voids the matches with no Event that still wait for the players' confirmation: the pending ones, and the disputed ones that were still pending when the dispute began. Most are from your trial period. The others are the later ones the players had to confirm (see "After the trial period"). From then on no one can confirm them. The voids run in the background, so they can take a few minutes. Confirmed matches stay. One that is on hold as a possible duplicate counts if its hold ends. OPEN does not tell the players about these voids.

### A worked example

Get an access token with your client ID and secret:

```bash
curl -s -u <client_id>:<client_secret> -d grant_type=client_credentials -d "scope=matches:read matches:write" https://api.openpb.org/oauth/token/
```

Send the match to `POST /api/v1/partner/matches`, with the token in the `Authorization: Bearer` header and `Content-Type: application/json`:

```json
{
  "external_id": "ladder-2026-0417",
  "match_type": "league",
  "played_on": "2026-06-01",
  "location": "Made-up Park",
  "format": "singles",
  "team_a": [{"code": "P-Z06Z-RMX0"}],
  "team_b": [{"code": "P-4QT7-H2NZ"}],
  "games": [
    {"team_a": 11, "team_b": 7},
    {"team_a": 9, "team_b": 11},
    {"team_a": 11, "team_b": 5}
  ]
}
```

OPEN answers 201 with the match as it stored it:

```json
{
  "code": "M-7XK2-M9D3-T6QZ",
  "external_id": "ladder-2026-0417",
  "status": "pending",
  "held": false,
  "event": null,
  "club": null,
  "played_on": "2026-06-01",
  "location": "Made-up Park",
  "format": "singles",
  "scoring_type": "side_out",
  "best_of": 3,
  "game_target": 11,
  "win_by": 2,
  "score_cap": null,
  "team_a": [{"code": "P-Z06Z-RMX0", "platform_player_id": null}],
  "team_b": [{"code": "P-4QT7-H2NZ", "platform_player_id": null}],
  "games": [
    {"number": 1, "team_a": 11, "team_b": 7},
    {"number": 2, "team_a": 9, "team_b": 11},
    {"number": 3, "team_a": 11, "team_b": 5}
  ],
  "event_label": "",
  "bracket_label": "",
  "match_type": "league",
  "created_at": "2026-06-01T18:30:00Z",
  "correction": null
}
```

Keep the `code`. Read the match later with `GET /api/v1/partner/matches/{code}`: during your trial, its `status` becomes `confirmed` once a player on each team confirms it or an OPEN moderator releases it. After your trial, the answer above says `confirmed` at once, except for a match your players still have to confirm (see "After the trial period").

You can try this in the [partner sandbox](sandbox.md), whose application already has the approval.

### If you forget the Event

A match meant for an Event but sent without `event` is read as a match with no Event, so no error names `body.event`. The answer depends on your application and on the rest of the match. OPEN checks in this order, and the first case that fits answers:

1. Your application has no approval to submit directly, or the match names a `club` that has not granted your application or is not available now (see "Naming a Club"): 403 `forbidden`.
2. A player is named by a `platform_player_id` that only an Organizer linked: 422 `unmapped_player` on that player, such as `body.team_b.0`. Nothing mentions the match type.
3. Every player is found: 422 `match_type_required` on `body.match_type`. If you also sent a `match_type`, there is no error: OPEN records the match with no Event.

If you see one of these on a match for an Event, check first that you sent `event`.

### How OPEN treats these matches

- **Trial period.** Your application starts in a trial period when it gets this approval. During it, a match with no Event is recorded `pending`. It counts toward ratings once at least one player on each team confirms it in OPEN, or an OPEN moderator releases it. Your application cannot confirm it, and sending it again does not either. A pending match that no one confirms is voided, like any pending match, by the first daily run (03:00 UTC) after 30 days from when OPEN recorded it. An expired match usually cannot be sent again: by then it is more than 30 days past its date played (422 `too_old`).
- **After the trial period.** A new match with no Event is recorded `confirmed` and counts at once. Matches recorded during the trial period stay `pending` until they are confirmed, released, or voided when they expire. A few later ones are `pending` too. See "The trial period" and "After the trial period".
- **Telling the players.** OPEN asks the players of a match recorded during your trial period to confirm it. After the trial period, OPEN tells the players that a match was recorded, so they can dispute a wrong one. These go out in OPEN's notice emails and in the OPEN app. A player can turn off the email about a recorded match, never the notice in the app. They never name your application, so ask your users in your own app too. OPEN also tells them when the match is held as a possible duplicate, and when a player disputes it, it tells the players of the other team.
- **Club.** You may name a Club that granted your application, while the Club is available. Any other `club` gets 403 `forbidden` (see "Naming a Club").
- **Players.** Name each player by OPEN Code, or by your `platform_player_id` for a player who linked through Log in with OPEN (see "Player references").
- **Duplicates.** The rules for any match apply (see "Two matches on one day"). One thing differs: during your trial period, a match the players already reported themselves is a 409. After your trial period you can vouch for a held match (see "Vouching for a held match").
- **Disputes.** A player may dispute it. The players can withdraw the dispute, and one that nobody settles expires and the match is voided. After your trial period you can also end it, by voiding or correcting the match with a `reason`. You can never confirm a disputed match: a correction of one is `pending` until a player on each team confirms it. During your trial period, your correction or void gets 409 `conflict`.
- **Reads.** The reads show it with `event` null and your `match_type`. You can still read it after a moderator withdraws your approval to submit directly.
- **Changes.** You can correct or void it only while your application is still approved to submit directly. After a moderator withdraws the approval, both get 404. For a narrowed Scope Set, a suspension, or a revocation, see "Approval to submit directly". A correction keeps its `match_type`. During your trial period you cannot correct or void any match with no Event: both get 409 `conflict`, and the players can dispute a wrong one. After it, the correction of a confirmed match is `confirmed`, unless the players still have to confirm it (see "After the trial period").

### The trial period

The trial period starts when two moderators have approved your application to submit directly. It ends on its own, with no request from you, on the first daily check when all of these hold:

- at least 25 of the matches with no Event you recorded since the approval are confirmed, by their players or by a moderator's release;
- at least 30 days have passed since the approval;
- no match you sent with no Event is disputed;
- no match you sent with no Event is in an open possible duplicate hold.

OPEN may change the two numbers. The API has no read that shows the trial. A new match with no Event tells you: its `status` is `pending` during the trial period and `confirmed` after it, unless it repeats a match the players still have to confirm.

A suspension does not restart the trial period. If a moderator withdraws the approval, or narrows your Scope Set so that it ends, and two moderators approve your application again, a new trial period starts from zero.

The trial period covers only matches with no Event. A match for an Event follows its Organizer's own trial period.

### After the trial period

Your application is then trusted for new matches with no Event. Four things change:

- A new match is recorded `confirmed`.
- You can correct and void your matches with no Event.
- When the players reported the same match themselves and have not confirmed it, your match is recorded beside their report and counts. Their report never counts as well. If the report is disputed now, or replaced a disputed one, you get 409 `duplicate_match` instead.
- You can vouch for your matches that are held as possible duplicates.

Some matches still need the players. These are recorded `pending`, and OPEN asks the players to confirm them:

- a match from your trial period, until a player on each team confirms it or an OPEN moderator releases it;
- your correction of a match that was recorded `pending`, even if its players have confirmed it since, or of a disputed match;
- a match that repeats a match that was recorded `pending` (even if it is confirmed or voided now), a match that is disputed now, or a match that was voided after a player disputed it and did not withdraw. You may void a match from your trial period, but sending its result again does not make it count at once.

Only matches recorded during your trial period can be released by a moderator. The other ones count only when a player on each team confirms them.

A match repeats an earlier one of yours when it has the same players on the same date, whatever the scores or teams, or the same teams and scores on a date at most 30 days away. It does not matter whether the earlier match is voided, or which `external_id` you send. An earlier one of yours is a match you sent, with or without an Event, or a match the players reported that an earlier submission of yours confirmed. For an Event match, only one recorded during its Organizer's trial period, disputed now, or voided after a dispute matters here. While a match repeats an earlier one, it does not stand in for a match the players reported either: if they already reported that same match, you get 409 `duplicate_match` with no `existing_code`, and their report stays pending. So check `status` in each answer. A bulk answer does not show it: read the match.

### Vouching for a held match

`POST /api/v1/partner/matches/{code}/vouch` says that your match is a separate match, not a repeat of another. It takes no body. The hold ends when the other match is vouched for too, by its own side: its players, its Organizer, or the application that sent it. It also ends when one of the two is voided. If the hold is still open after the hold period (14 days by default) and the earlier match is confirmed, OPEN voids the newer one, so a vouch from your side alone may not save it. The answer is your match (200), and `held` shows whether something still holds it. A vouch cannot be undone. Sending it again while the hold is open changes nothing. If a new possible duplicate appears later, vouch again. Once no other match may be a copy of it, a vouch gets 409 `conflict`. You may vouch before your match is `held`, while the other match is a player's report that the other team has not confirmed. When a player's report has the same scores as your match, the two are one match: the report never holds yours, and a vouch gets 409 `conflict`.

It works only after your trial period, for a match with no Event that was recorded `confirmed`. During the trial period, for a match that was recorded `pending` (even if its players have confirmed it since), and for a match with nothing to vouch against, the answer is 409 `conflict`. A match with an Event, a match that is not yours, a match whose Club has removed its grant to your application or is not available now (see "Naming a Club"), and an unknown code get 404.

### Who sees your application's name

OPEN shows the players who sent the match. On a match with no Event, every signed-in player who can see the match sees your application's name. Its players see it in any status, and other signed-in players see it once the match is confirmed. The player's own data export holds the name too. No OPEN notice or email names your application. The name stays on matches already recorded, even after your application is suspended or revoked.

OPEN does not show players your name on a match with an Event. They see the Event there.

### Naming a Club

You may send `club` on a match with no Event only while that Club grants your application and is available. An admin of the Club does it in OPEN: give them your `client_id`. OPEN accepts it only for an application that is approved to submit directly. A Club's grant to an Organizer does not cover these matches, and your grant does not cover matches with an Event.

Without the grant, a match that names a Club gets 403 `forbidden`. You get the same answer for a Club code that does not exist, so check the code too, and for a Club that is not available now, because an OPEN moderator took its page down. If a match with no Event fails with `forbidden` even without `club`, your application is not approved to submit directly. If it passes without `club` and fails with `forbidden` with it, the Club does not grant your application, it is not available now, or the code is wrong. To test this without recording anything, send the same match to `POST /api/v1/partner/matches/bulk/check` in two separate requests, one without `club` and one with it. In one request, the second would fail as a duplicate.

To see which Clubs grant your application, call `GET /api/v1/partner/clubs` with a token that holds `matches:write` or `matches:read`. It answers `{"items": [...], "count": N}`, ordered by the Club's OPEN Code. Each item has the Club's OPEN Code (`club`), its `name`, and when it granted your application (`granted_at`). Page with `limit` (1 to 100, default 20) and `offset`. A removed grant is gone from the next answer. So is a Club that is not available now, because an OPEN moderator took its page down; it is listed again when a moderator puts the page back. The list shows a grant even while your application is not approved to submit directly, but the grant works only while it is.

The grant lets you name the Club and nothing more. It does not confirm a match or shorten your trial period.

A Club can remove its grant at any time. Then:

- a new match that names the Club gets 403 `forbidden`. You can send it without `club`;
- your matches that name the Club stay as they are, and you can still read them;
- after your trial period, you cannot correct one or vouch for one: both get 404, except that a vouch for a match that was recorded `pending` gets 409 `conflict`, as always. You can still void one, with a `reason` if it is disputed;
- during your trial period, all three get 409 `conflict`, as they do for every match with no Event. An OPEN moderator cannot release a match that names the Club, so its players have to confirm it.

A Club may also be not available now, because an OPEN moderator took its page down. The same rules then apply as after a removed grant, for as long as the page is down: a new match that names the Club, a correction, a vouch, and a moderator's release are refused, and you can still void a match after your trial period. OPEN keeps the grant. When a moderator puts the page back, the grant works again and the Club does not have to grant your application a second time. For a match with no Event, no answer says which of the two happened.

A Club that is not available also affects matches with an Event. While the Event's Club is not available, a new match for that Event gets 403 `forbidden`, and a correction gets 404. A match that names such a Club in `club` gets 422 `unknown_club`.

## Teams and games

- Singles has one player per team. Doubles has two.
- No player may appear twice in a match.
- Each game's winner reaches the game target and wins by the `win_by` margin or more, or, past the target, wins by exactly the margin. For example, with a target of 11 and win by 2: 11-9, 11-4, and 13-11 are valid; 11-10 and 15-10 are not.
- With a `score_cap`, a game that reaches the cap ends there, won by 1 up to the margin. For example, with a target of 11, win by 2, and a cap of 15: 15-14 and 15-13 are valid; 16-14 fails with `above_score_cap`, and 15-12 with `capped_score_unreachable`. A `score_cap` that is not above `game_target` fails with `invalid`.
- With a `win_by` of 1, a game past the target ends when one team leads by 1: with a target of 11, 11-10 and 12-11 are valid, and 13-11 fails with `played_past_target`.
- The games must decide the match, and no game may come after it is decided.

## Defaults and inference

- No `scoring_type` means side-out.
- No `game_target` means 11.
- No `win_by` means 2.
- No `score_cap` means no cap.
- No `best_of` means OPEN infers it: the smallest of 1, 3, or 5 whose winning number of games the last game reaches. For example 11-5 is best of 1, and 11-5, 9-11, 11-6 is best of 3.

The response shows the values OPEN stored, with these applied.

## Responses

A recorded match returns `SubmittedMatchOut`:

- `code`: the match's OPEN Code.
- `external_id`: your ID, as OPEN stored it.
- `status`: `confirmed` for a match from a verified Organizer, or `pending` while that Organizer is in its trial period. A match with no Event is `pending` while your application is in its own trial period, and `confirmed` after it unless the players still have to confirm it (see "After the trial period").
- `held`: true while a possible duplicate holds the match from counting. A voided match is never held.
- `event`, `club`, `played_on`, `location`, `format`, `scoring_type`, `best_of`, `game_target`, `win_by`, `score_cap`, `event_label`, `bracket_label`: the stored values. `score_cap` is null for no cap.
- `match_type`: the kind of play OPEN stored. It is your own label for a match with no Event, and the Event's kind when the match was recorded for a match with one. It is `self_reported` only in a 200 answer (see below).
- `team_a`, `team_b`: each player as `code` and `platform_player_id`. `code` is null for a player OPEN does not show to partners. `platform_player_id` is your ID for that player when the player linked it through Log in with OPEN or the Event's Organizer has a confirmed link for it, else null. On a match with no Event, only the player's own link counts. It is always null for a player whose birth year and month were removed and a player who deleted their OPEN account. A player aged 13 to 17 is shown like an adult.
- `games`: each game's `number`, `team_a`, and `team_b`.
- `created_at`: when OPEN recorded the match. It is not the start time, which no partner response shows.
- `correction`: the OPEN Code of the match that corrected this one, when your application submitted that correction too, else null. It is always null in the submission response.

A new match answers 201. The single endpoint answers 200 in one case only. Before OPEN recorded your match beside a player's report, a submission could confirm the report instead. When you send such a match again, the answer is 200 with the players' match as OPEN stored it: `external_id` is empty, `event` and `club` are null, and the teams are in the players' order. That match is not your application's submission, so the reads do not show it.

### Two matches on one day

The same two teams often play more than once on one day, such as a pool match and a medal match. They may even play the same scores.

- **Your `external_id` says which match it is.** Two matches you send with different `external_id` values are two matches, and both count. This holds with equal scores too, and in one bulk request. It does not hold while one of them is disputed (see "Disputes" below in this list).
- **Retry with the same `external_id`.** Give each match one ID, store it before you send, and use it for every retry. A retry with a new `external_id` is recorded as a second match, and OPEN counts the match twice. The same goes for a corrected score: send a correction (`PATCH`), never a new match. The one exception is a match you voided by mistake or to move it to another Event, when no player was disputing it (see "A voided match keeps its `external_id`" under "Bulk requests").
- **Another sender sent the same match.** When an organizer or another application already sent a match with the same teams, date, and scores, yours is a 409 `duplicate_match`.
- **Another sender sent other scores.** Then your match is recorded, and both are held as possible duplicates (`held` is true) until each side vouches. OPEN ends the hold itself when one sender has sent both matches.
- **The players reported it too.** A player's report that the other team has not confirmed does not stop your match from counting. If the other team confirms a report with the same scores, your match still counts and the report does not: the two are one match. That report then holds none of your other matches either, as long as that match stays as it is. Once you void the match, or correct its scores or date, the confirmed report counts as a match of its own. It can then hold your other matches of that day, and one of the two can be voided after the hold period. If the other team confirms a report with other scores, both are held. While your match would still wait for its players (your trial period, or the Organizer's), a report with the same scores makes it a 409 instead.
- **The players confirmed their report first.** Then your match with the same scores is a 409, because their report already counts, and your other match of that day is held. Send the refused match again, with its own `external_id`. That tells OPEN you sent both, and it ends the hold.
- **Disputes.** While a match is disputed, no ID clears another match against it, whoever sent either one. Your match with the same teams, date, and other scores is recorded and held with it. One with the same scores is a 409 `duplicate_match`, also when the disputed match is your own with another `external_id`. The hold ends by vouches or after the hold period. The end of the dispute does not end it. If another sender sent the disputed match, the hold also ends when you send both matches after the dispute. If both matches are yours, it does not: never send the disputed match again under a new `external_id`, because that would be another match. If a dispute ended with a match voided or corrected, or its score was corrected later, the old score does not come back beside another match of that day: it is held, or refused when one has the same scores. A player's own report that is disputed now does not stop your match with an Event, also when both teams had confirmed it before. Your trial period, or the Organizer's, is the exception (see above).
- **What OPEN cannot know.** When only one of two matches with the same scores was sent by an organizer, and you send both, both of yours are refused, because OPEN cannot tell which one is new. Ask the organizer to send the other one.

## Errors

Every error body is an `ErrorResponse`: `code`, `message`, and `errors`, a list of `{field, code, message}` items. A message never repeats a value you sent. [error-codes.md](error-codes.md) lists every code with whether a retry can succeed and what to do.

- **422, `validation_error`.** One item per problem. `field` is the path in the body, such as `body.games.1` or `body.team_b.0`. Common codes: `unknown_player` (no player has this OPEN Code), `unmapped_player` (no confirmed link for this platform player ID; not checked while the event is unknown), `unknown_event`, `unknown_club`, `player_reference`, `team_size`, `too_many_games`, `no_games`, `cannot_infer`, `target_not_reached`, `future_date`, `too_old`, and `outside_event_dates`. On `body.match_type`: `match_type_required` (a match with no Event and no `match_type`) and `match_type_with_event` (a `match_type` sent with an `event`). A `match_type` that is not one of the three labels, `self_reported` included, gets `invalid_choice`, the code a bad `format` gets. A refused `external_id` or `platform_player_id` gets `blank`, `whitespace`, `invalid` (a control character), or `too_long`. A refused `played_at` gets `invalid_played_at` (not the form above, no such time, or an offset outside `-12:00` to `+14:00`), `utc_offset_required` (no offset, `Z`, or `-00:00`), or `played_at_not_on_played_on` (another date than `played_on`). A refused `location` or label gets `invalid` or `too_long`, and a list over its limit gets `too_long`.
- **409, `duplicate_match`.** One item. Field `match` with code `duplicate_match` when the same teams, date, and scores were already recorded by another sender, or by you while the earlier match is disputed or after a dispute took those scores away, or field `external_id` with code `duplicate_external_id` when your application already used that `external_id`. The item has `existing_code`, the earlier match's OPEN Code, when you may know it. A repeated `external_id` always names it, except a repeat of an earlier match within one bulk check, which names no code (see "Checking a bulk request"). That match may be voided, so read its `status` before you treat it as one that counts (see "A voided match keeps its `external_id`" under "Bulk requests").
- **403, `forbidden`.** Your application may not submit this match, for example for this Event, or with no Event without approval to submit directly (which is also the answer when you forget `event`, see "If you forget the Event"), or with no Event and a Club that has not granted your application. The same 403 answers a match with no Event that names a Club that is not available now, because an OPEN moderator took its page down, and a match for an Event whose own Club is not available. The message never says which rule refused it. An unknown Event, Club, or player code is a 422, except that an unknown Club on a match with no Event is this 403 too. A `club` that is not available now counts as unknown, so with an Event it is a 422 `unknown_club`. See "Order of checks" below.
- **503, `unavailable`.** OPEN cannot answer right now, and nothing is wrong with your request. Wait the seconds in `Retry-After`, then send the same request again, with the same `external_id` for each match. Wait longer each time it fails. If OPEN did record a match the first time, the retry does not record it again. A single match then gets a 409 `duplicate_match`. A bulk request gets its usual 200, with that match in `failed` under the code `duplicate_match`.
- **Bulk (#72).** Each match that fails is reported as a `SubmissionFailureOut`: your `external_id` (null when the item had none that passes the `external_id` rules) and the same `code`, `message`, and `errors` the single endpoint would return for that match, with each body field path under the match's place in the request (`body.matches.3.games.1` for the fourth match). A duplicate's item keeps its field, `match` or `external_id`. Each match is recorded on its own, so one failure does not stop the others. See "Bulk requests" below.

## Which Organizers your application acts for

Your application submits matches only for the Events of a verified Organizer that owns it or granted it. An Organizer grants your application from its own side: give its admin your application's `client_id`, and the admin pastes it in. Only an approved application out of the sandbox can be granted. The admin can remove the grant at any time. Your matches already recorded stay, but from then on your application cannot submit, correct, or void matches for that Organizer's Events.

`GET /api/v1/partner/organizers` (scope `matches:write` or `matches:read`, either is enough) lists the Organizers your application acts for: the one that owns it, then each that granted it. Each item has `organizer` (the OPEN Code), `relation` (`owner` or `grant`), `verified` (whether its Events take your submissions now), and `granted_at` (null for `owner`). It never shows an Organizer's name.

## Endpoints

Each endpoint takes an access token from `/oauth/token/` in the `Authorization: Bearer` header. A missing or unusable token gets 401. A token without the scope an endpoint needs gets 403 with code `insufficient_scope`.

- `POST /api/v1/partner/matches` (scope `matches:write`) takes one `MatchSubmissionIn`. A new match answers 201 with `SubmittedMatchOut`. A repeat of a submission that once confirmed the players' own report answers 200 (see Responses).
- `GET /api/v1/partner/matches/{code}` (scope `matches:read`) answers one match your application submitted, by its OPEN Code. Another application's match, any other match, and an unknown code all get the same 404.
- `GET /api/v1/partner/matches` (scope `matches:read`) lists the matches your application submitted, newest first, voided ones included. It is paged with `limit` (default 20, at most 100) and `offset`, and answers `items` and `count`.
- `PATCH /api/v1/partner/matches/{code}` (scope `matches:write`) corrects a match your application submitted. OPEN never edits a match: the match is voided, and a correction with a new OPEN Code is recorded. The answer is the correction (200, `SubmittedMatchOut`), and a read of the old code names it as `correction`. See "Corrections" below.
- `DELETE /api/v1/partner/matches/{code}` (scope `matches:write`) voids a match your application submitted. It answers 204. The match stays in OPEN as voided and no longer counts. The body is optional (see "Reasons" below).
- `POST /api/v1/partner/matches/{code}/vouch` (scope `matches:write`) vouches for your match with no Event that is held as a possible duplicate. It answers 200 with `SubmittedMatchOut`. See "Vouching for a held match" above.
- `POST /api/v1/partner/matches/bulk` (scope `matches:write`) takes `{"matches": [...]}`, 1 to 100 `MatchSubmissionIn` items, and answers 200 with `succeeded` and `failed` lists. See "Bulk requests" below.
- `POST /api/v1/partner/matches/bulk/check` (scope `matches:write`) takes the same body and answers 200 with `passed` and `failed` lists, recording nothing. See "Checking a bulk request" below.

The list takes these filters. Repeat a filter to list matches with any of its values. Different filters combine: a match must pass each one.

- `external_id`: your external IDs, at most 100 (the bulk limit). More is a 422. A voided match and its correction keep the same `external_id`, so both are listed. The request line (method, path, query, and version) must fit in 8190 bytes, or the server answers 414 before OPEN reads it. That fits 100 external IDs of up to 68 characters that need no percent encoding, such as UUIDs. Longer IDs, or IDs with characters that must be percent encoded, fit fewer per request: split the check into several reads.
- `status`: `pending`, `confirmed`, `disputed`, or `voided`. A match that stays `pending` is voided by the first daily run (03:00 UTC) after 30 days from when OPEN recorded it. It usually cannot be sent again then: it is more than 30 days past its date played (422 `too_old`).
- `held`: `true` for matches a possible duplicate holds from counting, `false` for the others.

The reads show a match only while your application still acts for its Event's Organizer: the Organizer owns your application or grants it. After the Organizer removes its grant, its matches answer 404 and leave the list; if it grants your application again, they come back. A match with no Event has no Organizer: the reads always show it.

Each read shows the match as it is now, so a match disputed, held, or voided after you submitted it shows that status. No response names the other match of a possible duplicate, and no response shows a rating.

### Bulk requests

`POST /api/v1/partner/matches/bulk` sends many matches in one request (#72). The body is `{"matches": [...]}`, each item a match in this format.

- **Limit.** 1 to 100 matches. An empty list or more than 100 is a 422 on `body.matches`, and nothing is checked or recorded. The largest valid request of 100 matches fits the 2.5 MiB body limit; a larger body gets a 413.
- **Each match on its own.** Each item is read and checked on its own, in request order, with the single endpoint's checks in the same order (see "Order of checks"), and each is recorded in its own transaction. It is never all or nothing: an item that does not parse, or fails any check, fails only itself, and the others are still recorded.
- **Result.** 200 with `succeeded`, each `{external_id, code}` (your ID and the new match's OPEN Code), and `failed`, each a `SubmissionFailureOut` (see "Errors"). Both lists keep the request order. The result names no player: read a match to see how OPEN shows its players.
- **Idempotency.** A repeated `external_id`, from an earlier request or earlier in the same one, fails as `duplicate_match` with `duplicate_external_id` and names the earlier match. So when a request fails partway (a timeout, a server error), send it again: the matches already recorded come back as duplicates, and the rest are recorded. Do it within 30 days of the dates played: a match that has become too old fails with 422 `too_old` instead, recorded or not, and a read of the list by `external_id` shows whether it was recorded. Sending the same IDs again never counts a match twice. When a request fails with a server error, the players in the matches it already recorded are still told about them. A request cut off by the server's timeout can lose those notices: the matches still count, but OPEN does not send their notices later. The earlier match may be voided: read its `status` with `existing_code` before you treat it as one that counts (see the next point).
- **A voided match keeps its `external_id`.** This is the same on the single endpoint. A void does not free the ID: sending it again still fails, and nothing is recorded. The code is `duplicate_external_id`, or `too_old` when the match was played more than 30 days ago: then list your matches by `external_id` instead. Read the match that `existing_code` names (`GET /api/v1/partner/matches/{code}`). If a correction replaced a voided match and is not voided itself, `existing_code` names the correction. If the `status` is `voided`, none of your matches with that ID counts. You cannot undo a void or correct a voided match. What to do depends on who voided it. No answer or webhook event says who did, so keep a record of your own voids:
  - **You voided it by mistake or to move it to another Event, and no player was disputing it.** A person can decide to send the match again once, with a new `external_id`. Never let your code do it on its own. Store the new ID in place of the old one, and use it for every retry. The old ID keeps naming the voided match, so check first that you did not already send the match again: each new ID is another match, and OPEN counts each one. OPEN checks it like any new match, so it is refused with `too_old` when it was played more than 30 days ago, and it can be refused with `duplicate_match` when someone else recorded the same result (see "Two matches on one day"). It gets a new OPEN Code. Read its `status` and `held`: it may wait for its players or be held.
  - **You voided it while a player was disputing it** (your void needed a `reason`). Do not send it again. Your void ended the dispute, and with an Event the new match can count at once, with the result the player disputed. If you think the result of an Event's match was right, ask the Event's Organizer.
  - **You did not void it.** Do not send it again. An OPEN moderator, OPEN itself, or, for a match with an Event, the Event's Organizer voided it. If you think an Organizer's void is wrong, ask the Organizer. It may already have recorded the match again after a player disputed the void, and your reads do not show that match.
- **Reports by players.** A bulk request treats a match the players also reported as the single endpoint does (see "Two matches on one day").
- **One batch.** The matches one request records form one submission batch, so OPEN can review or void them together. Each player gets one notice for the whole batch, not one per match. A player with matches of both kinds, some already counting and some waiting for confirmation, gets a notice of each kind.
- **Rate limit.** A bulk request counts once against your application's rate limit, however many matches it holds.
- **Ratings.** Rating updates run after the request, not in it.
- **Re-checking.** List the request's matches with `GET /api/v1/partner/matches?external_id=...` (up to 100 IDs, within the request line limit above) to see their status later. The list's default page size is 20, so a full re-check of 100 IDs needs `limit=100`. A voided match and its correction share an `external_id`, so 100 IDs can list more than 100 matches: follow the next page until there is none.

### Checking a bulk request

`POST /api/v1/partner/matches/bulk/check` answers what a bulk request with the same body would do now, and records nothing (#296). Use it to show an organizer which matches can be submitted, and why the others cannot, before they press Submit.

- **Same body, same limit.** The body is the bulk request's `{"matches": [...]}`. An empty list or more than 100 is the same 422 on `body.matches`.
- **Same checks, same order.** Each item runs the bulk request's checks in the same order (see "Order of checks"): the Event, your application's authority for it before any player is looked up, the players and Club, the score and match rules, then the duplicates. An application refused for a match gets the same `forbidden` failure, with no other detail.
- **Result.** 200 with `passed`, each `{external_id}`, and `failed`, each a `SubmissionFailureOut` with the error body the bulk request gives that match. Both lists keep the request order.
- **Duplicates.** A match already in OPEN fails as it would in a bulk request, and names the earlier match only when a bulk request would. A match that another sender's match with other scores would hold passes: a bulk request records it with a flag for review.
- **Repeats within the request.** A match that repeats the `external_id` of an earlier match in the same request that passed fails as a bulk request would fail it, but without `existing_code`: that earlier match is not recorded yet, so it has no OPEN Code. The failure's `code` is `duplicate_match` and its one error item has field `external_id` and code `duplicate_external_id`. Two matches with different `external_id` values both pass, also with the same players, date, and scores. A repeat of an earlier match that failed is checked on its own.
- **Records nothing.** A check records no match, batch, flag, or audit event, sends no notice, and queues no rating work.
- **A pass is advisory.** Between the check and the submission, other matches can be recorded (another submission can land first), the Organizer can be unverified or remove its grant, a Club can remove its grant or stop being available, your approval to submit directly can end, a platform player link can be removed, an Event's dates can change, a match can become too old, and a player can delete their Account. The bulk request's own answer is the one that counts.
- **Rate limit.** A check counts once against your application's rate limit, like a bulk request, however many matches it holds.

### Corrections

The body of a correction has the fields of a submission without `external_id`, `event`, `club`, and `match_type`: the correction keeps the match's own. `played_on`, `format`, and `games` are required. A team you leave out, or send as null, keeps the match's players for that team, so you can correct a match with a player OPEN no longer shares with you (shown with a null `code`). A `location`, `scoring_type`, `game_target`, `win_by`, `event_label`, or `bracket_label` you leave out keeps the match's value. A `score_cap` you leave out keeps the match's cap, and a `score_cap` of null removes it. This differs from the other fields, where null also keeps the match's value. A kept cap must still be above the `game_target`: a correction that raises the target to the cap or above must send a new `score_cap` or null. A missing `best_of` is inferred from the games. A `played_at` you leave out, or send as null, keeps the match's start time while `played_on` stays the same, and clears it when `played_on` changes. So send the start time again when you change the date. A new `played_at` replaces the old one. You cannot remove a start time and keep the date. A correction that repeats the match still gets a new OPEN Code. To move a match to another Event, void it and submit a new one once, with a new `external_id` (see "A voided match keeps its `external_id`" under "Bulk requests"). A person decides this, never your code on its own. Do not do this while a player is disputing the match: the new match can count at once, with the result the player disputed. Wait until the dispute has ended and the match is still `confirmed`. The new one is refused when the match was played more than 30 days ago. The correction's `played_on` may always be the match's own date. A changed date more than 30 days before the day the match was recorded, by the UTC date, is a 422 with code `too_old`. For a correction of a correction, the day the first match was recorded counts. Otherwise the correction is checked like a new submission: invalid scores are a 422, and a correction that repeats another match is a 409.

### Reasons

A disputed match is corrected or voided only with a `reason` in the JSON body, such as `{"reason": "Score entered for the wrong court."}`. The reason is kept in the match's audit log, which cannot be erased, so do not name a player in it. It is at most 1000 characters. A disputed match without one gets a 422 with code `reason_required` on `body.reason`. While the Event's Organizer is in its trial period, or for a match recorded during it, a disputed match gets 409 with code `conflict`: its players settle it. While your application is in its own trial period, every correction or void of a match with no Event gets that 409, with or without a reason. Any other match takes no reason: one gets a 422 with code `reason_refused` on `body.reason`. A voided match gets 409 with code `conflict`.

### Who may change a match

Only your application, for a match it submitted, while the Event's Organizer owns or grants your application and is verified. For a match with no Event, only while your application is approved to submit directly. Another application's match, any other match, a match after the Organizer removes its grant or is unverified, and an unknown code all get the same 404, before the body's players are looked up. A correction also needs the consent of each Club the match names: its grant to the Event's Organizer, or, with no Event, its grant to your application. A Club that is not available now, because an OPEN moderator took its page down, gives no consent. Without consent the correction gets the same 404, after the players are looked up, though you can still read and void the match.

### Order of checks

A submission is checked in this order, and the first failure answers:

1. The body: a field that does not parse is a 422.
2. The Event: an unknown or malformed Event code is a 422 on `body.event`, and nothing else is checked. With no Event, this step is skipped.
3. Your application's authority for that Event, or, with no Event, its approval to submit directly and, for a `club`, that Club's grant to your application, which counts only while the Club is available: a 403 `forbidden`, before any player, Club, or platform player ID is looked up.
4. The players and the Club: unknown codes, a Club that is not available now, and unmapped platform player IDs are a 422.
5. The match itself: a 403 (such as a Club that did not grant the Organizer, or an Event's Club that is not available now), a 422 (such as invalid scores, or a `match_type` issue), or a 409 (a duplicate).

Before step 1, the token is checked: a suspended application's token gets 401, and a token without `matches:write` gets 403 `insufficient_scope`.

A 403 never says which rule refused the match. A 403 at step 3 comes before any player code is looked up, so it never tells you whether one exists.

A correction (`PATCH`) or a void (`DELETE`) is checked in this order:

1. The body: a field that does not parse is a 422. A void's body is optional.
2. The match: a 404 when it is not a match your application may change (see "Who may change a match"), before anything in the body is looked up.
3. A voided match, a disputed match you cannot settle (see "Reasons"), or a match with no Event during your trial period: a 409 with code `conflict`.
4. For a correction, the players: unknown codes and unmapped platform player IDs are a 422.
5. For a correction, the consent of each Club the match names: the same 404 as step 2 when one is missing. For a match with no Event, that is the Club's grant to your application. A Club that is not available now gives no consent.
6. The reason, then the match itself: a 422 on `body.reason`, a 422 (such as invalid scores), or a 409 (a duplicate).

## What OPEN never asks for

The format has no field for payment status, entitlements, memberships, subscriptions, player names, or birthdates. OPEN is free, and whether a player paid for anything has no place in a rating, per OPEN's charter. A test pins the exact field list.

## Differences from a typical standard external rating system payload

Partners who already send matches to a standard external rating system will find the same information here. Some of it is shaped differently, on purpose:

- **Games are a list of score pairs.** A typical payload has numbered score fields per team for each game. A list holds any number of games without empty fields, and each game's two scores stay together.
- **Teams are lists.** A typical payload has numbered player slots. A list makes singles and doubles the same shape, with no empty second slot.
- **Each player reference says what kind it is.** A reference is either an OPEN Code or your platform ID, never a bare value OPEN has to guess about. This keeps an OPEN Code from being read as a platform ID, or the reverse.
- **No player names.** Names are not unique and never identify a player in OPEN. A name cannot find or create a player.
- **An Event is required, with one exception.** OPEN trusts a match because a verified Organizer stands behind it, and the Event says which Organizer (ADR 0021). An application approved to submit directly may send a match with no Event and a `match_type` (see "Matches with no Event"). Any other match with no Event is refused, with or without a Club.
- **Scoring type and game target are fields with defaults.** They are not implied by the event or a separate setting. The game target is one value for the whole match (decision F15).
- **Best-of is optional.** OPEN infers it from the games when you leave it out, with one documented rule.
- **Your match ID is unique per application.** Sending the same `external_id` again is a 409 that names the earlier match, not a second copy (decision F2). This makes a retry safe. It does not mean the earlier match counts: a voided match keeps its ID. Retry within 30 days of the date played: after that the answer is 422 `too_old`, and a read of the list by `external_id` shows whether the match was recorded. Two different IDs are two matches (see "Two matches on one day"), so never make a new ID for a retry.
- **Dates are ISO 8601.** `played_on` is `YYYY-MM-DD`, with no time or time zone. The optional start time is its own field, `played_at`, in local time with its UTC offset. It is never in UTC (see "Start time").
- **Unknown keys are ignored.** You can send extra keys without an error.
- **Scoring type goes to the rating engine as is.** OPEN passes it to the engine through its adapter (`apps/ratings/engine_adapter.py`). OPEN does no rating math of its own.

## CSV columns

An organizer's CSV upload fills the same fields. The full format is `docs/csv-format.md`.

| CSV column | Field |
| --- | --- |
| `matchType` (`S` or `D`) | `format` |
| `scoreType` (`SIDEOUT` or `RALLY`) | `scoring_type` |
| `event` | `event_label` |
| `date` | `played_on` |
| `playerA1Id`, `playerA2Id` | `team_a`, as `code` references |
| `playerB1Id`, `playerB2Id` | `team_b`, as `code` references |
| `teamAGame1`, `teamBGame1` to `teamAGame5`, `teamBGame5` | `games` |
| `matchNumber` | none: the Organizer's own number, which tells two matches on one day apart. An application uses `external_id` for that |
| `playedAt` | `played_at` |
| `playerA1`, `playerA2`, `playerB1`, `playerB2` | none: a name check only |

The upload sets `event`, `location`, `game_target`, `win_by`, and `score_cap` once for the whole file, and OPEN infers `best_of`. A CSV row has no `external_id`, no `club`, and no `bracket_label`. The file always belongs to an Event, so it has no `match_type` either, and a match with no Event goes through the API only.
