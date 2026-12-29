# 0167. The rating card and the rating change email do not say "Provisional"

- Status: Proposed
- Date: 2026-12-26
- Updated: 2026-12-29 (#909: the API's descriptions no longer tell apps to show the word)
- Amends: [ADR 0140](0140-public-rating-card.md) (the card no longer says whether a rating is provisional)
- Amends: [ADR 0145](0145-rating-change-emails.md) (the email no longer calls a rating provisional)
- Amends: [ADR 0141](0141-rating-card-script.md) (the full card also has room beside a scrollbar)

This answers issue #864. The project owner decided it there.

## Context

The rating card and the rating change email called a rating "Provisional" when it was `provisional or not established`. That one word hid two reasons:

- **The rating is not established yet.** The reliability level already shows this, because such a rating is never "Reliable".
- **The rating holds live updates that no replay has taken in yet.** An established rating then said "Reliable" and "Provisional" together, which looks like a contradiction.

The word told a reader that the rating may still change. During the pilot, the pilot label already says that. The OPEN app shows only the reliability level.

Hard rule 3 in `CLAUDE.md` said that live updates must be labeled as provisional, without saying where.

## Decision

- **The card and the email do not say "Provisional",** in any theme or size, hidden text included. Each rating keeps its reliability level and the pilot label.
- **The note on a match prediction** says "Ratings change as matches come in, so the estimate can change too", without "provisional" or "replays".
- **The API and the webhooks keep `provisional`,** with the same meaning. What the API tells apps about the field does not change here.
- **Hard rule 3 now says where the label is:** the API's `provisional` field labels live updates, and during the pilot the pilot label covers this for readers.

## Consequences

- A reader cannot see from the card or the email that a rating waits for a recalculation. An app can still read it from the API.
- The card is shorter, so its script and the guide's iframes use shorter heights. Every height published before still fits.
- In the script, the full card now also has room beside a scrollbar. ADR 0141 gave that room to the compact card only, and a full card could keep its scrollbar at some widths.
- For up to five minutes after the release, a card that a browser kept can meet the new, shorter script, and may scroll. ADR 0141 already accepts that.
- When official ratings launch (#548), the pilot label goes away. Decide then whether a rating that waits for a recalculation needs words of its own.

## Alternatives considered

- **Keep the word only for live updates.** Rejected: "Reliable" and "Provisional" would still show together.
- **Keep the word only for a rating that is not established.** Rejected: it repeats what the reliability level says.
- **Remove the field from the API too.** Rejected: it would break partners' apps, and they may need it.
