# 0140. A public rating card that any website can frame

- Status: Proposed
- Amends: [ADR 0031](0031-rating-lookup-and-history.md) (one rating read needs no sign-in: the card of an adult who turned it on)
- Amends: [ADR 0009](0009-personal-data.md) (a new setting lets an adult show their ratings to anyone)
- Amends: [ADR 0040](0040-security-headers-and-cookies.md) (one route may be framed, and its two font files answer any origin)
- Amends: [ADR 0051](0051-player-data-export.md) (the privacy object holds `public_card`)
- Amends: [ADR 0074](0074-player-rankings.md) (a player's ratings may show without sign-in; rankings may not)
- Amends: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (current ratings may show without sign-in; everything else it lists still needs it)
- Amended by: [ADR 0141](0141-rating-card-script.md) (#121: a script that puts the card on a page)
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: the card shows only on apps the player linked, through a signed v2 address; `public_card` goes and the v1 card turns neutral)
- Amended by: [ADR 0167](0167-no-provisional-label-for-readers.md) (#864: the card no longer says whether a rating is provisional)
- Date: 2026-12-18
- Updated: 2026-12-19 (#96: a shorter compact card)

This answers issue #96.

## Context

Clubs and platforms want to show a player's OPEN rating on their own pages. If each builds its own card, a rating will appear somewhere without its reliability or its demonstration label, and old copies will stay around. A card that OPEN hosts keeps both right.

Every rating read so far needs sign-in (ADR 0031), and ADR 0002 left the embeddable card to its own decision. A visitor to a club's site has no OPEN Account.

## Decision

### The card

- `GET /embed/v1/players/{code}/card` is a plain HTML page that Django renders, for use in an iframe. It has no script. `theme` is `auto` (the default), `light`, or `dark`, and `size` is `compact` (the default) or `full`. An unknown value falls back to the default, so a typo never breaks a page.
- It shows the OPEN Code, and the doubles and singles ratings, each with its reliability level, whether it is provisional, and the demonstration label. No size or theme leaves one of these out. The full card dates each rating. The compact card shows one date, the latest of them. It shows no name.
- A doubles category is never shown. It would name the player's gender division (ADR 0024).
- Doubles always has a tile, which says "No Doubles rating yet" without a rating. With no singles rating, the card does not mention singles at all, hidden text included.
- The card looks like the OPEN app's own ratings card: the same tiles in the same order, words, reliability ring, badge, colors, and fonts. The reliability is the level, with no number, as in the app. The card differs only here:
  - It says whether a rating is provisional, and when the ratings were last updated. Issue #96 asks for both, because the card stands alone.
  - The app explains its labels behind buttons, which need a script. The full card prints two of those sentences instead, and the compact card leaves them to the linked profile.
  - The "Demonstration" badge is plain text, and each rating also carries "Demonstration rating" for a screen reader.
  - One tile takes the whole row, where the app leaves half of it empty.
  - The compact card is shorter, because its frame must have room for two ratings whoever it shows. Its two tiles are smaller and sit side by side on a phone, where the app puts one above the other. In a frame under 17em wide (272 pixels at the usual text size) they are one above the other here too. The OPEN Code is beside the wordmark where it fits. The full card keeps the app's sizes.
  - It carries the OPEN wordmark, the OPEN Code, and a link to the player's OPEN profile, which opens in a new tab. In the app, the page around the card has these.
  - Its title is "Ratings". The app's profile page titles the same card "Current ratings".
  - Under the tiles of a player with no rating, the app adds a sentence that uses the player's name. The card leaves it out, because it shows no name.

### Who is shown

- A new privacy setting, `public_card`, off for every new and existing player. Only a player known to be 18 or older can turn it on. Turning it off always works, and Account deletion turns it off.
- It is a boolean outside the visibility settings. Their widest level is "every signed-in Account", and this one means anyone on the internet.
- One function, `public_card_shown()`, decides on every request: the setting is on, the Account is active, the birth year and month are both there, and the player is an adult. Anything missing means no.
- Everyone else gets one neutral card, "Rating not available": an unknown or malformed code, a player who did not turn it on, a player under 18, an inactive or deleted Account. The body, the status (200), and the headers are the same for all, and the code is never repeated. So the card does not say whether a code exists or why a rating is missing. On the compact card its content is in the middle of the frame, since the frame is as tall as for two ratings.
- A path whose code is empty or holds a slash is not a card address. It gets the site's 404, which depends only on the shape of the URL and says nothing about a player.

### Framing, cookies, and caching

- The card's route alone sends `frame-ancestors *` and no `X-Frame-Options`. There is no list of allowed sites: the card shows only what the player made public, and has no form, script, or sign-in to misuse. Its own policy is `default-src 'none'` with OPEN's own styles, images, and fonts, always enforced. Every other route still refuses framing, other paths under `/embed/` included.
- `EmbedCookiesMiddleware` takes every cookie off a request under `/embed/`, before the session middleware. Otherwise a signed-in player who opened a club's page could have their session extended, or a cookie set, by a card they never asked for.
- A 200 answer is `Cache-Control: private, max-age=300`, so a card that was turned off can stay in a browser that already has it for five minutes. It is never `public`: a shared cache in front of OPEN would go on showing the card to new visitors after the player turned it off or deleted their Account. There is no server cache.
- The card has its own per-IP limits, `EMBED_CARD_THROTTLE_PER_MINUTE` (300) and `EMBED_CARD_THROTTLE_PER_DAY` (20000), since one page can hold many cards. Over the limit, the answer is the neutral card with status 429.
- The card sends `Referrer-Policy: no-referrer` and `X-Robots-Tag: noindex`.

### Fonts

- Krona One and Instrument Sans come from OPEN's own static files, unchanged from `openpickleball/brand-assets`, with their license texts beside them. No page view reaches a third party.
- A frame with a `sandbox` attribute has an opaque origin, so its font requests are cross-origin. The card's font files send `Access-Control-Allow-Origin: *`. No other static file does.

## Consequences

- There is no JSON form of the card and no change to the API's CORS rules. An app that wants the numbers uses the partner API (ADR 0086).
- Anyone can copy what a card shows. The setting's description says that anyone on the internet can see it.
- An adult who turned the card on but has no rating yet gets a card with their code and "No Doubles rating yet". That does say they turned it on, which is what they chose to make public.
- The per-IP limit trusts the `do-connecting-ip` header, like every other per-IP limit (ADR 0030).
- A change to the app's ratings card needs the same change here. The two are in different repositories, and no test compares them.

## Alternatives not chosen

- **A public JSON endpoint and a script that draws the card.** It would give the numbers without their labels, and need CORS for every site.
- **A list of sites that may frame the card.** It is upkeep for no gain, since the card shows only what is public.
- **The card on for every adult.** A rating anyone can read is the player's choice to make.
- **A 404 for an unknown code.** It would tell unknown codes from players who did not turn the card on.
- **`allow-same-origin` in the documented `sandbox`, in place of the font header.** It gives the frame more than it needs, and a site that left it out would silently get the wrong fonts.
