# 0119. No derived legal name: the first and last name only

- Status: Proposed
- Date: 2026-12-07

This amends [ADR 0070](0070-derive-the-legal-name.md), [ADR 0062](0062-display-name-from-signup-names.md), [ADR 0051](0051-player-data-export.md), [ADR 0046](0046-encrypt-personal-data-fields.md), and [ADR 0009](0009-personal-data.md), and answers issue #507.

## Context

ADR 0070 dropped the stored `players.Player.legal_name` column. The legal name became "First Last", built from the encrypted first and last name. To keep that pull request small, ADR 0070 kept the joined name in several places: a `Player.legal_name` property, `legal_name` in the own profile response (`MyPlayerOut`), `profile.legal_name` in the data export, "Legal name" in the Player admin's audited reveal and `legal_name` in its Audit Event, the `set_once` 422 for `legal_name` in `PATCH /api/v1/me/player`, the "Legal Name" term in `CONTEXT.md`, and the `players.view_personal_data` permission text.

Each of those shows the same two values the player already has as `first_name` and `last_name`. A third name that is only a join makes the domain harder to follow: readers expect it to be stored, set, or checked on its own, and it is none of those. Any client can join the two names itself.

## Decision

- **No legal name, stored or derived.** `Player.legal_name` is removed. `apps.players.names.full_name()` stays: it builds the `full` display name.
- **The API.** `MyPlayerOut` no longer has `legal_name`, so `GET`, `PATCH`, and `POST /api/v1/me/player` no longer return it. This is a breaking change to the own profile response. The create and PATCH bodies forbid unknown keys, so a sent `legal_name` still gets a 422, now as an unknown key (`extra_forbidden`) instead of `set_once`. The `set_once` message "Your legal name can't be changed." is gone.
- **The data export.** `profile.legal_name` is removed. Removing a key breaks readers, so `format_version` becomes `"4"` (`docs/data-export.md`).
- **The admin reveal.** It shows the first and last name as two values. New `player.personal_data_view` events name `birth_month`, `birth_year`, `first_name`, `gender_division`, and `last_name` in `fields`. Events recorded before this keep `legal_name`: the audit log is append-only, so they are not rewritten. The permission check, the recent MFA step, and the deferred encrypted fields on the list and detail pages do not change.
- **The permission text.** `players.view_personal_data` reads "Can view a player's first and last name, birth year and month, and gender division". A generated `AlterModelOptions` migration (`players.0026`) changes the model state, and a data migration (`players.0027`) renames the stored permission row, since Django never renames one. Neither changes the schema.
- **The domain term.** `CONTEXT.md` replaces "Legal Name" with "First and Last Name". Identity checks and Organizer verification use the first and last name.

## Consequences

- A client that read `legal_name` must join `first_name` and `last_name`. The frontend's own code does not read it; its generated API types, schema copy, and mocks name it and are regenerated there.
- A data export reader written for format `"3"` finds no `profile.legal_name` in format `"4"`.
- The audit log holds `player.personal_data_view` events of both shapes. A reader that lists the revealed fields handles both.
- The migrations change only the model state and one permission row's text, so they are safe while the old release still serves. The old release still returns `legal_name` until it is replaced.
