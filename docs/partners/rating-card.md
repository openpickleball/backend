# The rating card

Put a player's OPEN rating on your own page with one script and one tag, or with an iframe. OPEN hosts the card, so it shows the current rating with its reliability. You need no account or key.

## Copy and paste

Replace `P-XXXX-XXXX` with the player's OPEN Code:

```html
<script src="https://api.openpb.org/embed/v1/card.js" async></script>
<open-rating-card open-id="P-XXXX-XXXX"></open-rating-card>
```

Add the script once per page, and one tag for each player. Write the closing tag: without it, the rest of your page ends up inside the card and does not show.

## Options

| Attribute | Values | Default |
| --------- | ------ | ------- |
| `open-id` | The player's OPEN Code | none |
| `theme` | `auto` follows the visitor's light or dark setting, `light`, `dark` | `auto` |
| `size` | `compact`, or `full`, which dates each rating and adds two lines of explanation | `compact` |

An unknown `theme` or `size` gives the default. You can change an attribute at any time, and the card follows.

## Size

The card fills its space up to 500 pixels wide. It sets its own height, which depends only on its width, its `size`, and the visitor's text size. To change the width, style the tag:

```css
open-rating-card {
  max-width: 400px;
}
```

Give it at least 240 pixels. In a narrower space it may scroll. On a phone, let a row of cards wrap (`flex-wrap: wrap`) and use one column in a grid.

The height always has room for two ratings, because the card does not tell your page what it shows. So some cards have empty space in them. At `compact`, "Rating not available" sits in the middle of its space.

## If your page has a Content Security Policy

Add OPEN's address to these two, beside what you already allow (such as `'self'`). Nothing inline is needed:

```
script-src https://api.openpb.org; frame-src https://api.openpb.org
```

## If the card does not show

- Load the script from OPEN, not from a copy. A copy looks for the cards on your own server.
- Use a plain script tag. `type="module"`, `crossorigin`, and `integrity` do not work. OPEN updates the script in place.
- A page that sends `Cross-Origin-Embedder-Policy: require-corp` cannot show the card.
- The browser must support container queries and constructed style sheets. In an older one the tag may show nothing, or leave a lot of empty space below the card.

## Without the script

Use an iframe, and choose its height yourself:

```html
<iframe
  src="https://api.openpb.org/embed/v1/players/P-XXXX-XXXX/card"
  title="OPEN rating for P-XXXX-XXXX"
  width="500"
  height="320"
  style="border: 0"
  loading="lazy"
  sandbox="allow-popups allow-popups-to-escape-sandbox"
></iframe>
```

Keep the `title`: a screen reader reads it out. The `sandbox` line is optional. Those two permissions let the card's link to the player's OPEN profile open in a new tab.

`theme` and `size` go in the address, such as `/card?theme=dark&size=full`.

At `compact`, two ratings sit side by side from a width of 272. At `full`, they do from 480. In a narrower frame they are one above the other. A height that fits:

| Width | `compact` | `full` |
| ----- | --------- | ------ |
| 500 | 320 | 520 |
| 320 | 370 | 720 |

Use a width of at least 320 with these heights. A taller frame also works: the card leaves the rest empty. Larger text needs more height, and the frame then scrolls.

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

- A browser may keep a card for five minutes. A new rating, or a player turning the card off, can take that long to show. A browser may keep the script for an hour.
- One visitor (IP address) can load 300 cards a minute and 20,000 a day. Over that, the card says "Rating not available" with status 429 and a `Retry-After` header.
- The card and the script set and read no cookies, do no tracking, and load nothing from anyone but OPEN. The card itself runs no script.
- Do not copy the numbers out of the card. To use ratings in your own app, use the partner API.

## Try it

The partner sandbox has one player with the card on. How to show that card on a page of your own is in `docs/partners/sandbox.md`, "Show a rating card".
