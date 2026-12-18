# The rating card

Put a player's OPEN rating on your own page with one iframe. OPEN hosts the card, so it shows the current rating with its reliability. You need no account, key, or script.

## Copy and paste

Replace `P-XXXX-XXXX` with the player's OPEN Code:

```html
<iframe
  src="https://api.openpb.org/embed/v1/players/P-XXXX-XXXX/card"
  title="OPEN rating for P-XXXX-XXXX"
  width="500"
  height="390"
  style="border: 0"
  loading="lazy"
  sandbox="allow-popups allow-popups-to-escape-sandbox"
></iframe>
```

Keep the `title`: a screen reader reads it out. The `sandbox` line is optional. Those two permissions let the card's link to the player's OPEN profile open in a new tab.

## Options

Add them to the address, such as `/card?theme=dark&size=full`. An unknown value gives the default.

| Option | Values | Default |
| ------ | ------ | ------- |
| `theme` | `auto` follows the visitor's light or dark setting, `light`, `dark` | `auto` |
| `size` | `compact`, or `full`, which dates each rating and adds two lines of explanation | `compact` |

Two ratings sit side by side from a width of 500 and one above the other when narrower. A height that fits:

| Width | `compact` | `full` |
| ----- | --------- | ------ |
| 500 | 390 | 520 |
| 320 | 560 | 720 |

The card works from 320 wide. Larger text needs more height, and the frame then scrolls.

## What it shows

- The player's OPEN Code. Never a name.
- The doubles rating, or "No Doubles rating yet". The singles rating too, when the player has one.
- How reliable each rating is: New, Building, or Reliable.
- "Provisional" when a rating may still change soon.
- When the ratings were last updated: one date, the latest, on the `compact` card, and a date for each rating on the `full` card.
- "Demonstration": these numbers are for trying things out while the rating method is being built. They are not official OPEN ratings, so do not present them as official.

## "Rating not available"

OPEN shows a card only for a player who is 18 or older and turned on the public rating card in their OPEN privacy settings. It is off for everyone at first, so ask the player to turn it on.

For anyone else, and for a wrong code, the card says "Rating not available". It is the same card every time, and it does not say why.

## Caching, limits, and privacy

- A browser may keep a card for five minutes. A new rating, or a player turning the card off, can take that long to show.
- One visitor (IP address) can load 300 cards a minute and 20,000 a day. Over that, the card says "Rating not available" with status 429 and a `Retry-After` header.
- The card sets no cookies, runs no script, and loads nothing from anyone but OPEN.
- Do not copy the numbers out of the card. To use ratings in your own app, use the partner API.

## Try it

The partner sandbox has one player with the card on. `sandbox_setup` prints the card's address: see `docs/partners/sandbox.md`.
