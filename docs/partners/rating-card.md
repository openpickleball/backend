# The rating card

Show a player's rating from OPEN on your own website. OPEN hosts the card, so it always has the current rating with its reliability. It shows a rating only for a player who linked your app with OPEN and let it see their ratings, and only on the websites you register.

You can build and try yours in the partner sandbox first.

The `/embed/v2/` addresses, the `open-rating-card` element, and its attributes are in the [partner contract](../adr/0121-partner-api-versioning-and-deprecation.md). What the card shows and how it looks can change.

## What you need

- A Partner Application approved for production, with `ratings:read`, and approved for Log in with OPEN.
- Your websites, registered as the application's `card_origins`: up to 10 exact origins, such as `https://www.example.org`. No path, and no trailing slash. `https://example.org` and `https://www.example.org` are two origins. Send them when you register the application, or later with `PUT /api/v1/me/partner-applications/{client_id}/card-origins` while signed in as its owner, with two-factor authentication on. A change needs no review.
- Players who linked your app through Log in with OPEN and allowed `ratings:read`.
- A server. A page with no server behind it cannot show a card.

## Ask for the card on your server

With a client credentials token that has `ratings:read`, send up to 100 OPEN Codes:

```bash
curl -s -X POST -H "Authorization: Bearer <access token>" -H "Content-Type: application/json" -d '{"players": ["P-XXXX-XXXX"]}' https://api.openpb.org/api/v1/rating-cards
```

The answer has one item per code, in the order you sent them:

```json
{
  "expires_at": "2026-01-01T13:00:00Z",
  "cards": [
    {
      "player": "P-XXXX-XXXX",
      "card": "<card token>",
      "url": "https://api.openpb.org/embed/v2/cards/<card token>"
    }
  ]
}
```

- A card token works for one hour. Ask for new ones each time you build the page, and do not keep a page with a card in a cache (such as a CDN) for longer than that. After the hour the card says "Rating not available".
- On a page left open for more than an hour, a card that loads late, when the visitor scrolls to it, or one whose `theme` or `size` you change, asks with the old token and says "Rating not available". Set a new `card` value first, or reload the page.
- Every well-formed OPEN Code gets an answer, even one nobody has or a player who did not link your app. The answer never tells you which. The card does not either.
- Never put your client secret or access token in a page. The card token is made to be seen there.

## Put it on your page

```html
<script src="https://api.openpb.org/embed/v2/card.js" async></script>
<open-rating-card card="<card token>"></open-rating-card>
```

Add the script once per page, and one tag for each player. Write the closing tag: without it, the rest of your page ends up inside the card and does not show.

## Options

| Attribute | Values | Default |
| --------- | ------ | ------- |
| `card` | The `card` value your server got from OPEN | none |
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

- If the browser shows its own error or an empty frame in place of the card, it refused to show it. Check that the `card` value is there and is exactly what OPEN sent: a missing or changed one is refused on every site. Then check that the page's origin is in `card_origins`, exactly. With an empty list, no site can show your cards. If your page is itself inside a frame, every page around it must be on a listed origin too.
- Use `/embed/v2/card.js` or `/embed/v1/card.js` on a page, never both.
- Load the script from OPEN, not from a copy. A copy looks for the cards on your own server.
- Use a plain script tag. `type="module"`, `crossorigin`, and `integrity` do not work. OPEN updates the script in place.
- A page that sends `Cross-Origin-Embedder-Policy: require-corp` cannot show the card.
- The browser must support container queries and constructed style sheets. In an older one the tag may show nothing, or leave a lot of empty space below the card.

## Without the script

Use an iframe with the `url` your server got from OPEN, and choose its height yourself:

```html
<iframe
  src="https://api.openpb.org/embed/v2/cards/<card token>"
  title="Rating from OPEN"
  width="500"
  height="300"
  style="border: 0"
  loading="lazy"
  sandbox="allow-popups allow-popups-to-escape-sandbox"
></iframe>
```

Keep the `title`: a screen reader reads it out. The `sandbox` line is optional. Those two permissions let the card's link to the player's OPEN profile open in a new tab.

`theme` and `size` go at the end of the address, such as `?theme=dark&size=full`. Use an iframe: opened in a browser tab, or in another kind of frame, the card shows no rating.

At `compact`, two ratings sit side by side from a width of 272. At `full`, they do from 480. In a narrower frame they are one above the other. A height that fits:

| Width | `compact` | `full` |
| ----- | --------- | ------ |
| 500 | 300 | 490 |
| 320 | 350 | 660 |

Use a width of at least 320 with these heights. A taller frame also works: the card leaves the rest empty. Larger text needs more height, and the frame then scrolls.

## What it shows

- The player's OPEN Code. Never a name.
- The doubles rating, or "No Doubles rating yet". The singles rating too, when the player has one.
- Each rating with two decimals, never below 2.00.
- How reliable each rating is: New, Building, or Reliable.
- When the ratings were last updated: one date, the latest, on the `compact` card, and a date for each rating on the `full` card.
- "Pilot rating": these ratings may change as OPEN refines the system. No OPEN rating is live yet, so do not present them as official.

## "Rating not available"

The card says this whenever it cannot show a rating. It is the same card every time, and it does not say why. The usual reasons:

- the player has not linked your app, did not allow `ratings:read`, or removed your app;
- the card token is more than an hour old;
- your application is suspended, or lost its approval for Log in with OPEN. After a suspension, each player must link your app again;
- the OPEN Code is wrong.

Players aged 13 to 17 can link your app, and their cards show like an adult's. There is no setting for the card in OPEN: linking your app shows it, and removing your app stops it.

You decide who can open the pages that show a card. Tell players about it in your own terms and privacy policy.

## The first version

Pages that use `/embed/v1/card.js` or `/embed/v1/players/{code}/card` still work, but the card there always says "Rating not available". Its address did not say which app was asking. Change them to the version on this page.

## Caching, limits, and privacy

- A browser may keep a card for five minutes. A new rating, or a player removing your app, can take that long to show after a reload. A card that is already on the screen stays until the page is reloaded. A browser may keep the script for an hour.
- One visitor (IP address) can load 300 cards a minute and 20,000 a day. Over that, the card says "Rating not available" with status 429 and a `Retry-After` header.
- The card and the script set and read no cookies, do no tracking, and load nothing from anyone but OPEN. The card itself runs no script.
- Do not copy the numbers out of the card. To use ratings in your own app, use the partner API.

## Try it

The partner sandbox has one player who starts linked to your application. How to show that card on a page of your own is in `docs/partners/sandbox.md`, "Show a rating card".
