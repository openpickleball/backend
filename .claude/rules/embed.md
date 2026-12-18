---
paths:
  - "apps/embed/**"
  - "apps/players/public_card.py"
  - "config/static_headers.py"
  - "docs/partners/rating-card.md"
---

## Rating card

ADR 0140 (#96) and, for `card.js`, ADR 0141 (#121) record these decisions. The card is the one rating read without sign-in, so a way around its rules is a security bug (hard rule 8).

- `GET /embed/v1/players/{code}/card` (`apps/embed/views.py`) is plain HTML from Django, outside the API: no script, no inline style, no JSON form, no CORS header. `theme` is `auto`, `light`, or `dark`, `size` is `compact` or `full`, and an unknown value is the default.
- Only `apps.players.public_card.public_card_shown()` decides who is shown: `public_card` on, an active Account, and a known adult (birth year and month both there, 18 on the age limit date). It is judged on every request. Never show a card another way.
- Everyone else gets the neutral card with the same body, status 200, and headers, and never the code that was asked for. A new reason to hide a player goes in `HIDDEN` in `apps/embed/tests/test_card_visibility.py`, which compares the bytes. An unknown and an opted-out code run the same one query.
- It shows `singles` and `doubles` only, never a category (ADR 0024), and never a name or another personal detail. Doubles always has a tile ("No Doubles rating yet" when unrated, so an opted-in adult with no rating is shown). With no singles rating, nothing in the page mentions singles, hidden text included. Every rating carries its reliability level, its provisional status, and the demonstration label, in every theme and size. The full card dates each rating, and the compact card shows one date, the latest. Values come from `rating_out(state, own=False)`, formatted only (hard rule 2).
- It looks like the OPEN app's ratings card (the frontend's `ratings-card.svelte`, `reliability-meter`, `demonstration-badge`, and the tokens in `layout.css`). Change the two together. The level is shown in words and a ring, with no number. Colors are set only in the theme blocks of `card.css`, and `test_card_contrast.py` checks them.
- The view's own policy is always enforced: `default-src 'none'`, OPEN's own styles, images, and fonts, and `frame-ancestors *`, with no `X-Frame-Options`. Add no other source. No other route may be framed, a 404 under `/embed/` included (`config/tests/test_security_headers.py`).
- `EmbedCookiesMiddleware`, right before `SessionMiddleware`, takes every cookie off a request under `/embed/` and `Cookie` out of `Vary`. Nothing under `/embed/` may read or set a cookie or know who is signed in. The template is rendered without the request for the same reason. Both views are `csrf_exempt` so that another method is a 405, not a 403: keep every embed route read-only.
- `CardThrottle` counts per client IP (`EMBED_CARD_THROTTLE_PER_MINUTE`, `EMBED_CARD_THROTTLE_PER_DAY`). Over the limit: the neutral card, 429, `Retry-After`, `Cache-Control: no-store`, still framed. A 200, the neutral card included, is `private, max-age=300`, never `public`: a shared cache would go on showing a card after the player turned it off.
- The fonts in `static/embed/fonts/` are brand-assets' files with their license texts, unchanged (a test pins the fonts' hashes, and the whitespace hook skips the folder). `config/static_headers.py` adds `Access-Control-Allow-Origin: *` to those `.woff2` files only, for a sandboxed frame. `runserver` serves static files without WhiteNoise, so a sandboxed frame falls back to a system font there.
- `GET /embed/v1/card.js` (`apps/embed/card.js`, read once at import, so restart the server after an edit) defines `<open-rating-card open-id theme size>`. It shows the card above in an iframe and draws nothing. The route, the element's name, and its attributes are a contract with partners. The script is the same for everyone, so unlike a card it is `public, max-age=3600`, on the 200 and 304 only.
- The script runs on other people's pages: no cookie, storage, tracking, global, or request of its own, no attribute value in HTML or anywhere in the address but its checked place, and nothing that a strict Content Security Policy or trusted types refuse. Never let it, or the card, tell the page anything about the player, the card's height included.
- Its heights must hold two ratings at every width from 240. A change to `card.css` or `card.html` that makes the card taller changes them in `card.js` too. `test_card_script_browser.py` measures the real card in the installed Chrome: without one it is skipped locally and fails in CI.
