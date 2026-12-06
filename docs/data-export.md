# Player data export format

A player can download a copy of the data OPEN holds about their Account (issue #39, [ADR 0051](adr/0051-player-data-export.md)). This page describes the file. The OpenAPI document (`openapi/openapi.json`) describes the same format as `DataExportOut`, the response of `download_data_export`.

## How a player gets it

1. The player reauthenticates (allauth's `auth/reauthenticate` with the password, or `auth/2fa/reauthenticate` with a code), then calls `POST /api/v1/me/export`. The answer is 202 with `requested_at`. Without a recent reauthentication it is 403 `reauthentication_required`. A new request replaces an earlier export. An Account may ask a few times a day (`API_DATA_EXPORT_THROTTLE_PER_DAY`, default 3); past that the answer is 429. Only a request with a recent reauthentication counts: one refused for lack of it counts against the Account's general request limits instead.
2. A task builds the file and emails the Account's login address a link to `{FRONTEND_URL}/account/export/{key}`. The email has no attachment.
3. That web app page, signed in as the same Account, calls `POST /api/v1/me/export/download` with `{"key": "..."}`. The answer is the file, `open-data-export.json`, sent once with `Cache-Control: no-store`. The file is then deleted, so the key works once.

The link lasts 24 hours after the file is built. An unknown, used, expired, or not yet built key, a key that is not plain ASCII, and another Account's key, all get the same 404. A new request deletes the earlier export, so a link already mailed for it then gets the 404 too. If the build keeps failing, OPEN tries it again about hourly and gives up 24 hours after the request, with no email; ask again.

## The file

One JSON object. Times are ISO 8601 in UTC. Dates are `YYYY-MM-DD`. Records go by OPEN Code; the file holds no row id, session key, secret, token, or Audit Event reason.

| Key | What it holds |
| --- | --- |
| `format_version` | `"3"` (`"1"` before ADR 0097 removed three keys from `profile.privacy`, and `"2"` before ADR 0103 removed `division_ranking_visibility` from it). A change that is not backward compatible gets a new version. |
| `generated_at` | When the file was built. |
| `account` | `email`, `date_joined`, `last_login`, `is_active`, `is_staff`, `is_superuser`, `groups` (names), `permissions` (`app_label.codename`). |
| `email_addresses` | Each address on the Account: `email`, `verified`, `primary`. |
| `sessions` | Each signed-in session the session list records: `ip`, `user_agent`, `created_at`, `last_seen_at`. |
| `mfa_methods` | Each two-factor method: `type` (`totp`, `recovery_codes`, or `webauthn` for a passkey), `name` (the name the player chose for a passkey, null for the other types), `created_at`, `last_used_at`. Never a secret, and never a passkey's credential, public key, or user handle. |
| `agreements` | Each legal agreement version accepted: `agreement`, `version`, `accepted_at`. |
| `profile` | The player's own profile as `GET /api/v1/me/player` returns it: `code`, `display_name`, `legal_name`, `first_name`, `last_name`, `birth_year`, `birth_month`, `gender_division`, `city`, `region`, `home_club` (the Club's `code` and `name`, or null, #157), `privacy` (each visibility setting, and `name_format`: `full` or `first_last_initial`, ADR 0062; since ADR 0097 it no longer holds `match_history_visibility`, `rating_history_visibility`, or `rating_visibility`, and since ADR 0103 not `division_ranking_visibility`), `name_format_locked`, `picture` (the URLs of the player's own profile picture, `small` and `large`, or null when they have none or pictures are off, #169), and `picture_upload_allowed`. `legal_name` is not stored: it is derived from the first and last name ("First Last"), and empty when they are not known (ADR 0070). Null for an Account with no Player. |
| `signup_hold` | The details given at signup, kept until the Player is made from them (#476, ADR 0094): `first_name`, `last_name`, `birth_year`, `birth_month`, `gender_division`, `city`, `region`, and `created_at`. Null once the Player exists, and once the details are deleted 30 days after signup, whether or not the Account verified. Normally null: the Player is made when the login address is verified. |
| `matches` | Each match the player played, oldest first, as match responses show it to the player (`MatchOut`): code, status, format, date, scoring, teams, games, the player's team and latest decision, each team's confirmation, the match's one state from the player's side (`viewer_state`), the Event (its OPEN Code, name, and Organizer's OPEN Code, ADR 0053) and Club. Each also has `match_type`, `location`, `played_at` and `played_at_utc_offset` (minutes east of UTC), `event_label`, `bracket_label`, and `corrects` (the code of the match it corrects, only when the player played in that match too; a correction can change the teams, so it is null otherwise, and null when it corrects nothing). Other players appear only with their OPEN Code and display name, or as `"Private player"` with a null code when their Account is inactive. Never the match's rating format, which would reveal the players' gender divisions. |
| `confirmations` | Each confirm, dispute, or withdrawal the player made: `match` (code), `decision`, `created_at`. |
| `vouches` | Each vouch the Account gave for a held match: `match` (code), `created_at`. |
| `submitted_matches` | Each match the Account submitted: `match` (code), `submitted_at`. |
| `submission_batches` | Each upload or bulk request the Account submitted: `created_at`, `event` and `club` (codes or null), `matches` (codes), `expected_size`, and `results_file` (`code`, `status`, `error_code`, `location`, `game_target`, `created_at`, `processed_at`, or null). Never the file's contents or report. |
| `ratings` | The player's current ratings keyed by rating format, as the rating lookup shows them to the player (`RatingOut`), each with its reliability, `reliability_level` (ADR 0110), `established` (a rating that is not established is provisional), `matches_played`, `last_played` (in every format), `demonstration: true`, and `official` (true for `singles` and `doubles`, the official OPEN ratings; false for `mixed_doubles`, `doubles_men`, and `doubles_women`, which are category stats, ADR 0103), plus the stored detail: `rd`, `calculated_as_of`, `live_updates_since_recalculation`, `config_version`, `params_version` (null when the config is not a published parameter set), `parameter_fingerprint`, `engine_version`. Empty when there are none. |
| `rating_history` | Each change to the player's ratings, oldest first (`RatingHistoryItemOut`, as the player's own rating history shows it), each with its reliability, `reliability_level`, `established`, `demonstration: true`, `official` (as for `ratings`), `match` (the causing match's code, or null), and `delta`, plus the same stored detail. |
| `organizer_memberships` | Each Organizer the Account is a member of: `organizer` (code), `name`, `verified`, `verification_requested` (#229), `role`, `in_trial`, and `trial` (the trial's progress while the Organizer is in its trial: `confirmed_matches`, `matches_required`, `earliest_end`, else null; #371). |
| `club_roles` | Each Club Role: `club` (code), `name`, `role`. |
| `profile_picture` | The player's own profile picture while they have one (#169, ADR 0107), whether or not pictures are on: `content_type` (`image/webp`), `size` (512, its width and height in pixels), and `data` (the stored image, base64 encoded). It holds no location or camera details: OPEN never stores them. Null otherwise, and when the picture storage fails while the export is built. |
| `organizer_reports` | Each Organizer Report the Account filed: `organizer` (code), `reason`, `created_at`, `closed_at`. Never the close reason or who closed it. |
| `picture_reports` | Each Picture Report the Account filed (#169, ADR 0107): `player` (the reported Player's code), `reason`, `created_at`, `closed_at`. Never the close reason or who closed it. Reports of the Account's own picture are not in it: the player is never told who reported them. |
| `organizer_verification_requests` | Each verification request the Account submitted for an Organizer (#372): `organizer` (code), `website`, `event_links`, `events_per_month`, `matches_per_month`, `submission_method` (`csv`, `platform`, or `own_integration`), `platform_name`, `clubs` (codes), `note`, `attests_honest_results`, `attests_no_players_under_13`, `attests_void_and_unverify`, `status` (`open` or `closed`), `created_at`, `closed_at`. Other admins of the Organizer do not get it. Known limit (#394): it shows each request the Account submitted as it stands now, so edits another admin made to answer a moderator's question appear there, and that admin's own export does not list the request. Never the old free-text statement, the close reason, who closed it, the automated check results, or the evidence level a moderator accepted. |
| `partner_applications` | Each Partner Application the Account owns: `client_id`, `name`, `organizer` (code), `redirect_uris`, `post_logout_redirect_uris`, `allowed_origins`, `client_type`, `authorization_grant_type`, `skip_authorization`, `algorithm`, `is_sandbox`, `purpose`, `security_contact_email`, `requested_scope_set` (the Scope Set it asked for), `scope_set` (the Scope Set it holds while approved), `sharing_rules_accepted_at`, `production_requested_at` (when the owner asked for production access, while that request is open, or null), `approved_at`, `suspended_at`, `revoked_at`, `created`, `updated`. Never the secret, who reviewed it, or a pending first approval. |
| `platform_player_links` | Each Partner Application's own player ID for the player (#82), confirmed or not: `application` (its `client_id`), `platform_player_id`, `source`, `organizer` (the code of the Organizer that made it), `confirmed_at`, `created_at`. Never who confirmed it. |
| `oauth` | Each OAuth token or grant issued to the Account: `kind` (`access_token`, `refresh_token`, `id_token`, `grant`, or `device_grant`), `application` (`client_id`), `scope`, `redirect_uri` (a grant's), `created` (null for a device grant, which records none), `expires`, `revoked` (a refresh token's). Never the token or code. |
| `notifications` | The Account's in-app notifications (#369, ADR 0075), oldest first: `kind` (`match_confirmation_requested`, `match_disputed`, `match_held`, `match_recorded`, or `data_export_ready`), `match` (the Match's OPEN Code, null for `data_export_ready`), `created_at`, `read_at` (null while unread). |
| `push_subscriptions` | Each device that turned on push notifications (ADR 0075), oldest first: `service_host` (the host of the browser's push service), `created_at`, `last_used_at` (when the app last registered it). Never the endpoint or its keys. |
| `audit_events` | The Audit Events about the Account's own records or made by the Account, oldest first (below). |

### Audit events

Each entry has:

- `action`, such as `privacy.change` or `match.confirm`.
- `at`, when it was recorded.
- `target_type`, the target's model as `app.model`, such as `players.player`.
- `target_code`, the target's OPEN Code, or null when it has none (the Account, the privacy settings, a rating, an agreement row) or no longer exists.
- `actor`: `you` (the Account), `staff` (a staff Account), `other` (another Account or a Partner Application), or `system` (no actor, such as a rating replay).
- `before` and `after`: the recorded values, only when the target is the Account, its Player, its privacy settings, one of its ratings, or one of its agreement rows. Row ids are removed. Null otherwise.

A rating a replay removed keeps its events: each rating change event names the player's OPEN Code. Events recorded before that was added name no player, so a rating removed before then has no events here; its removal still shows in `rating_history`.

The list holds the events that target those records, plus every event the Account made, such as confirming a match or reporting an Organizer. An event the Account made on another record shows no values. A match's status changes by others are in `matches`, not here.
