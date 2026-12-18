# 0139. A deleted player shows as "Deleted player", an inactive one as "Inactive player"

- Status: Accepted
- Amends: [ADR 0015](0015-first-party-match-endpoints.md) (the label of a participant whose Account is inactive)
- Amends: [ADR 0048](0048-account-deletion.md) (how a kept Player is shown in a match)
- Amends: [ADR 0051](0051-player-data-export.md) (the same labels in the data export)
- Amends: [ADR 0078](0078-partner-records-and-head-to-head.md) (the name of the merged partner item)
- Date: 2026-12-18

This answers issue #659.

## Context

A player whose Account is inactive showed to others as "Private player" with no code (ADR 0015). No player can hide their name, so the label read as a setting that does not exist.

An Account is inactive for one of two reasons:

- Account deletion cleared it (ADR 0048). A moderator's removal of a player under 13 runs the same steps (ADR 0059).
- Staff turned it off in the admin. ADR 0045 and ADR 0048 both describe this. The Account and its personal data are still there, and staff can turn it on again.

One label for both would say that an Account was deleted when it was not.

## Decision

- A hidden player whose Account was deleted shows as "Deleted player". Any other hidden player shows as "Inactive player". Both have a null code.
- An Account counts as deleted when it is inactive and its email is a deletion's placeholder (`is_deleted_email`). Only `delete_account` writes one. The stored display name is never read for this.
- The labels are the same everywhere a match response or a partner record shows a player, the data export included.
- Partner records still merge every hidden partner into one item, last, with summed counts. It is named "Deleted player" when every merged partner's Account was deleted, else "Inactive player", which is true of them all.
- Who is hidden does not change: a player whose Account is inactive, from everyone but that Account. An active player is never relabeled, whatever their email or display name.
- The response shape does not change. The data export's `format_version` stays `"4"`, since no key is added, removed, or retyped.

## Consequences

- The email of a partner's Account is now read with the partner records, only to choose the label. It never leaves the server.
- Signed-in players can tell a deleted Account from one that staff turned off. No response says who the player was, or why the Account is inactive. Someone who already knew who played in the match also learns which of the two happened to that player.
- A head-to-head record uses the same labels, but nobody sees one there: an opponent whose Account is inactive is a 404 to everyone else (ADR 0078).
- An app that compares the display name with "Private player" must change. A null code is the sign of a hidden player, not the name.
- The name constants and `is_deleted_email` live in `apps/accounts/deleted.py`, which imports nothing first-party. `apps.accounts.deletion` reaches the match schemas through the data export, so the schemas cannot import it.

## Alternatives not chosen

- **"Deleted player" for every inactive Account.** It is false for one that staff turned off.
- **One merged partner item per label.** Two items would tell a viewer more about which matches belong to the same hidden player, which ADR 0078 avoids.
- **Show the stored display name.** Deletion does store "Deleted player", but an Account that staff turned off still has the player's own name.
