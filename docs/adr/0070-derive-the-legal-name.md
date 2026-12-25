# 0070. The legal name is derived from the first and last name

- Status: Accepted
- Amended by: [ADR 0094](0094-keep-signup-details-until-the-player-exists.md) (a create for an Account that already has a Player answers 200 with it, not 409, and the stored signup hold is removed with the session hold)
- Amended by: [ADR 0119](0119-no-derived-legal-name.md) (no legal name is derived either: the property, the own profile's `legal_name`, the export's `profile.legal_name`, and the `set_once` refusal are gone; the admin reveal shows the first and last name, and its event names them)
- Date: 2026-11-29

This amends [ADR 0062](0062-display-name-from-signup-names.md), [ADR 0046](0046-encrypt-personal-data-fields.md), [ADR 0022](0022-name-and-place-at-signup.md) (the signup hold), and [ADR 0048](0048-account-deletion.md) (Account deletion), and answers issue #389.

## Context

Since ADR 0062, a Player stored its name three times: `first_name`, `last_name`, and `legal_name`. All three were encrypted, and `create_player()` set all three once. The legal name was always "First Last", so it held nothing the two names did not. ADR 0062 kept it only so the admin reveal, the data export, and the inventory did not have to change in the same pull request.

A second copy of the same personal data has a cost. Nothing in the database checks that the two copies agree. Account deletion, the under-13 removal, `reencrypt_fields`, and the encrypted-field checks in `Player.save()` each handle one more field. The signup hold kept the legal name and the first name in plain text and worked out the last name by slicing.

## Decision

- **No stored legal name.** The `players.Player.legal_name` column is dropped (migration `players.0014_remove_player_legal_name`, a generated `RemoveField`). `Player.legal_name` is a read-only property: "First Last" from the stored first and last name (`apps.players.names.full_name`), or `""` when either is NULL or empty. Only the first and last name are stored, encrypted (ADR 0046).
- **The API does not change.** `MyPlayerOut.legal_name` stays, read from the property, so the fields in `openapi/openapi.json` and the frontend do not change (only `MyPlayerOut`'s description now says the field is derived). `PATCH /api/v1/me/player` still refuses `legal_name` with the fixed `set_once` 422 ("Your legal name can't be changed."). `legal_name` is no longer a profile field, so `update_profile()` refuses it as an unknown key (`ValueError`), before any write.
- **The admin reveal.** It shows "Legal name" built from the two names. Its `player.personal_data_view` Audit Event keeps the field name `legal_name` in `fields`, so the event reads as before. The list and detail pages still defer every encrypted field (the birth year and month, the gender division, and the first and last name), so they never decrypt one.
- **The data export.** `profile.legal_name` comes from the property.
- **The signup hold.** It keeps the first and last name, not the legal name and the first name. A hold in the old shape (a `legal_name` and a `first_name`, no `last_name`) is refused like a malformed hold, so the Player create endpoint takes every value from its body. The hold is still removed once the Player exists, and on a 409 (ADR 0094: now a 200 with the existing Player): `drop_signup_details` removes any hold bound to the Account, parsed or not, so its plain-text values never outlive the Player.
- **Account deletion and the under-13 removal.** They no longer clear a legal name: they set both names to NULL, as before, so the property is `""`. The under-13 removal's `player.underage_remove` event lists the cleared columns in `fields`, so `legal_name` is no longer in it.

## Consequences

- A Player whose names `players.0012_fill_player_names` left NULL (a stored legal name that did not split) loses its legal name when the column goes, and its legal name is `""`. This is accepted: nothing was deployed with real players (ADR 0062). The migration does not try to keep those values.
- A signup hold written before the deploy is refused. That player gives every value again in the Player create body, and the old hold is removed once the Player exists.
- The migration's reverse adds the column back with an encrypted empty value in every row. That is enough for a local rollback only.
- The migration drops a column the old code reads. The deploy runs `migrate` in its pre-deploy job, so old instances still serving fail every Player read until they are replaced. This is accepted while nothing real is deployed.
- The `players.view_personal_data` permission text still names the legal name, which the reveal still shows.
