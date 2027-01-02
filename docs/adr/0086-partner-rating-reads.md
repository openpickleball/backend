# 0086. Partner rating reads and the batch rating lookup

- Status: Accepted
- Date: 2026-12-01
- Amended by: [ADR 0091](0091-partner-bulk-match-submission.md) (gunicorn's request line limit is now 8190 bytes, its non-zero maximum, not the default 4094; the POST variant stays for longer values)
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: `rating_visibility` and `rating_history_visibility` are no longer offered or changed, so partner rating reads follow their stored values, frozen until a partner sharing decision)
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: partners still get only `singles` and `doubles`, now each with `official: true`)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: partner rating reads follow the partner sharing rule alone, a player aged 13 to 17 like an adult, and no longer read the stored `rating_visibility` or `rating_history_visibility`)
- Amended by: [ADR 0132](0132-a-players-age-and-what-partners-see.md) (#563: a partner reads a player's gender division through `GET /api/v1/me/eligibility` with the player's token; rating reads still return only `singles` and `doubles` and never name it)
- Amended by: [ADR 0150](0150-no-external-ratings.md) (#746: no rating carries `imported_reliability`)
- Amended by: [ADR 0163](0163-reliability-path-with-every-rating.md) (#567: each current rating carries `reliability_path`; history items do not)
- Amended by: [ADR 0079](0079-peak-ratings.md) (#174: `include_peaks` on the batch lookup adds each found player's singles and doubles peak ratings, with no date)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: each rating sent is the shown one, never below 2.0)

This answers issue #83, with the project owner's decisions on it (2026-12-01). It amends ADR 0031 (a partner read of ratings) and ADR 0083 (a lookup by platform player ID for an Organizer the caller names).

## Context

Some platforms only display ratings and never submit matches. They hold the `read_only` Scope Set (`ratings:read` and `webhooks:manage`, #28) and need to read OPEN ratings for many players at once, by OPEN Code or by their own platform player IDs (#82, ADR 0083).

ADR 0031 put the rating lookup and history behind sign-in and left any partner read to a new decision, which must not reveal an age. ADR 0002 removed opt-out: the setting a player controls is `rating_visibility` (and `rating_history_visibility` for history). ADR 0009 leaves players aged 13 to 17 out of all partner sharing, and players whose birth year and month were removed out permanently. The personal data inventory says a gender division is never returned to Partners, and a doubles category rating names it (ADR 0024).

Organizer-confirmed links are unique per application and Organizer (ADR 0083), so two Organizers on one application may link the same platform player ID to different Players. A lookup with no Event must say whose links apply.

## Decision

- **Four operations on `partner_router` in `apps/ratings/api.py`**, mounted at `/api/v1/partner/`, each with `PartnerAuth` for `ratings:read` and `partner_throttle`: the batch lookup `GET /partner/ratings` (`lookup_partner_ratings`) and its POST variant `POST /partner/ratings/lookup` (`lookup_partner_ratings_by_body`), which takes the same values in a JSON body, changes nothing, and needs no `matches:write`, one player's ratings `GET /partner/players/{code}/ratings` (`get_partner_player_ratings`), and their rating history `GET /partner/players/{code}/rating-history` (`list_partner_player_rating_history`). A token without `ratings:read` gets 403 `insufficient_scope`; a suspended, revoked, or unapproved application gets 401, as for every partner operation (ADR 0067).
- **A partner never sees more than a signed-in Account.** A player's ratings are shown only when the partner sharing rule holds (`apps.players.sharing.shared_with_partners`: an active Account, a birth year and month, 18 or older) and `rating_visibility` is at signed-in Accounts (`ratings_shared_with_partners`). The history also needs `rating_history_visibility` at signed-in Accounts (`rating_history_shared_with_partners`): its newest row is the current rating. A player created at 13 to 17 cannot widen `rating_visibility` before 18 and nothing widens it at 18, so no answer changes on a birthday (ADR 0031).
- **Unavailable is unknown.** A player who fails the rule is answered exactly like an unknown or malformed code: a `found: false` result in the batch, the unknown-code 404 on the single reads. Every whole-request refusal is decided from the request and the named Organizer alone, before any Player or link is read, and the batch's query count depends only on the request's shape.
- **Singles and doubles only.** Every partner read returns only the `singles` and `doubles` rating formats (`apps.ratings.stats.SHARED_KEYS`), filtered in SQL. A men's, women's, or mixed doubles rating names the player's gender division, which is never returned to Partners. Each rating carries its reliability, imported reliability, `provisional`, `established`, the spec version, `matches_played`, `last_played`, and `demonstration: true`, as the first-party lookup shows them. Values are returned as stored (hard rule 2).
- **The batch.** Both variants share one set of rules. Up to 100 values in total (`player` OPEN Codes plus `platform_player_id` values, repeats counted); 101, or none, is a 422 with fixed text. One result per value, in the order sent (codes, then platform player IDs), echoing the value and giving `found`, the player's OPEN Code, profile URL, and ratings.
- **Lookup by platform player ID (owner's decision).** The caller names the Organizer by OPEN Code (`organizer`), only that Organizer's confirmed links of the application apply, and the Organizer must own the application or have granted it an Organizer Application Grant (ADR 0021). Verification of the Organizer is not part of the rule, as for the partner match reads (ADR 0085). Platform player IDs without `organizer` are a 422; an `organizer` that is malformed, unknown, or does not act for the application is one fixed 422, also when only codes are sent. Links are read only through `apps.platform_links.services.players_for_platform_player_ids`, which applies the resolver's rules (confirmed, `organizer_confirmed`, this application and Organizer, an active Account).
- **History items name no match.** A partner history item has no `match` field. The stored `delta` is shown.
- **Peak ratings are not part of this.** ADR 0079 (#174) is not merged (its text is in pull request #417); a partner read of peaks waits for it.
- **Nothing reads payment status** (hard rule 7).

## Consequences

- A read-only platform can show OPEN ratings without submitting matches. It never sees a player aged 13 to 17, a player whose birth year and month were removed, a player whose Account is inactive, or a player who keeps current ratings to themselves.
- A partner that saw a player's code in a match read (ADR 0085) and gets "not found" here learns that the Player was created aged 13 to 17 and has not widened `rating_visibility` since turning 18, or that their Account is now inactive or deleted, or that their birth year and month were removed. It does not learn which, or a birthday. Accepted (decision 5, whose "signed up aged 13 to 17" means this).
- A partner that submitted a singles match knows its players and scores. Reading one player's rating before and after the match, or that player's history, with the public engine config, lets it estimate the opponent's rating at that date, even when the opponent is hidden. This follows from showing any current rating, as it does for signed-in Accounts who know a match (ADR 0073). Accepted (decision 3).
- Once a player created aged 13 to 17 widens both settings at 18 or later, a partner sees their whole history, rows from before 18 included. Cutting rows at the 18th birthday would reveal the birth month, so the history follows the player's choice, as it does for signed-in Accounts. Accepted (decision 4).
- A GET request line is limited in front of the app (gunicorn's default is 4094 bytes, about 70 UUID-length platform player IDs), so long platform player IDs go in the POST variant (decision 1). The GET's description says so. The `external_id` filter of the partner match list has the same limit (noted on #72).
- One partner request may look up 100 players: `partner_throttle` counts requests, not values.

## Alternatives considered

- **Every rating format, as the first-party lookup shows.** Rejected: a category rating names the gender division, which is never returned to Partners, and the batch would list it in bulk, joined to the partner's own IDs.
- **The partner sharing rule alone, without `rating_visibility`.** Rejected: a partner would see current ratings a signed-in Account cannot, and the answer for a player created aged 13 to 17 would change on their 18th birthday.
- **All of an application's links, from every Organizer it acts for.** Rejected by the project owner: one Organizer's links must never name players for another.
- **The GET only.** Rejected by the project owner (decision 1): a full batch of long platform player IDs does not fit in a request line, and the proxy limits in front of gunicorn are not OPEN's to set.
- **A grant only, not the owning Organizer.** Rejected by the project owner (decision 2): an owning Organizer acts for its application (ADR 0021).

## Decisions on the open questions

The project owner decided these on #83 (2026-12-01), after review of PR #449:

1. Add a POST variant of the batch lookup and keep the GET. A GET request line fits only about 70 long platform player IDs, and the proxy limits in front of gunicorn are not OPEN's to set.
2. The Organizer that owns the application may be named, as well as one that granted it: an owning Organizer acts for its application under ADR 0021.
3. Accepted: a partner can estimate a hidden opponent's rating from the other player's ratings before and after a singles match. Signed-in Accounts can already do this.
4. Accepted: a player who widens both settings after 18 shows partners their whole history, including rows from before 18. Cutting rows at the birthday would reveal the birth month.
5. Accepted: "not found" for a code the partner saw in a match read narrows the player to one who signed up aged 13 to 17, one whose Account is inactive or deleted, or one whose birth data was removed. It does not say which.
