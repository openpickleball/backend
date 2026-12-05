# 0093. Keep signup details until the Player exists

- Status: Proposed
- Date: 2026-12-05
- Amends: [ADR 0009](0009-personal-data.md) (where a new Account's details may live before the Player exists), [ADR 0017](0017-signup-age-screen.md) (the age is no longer held only in the signup session), [ADR 0022](0022-name-and-place-at-signup.md) (the name and place are kept with the age, and the Player is made on verification)

This answers issue #476.

## Context

Signup takes the first and last name, the birth year and month, the gender division, and the city and region (ADR 0017, ADR 0019, ADR 0022). They were held only in the signup session (`open_signup_details`). The Player was made later, by `POST /api/v1/me/player`, after the email was verified. When the session was gone by then, so were the details, and the app had to ask for them again. That happens when the player verifies on another device or browser, resets the password (a reset ends every session), logs out, or lets the session expire. It happened in production. ADR 0017 accepted it; for players it looks broken.

The maintainer decided on the issue: keep the details of an Account that never verifies for 30 days, then delete them; and make the Player inside the verification step, in the same transaction, not in a task after it.

## Decision

- **A row per new Account.** Signup stores the details in `players.SignupHold`, one row per Account, in the transaction that creates the Account (`SignupInput.try_save`). It holds the fields the session hold holds, nothing more: the first and last name, the birth year and month, the gender division (all encrypted with `apps.encryption.fields`, ADR 0046), and the city and region (plain, as on the Player). Its `__str__` names the row id only. It has no admin and no API.
- **A taken address writes no row.** A signup with an address that is already a login creates no Account, so it writes no row. The session is written as before for both answers, so the answer does not reveal whether the address was taken (ADR 0014).
- **The Player is made on verification.** When the Account's login address (`User.email`) is verified, `AccountAdapter.confirm_email` makes the Player from the row through `create_player()` and deletes the row, in the verification's transaction (`create_player_from_hold`). It locks the Account first, the order Account deletion and `create_player()` use. Any other address, an Account that already has a Player, and an Account without a row make nothing. The create runs in a savepoint: when `create_player()` refuses (`ValidationError`), the Player and the delete roll back, the row stays, one warning names only the Account's row id and the error class, and the verification still succeeds.
- **The create endpoint is the fallback.** `POST /api/v1/me/player` reads the row first, then the session hold, then the body, and deletes the row once the Player exists or the Account already has one (409). Its answers and the OpenAPI document do not change.
- **The session hold stays for now.** Sign-ups that started before the row existed have only the session hold; the create endpoint still reads it. Removing it is left to a later issue.
- **The age refusal.** Signup refuses an under-13 or future age before any Account exists, so no row can hold one. The create on verification therefore never needs the session's refusal flag. `create_player()` judges the age again anyway, and a player aged 13 to 17 starts with private settings and "First L." as before.
- **Retention.** The row is deleted when the Player is made, by Account deletion (`delete_account`, on both its paths, so the under-13 removal too), and by a daily sweep (`sweep_signup_holds`, beat `sweep-signup-holds` at 04:35, default queue) once it is older than `SIGNUP_HOLD_DAYS` (30). The never-verified Account itself is not deleted.
- **Export.** The data export has a `signup_hold` section with the row's details, null when there is none. Adding a section keeps old readers working, so the format version stays `"1"`.

## Consequences

- A new player enters the details once. The Player exists as soon as the login address is verified, on any device.
- For up to 30 days, an unverified Account's details are in the database, encrypted. Before, they sat in the session table in plain text for the session's life. The inventory lists the row and its retention.
- Verifying an address now writes a Player in the same transaction. A bug that raised anything but `ValidationError` there would fail verification, so the failure path has its own test.
- Two holds exist while old sign-ups finish: the row and the session hold. The row wins.
