# 0149. The rating card shows only on apps the player linked

- Status: Proposed
- Date: 2026-12-20
- Amends: [ADR 0140](0140-public-rating-card.md) (who is shown, the card's address, and who may frame it; the card's content, look, cookies rule, throttle, fonts, and caching stay)
- Amends: [ADR 0141](0141-rating-card-script.md) (a v2 script whose element takes a signed card address in place of an OPEN Code; the heights and the rest stay)
- Amends: [ADR 0009](0009-personal-data.md) (the `public_card` setting is gone; a Linked App with `ratings:read` can show a player's card, with their ratings, to visitors who are not signed in)
- Amends: [ADR 0040](0040-security-headers-and-cookies.md) (the v2 card's `frame-ancestors` is its application's own list of origins, not `*`)
- Amends: [ADR 0051](0051-player-data-export.md) (`profile.privacy` loses `public_card`, so `format_version` is `"6"`)
- Amends: [ADR 0115](0115-log-in-with-open.md) (the consent text for `ratings:read` says the app can show the player's rating card on its website)
- Amends: [ADR 0116](0116-remembered-link-consent.md) (a Link Consent that holds `ratings:read` also allows the app's rating cards of that player)
- Amends: [ADR 0117](0117-player-removes-a-linked-app.md) (removing a Linked App also stops its rating cards of that player)

This answers the first task of issue #717. It records the project owner's decision of 2026-12-19 (openpickleball/frontend#754, #95). Nothing in it is built yet.

## Context

ADR 0140 and ADR 0141 built a card that any website can frame. It shows the ratings of an adult who turned on `public_card`. v0.2.0 shipped it. The app has no control for the setting, so in production no card shows a rating.

On 2026-12-19 the project owner decided three things, on openpickleball/frontend#754 and on #95:

1. There is no on or off setting for players.
2. A player's card works only on a site or app the player has connected to OPEN. Connecting is the consent.
3. Players aged 13 to 17 are included, under the same rules as adults.

The built card cannot meet these. Its address is a plain public address that names only a player. It does not know which site frames it: the framing site's address, the `Referer`, can be missing, and the script's frame sends none anyway (`referrerpolicy="no-referrer"`, ADR 0141). A plain address can also be copied to any site. The card can show ratings only where it knows the app and can check that the player linked it. An app's client secret must never reach a browser.

A partner with `ratings:read` can already read any shared player's ratings through the API by OPEN Code (ADR 0086). The card adds one thing: those ratings, with their labels, shown to visitors of the app's site who are not signed in to OPEN.

## Decision

### How the card knows which app is asking

**1. The app's server asks for a signed card address.**

- A new partner operation, `create_rating_cards` (`POST /api/v1/rating-cards`), takes up to 100 OPEN Codes and returns a card address for each. It needs a client credentials token with `ratings:read` in its Scope Set (ADR 0068). A player's token is not needed: the app shows the card when the player is not there.
- The address is `/embed/v2/cards/{token}`. OPEN signs the token with Django's signer and its own salt. It holds the application's `client_id`, the OPEN Code, and when it was made. It expires `RATING_CARD_URL_SECONDS` after it was made (3600, fixed). The signer uses `SECRET_KEY`, so a key rotation can keep old tokens valid with Django's `SECRET_KEY_FALLBACKS`. OPEN does not set that setting today. `theme` and `size` stay unsigned query options, as in ADR 0140.
- The operation answers the same way for every well-formed code. An unknown code, a player who did not link the app, and a player who may not be shared all get an address, and that address shows the neutral card. A malformed code is a 422 on its field, from its shape only. So the operation says nothing about a player, and one function still decides who is shown (point 2).
- The token is not a secret from the app's visitors, who see it in the page. OPEN keeps it out of its request logs and Sentry, like the Link Request handle (ADR 0115).
- The app's client secret stays on the app's server. Nothing in the card or the script needs it.

### Who is shown

**2. The card is checked on every request.** One function decides. It replaces `public_card_shown()`. Anything missing means the neutral card:

- the signature is valid and the token has not expired;
- the application still exists, has production approval and linking approval, and is not suspended or revoked;
- the code names a Player who may be shared with partners (`shared_with_partners`, ADR 0123): an active Account, a birth year and month that were not removed, and not under 13. A player aged 13 to 17 passes like an adult;
- that Player's Account has the application as a Linked App with `ratings:read` among its scopes (point 3).

Everyone else gets the neutral card of ADR 0140, "Rating not available", with status 200 and the same body. It never says whether a code exists or why a rating is missing.

### What counts as connected

**3. A Linked App with `ratings:read`.**

- The application is a Linked App of the player's Account by ADR 0117's one rule (decision 8: a Link Consent, a live player token, an unexchanged authorization code, or the player's own `oauth_linked` Platform Player Link). `ratings:read` is among the Linked App's scopes (ADR 0117 decision 9's union). This is what the player sees on their connected apps page, so what they can see is what they can remove.
- `profile:read` or `eligibility:read` alone does not count. The card shows ratings, so the player must have allowed the app to see ratings.
- An Organizer's `organizer_confirmed` Platform Player Link never counts. The player did not make it (ADR 0083, ADR 0117 decision 8).
- Client credentials tokens never count. They have no player.
- The build uses one narrow check for one Account and one application, not the full list that `linked_apps()` builds.

### Which sites may frame it

**4. Each application lists its card origins.**

- A Partner Application gains `card_origins`: up to 10 exact https origins (scheme, host, and port, no path) where its cards may be framed. In the local partner sandbox, `http` on a loopback host is allowed too. The owner sets them at registration and can change them with a new owner operation. They need no moderator review. They only narrow where the app's own signed cards may be framed, and the app could show the same ratings itself through `ratings:read`.
- A v2 card's `frame-ancestors` is the token's application's `card_origins`, or `'none'` when it has none or the token is not valid. It depends only on the token, never on the player, so every answer for one token has the same headers, neutral or not. `X-Frame-Options` stays off the card route only, as in ADR 0140.
- A browser sends `Sec-Fetch-Dest`. When it is present and is not `iframe`, the answer is the neutral card, so a copied address opened in a browser tab shows no rating. When it is missing (an old browser, or a program that is not a browser), the other checks still apply. The card sends `Vary: Sec-Fetch-Dest`.

### The limits of copying

**5. What a copied address or copied HTML can and cannot do.**

- Another site frames a copied address, or copies the script and the element with a copied token: the browser refuses the frame (`frame-ancestors`).
- A copied address opened in a browser tab: the neutral card.
- A program that is not a browser, with a copied address: it can read that one card's HTML until the token expires, at most one hour after the token was made, and only while the player keeps the app linked. Those are the same ratings the app can already read and pass on through the API. What an app does with ratings it read is covered by the sharing rules its owner accepted (`sharing_rules_accepted_at`), not by the card.
- A visitor can always copy what they see on a card, as ADR 0140 says.

### When the player removes the app

**6. New requests stop at once. A loaded card stays until the page reloads.**

- These all give the neutral card to every new request for that app's card of that player, at once, whatever the token's expiry: removing the Linked App (ADR 0117); a moderator's suspension, revocation, or withdrawal of linking approval; Account deletion; an inactive Account; and a moderator's removal of the birth year and month. The operation still returns addresses for that player, and they show the neutral card.
- A card already on a visitor's screen stays until the page is reloaded or left. The card has no script and makes no request after it loads (ADR 0141). A reload within five minutes of loading it may show the browser's own copy (`Cache-Control: private, max-age=300`, unchanged from ADR 0140). After that, the neutral card. It is never `public`, so no shared cache may keep it.
- The app must not keep a card's address longer than the token lasts. A page that keeps the address in its own cache (a CDN in front of the app) shows the neutral card after the token expires. The partner guide says so.

### The current addresses

**7. A new version replaces v1, and v1 turns neutral.**

- `/embed/v1/players/{code}/card` and `/embed/v1/card.js` stay at their addresses, so pages that use them do not break. From the build's release on, the v1 card is the neutral card for every code. The v1 script keeps working and shows that card. A later release may remove both, with a note in the release changelog. The v1 card cannot be changed in place to meet the decision: its address names only a player, and anyone can make it.
- The new card is `/embed/v2/cards/{token}`, and the new script is `/embed/v2/card.js`. The script defines the same element, `<open-rating-card>`, with a `card` attribute that holds the token, and `theme` and `size` as before. A page uses one of the two scripts, not both.
- Everything else in ADR 0140 and ADR 0141 stays for v2: no script in the card, no cookies (`EmbedCookiesMiddleware`), the per-IP limits, the neutral card with status 200 and the same body, the fonts, the fixed heights, and the content and look.
- Partners are not pointed at either card until the build ships and a Privacy Policy version that covers it is live (#717, "Until this lands").

**8. `public_card` goes.** The build removes the setting from the model (a migration drops the column), from the API (`GET` and `PATCH /api/v1/me/player`), from the data export (`profile.privacy` loses `public_card`, so `format_version` becomes `"6"`, as each removed key did before), from the sandbox data, and from the personal data inventory. No player changes anything about the card.

### The consent screen, and players who linked before

**9. The player is told on the consent screen.**

- The consent text for `ratings:read` (`CONSENT_DESCRIPTIONS` in `apps/partners/scopes.py`) changes from "See OPEN ratings, yours included, as any partner can." to "See OPEN ratings, yours included, and show your rating card on its own website, where anyone who visits can see it."
- A player who linked an app before this change keeps their Link Consent, and is not asked again. There are no real players yet. The pilot reset (#711) erases every Account before the pilot opens. And the card shows ratings only after a new Privacy Policy version that describes it is live, which every existing Account must accept before it goes on using OPEN (ADR 0082). If real players exist when the build ships, this point must be decided again before it ships.

### Off until the Privacy Policy lists it

**10. `RATING_CARDS_ENABLED`** is false unless set, like ADR 0145's email setting. While it is off, every v2 card is the neutral card. The operation still answers, so partners can build against it in the sandbox, where the sandbox setup turns it on. It is turned on in production only after a published Privacy Policy version holds the text below. The v1 card is neutral whether it is on or off.

### Players aged 13 to 17

**11.** Players aged 13 to 17 are shown like adults, under the same rules (the owner's decision 3, and ADR 0123). Their before-18 privacy defaults and locks do not change, and none of them governs the card. The card still shows no name, picture, age, or division (ADR 0140).

## Privacy Policy text needed

The published Privacy Policy (version 25) does not mention the card. It says profiles are only for signed-in players. Before `RATING_CARDS_ENABLED` goes on, a policy version must add the passages below. They can go in the same weekly version as other pending changes (openpickleball/frontend#778 collects them). Each is written to be quoted as is. The card shows ratings only after a published policy version holds this text.

In "Who can see what", after "Profiles are only for signed-in players. Visitors who are not signed in can't see them.":

> One exception: your rating card. If you link your OPEN account to a partner app and allow it to see your ratings, that app can show your rating card on its own website. Anyone who visits that website can see the card, without signing in. This includes players aged 13 to 17. See "Your rating card on partner websites" below.

In "Partner apps", as a new item after "Your age and gender division":

> Your rating card on partner websites: if you link your OPEN account to an app and allow it to see your ratings, the app will be able to show a small card from OPEN on its website. The card will show your OPEN Code, your singles and doubles ratings, how reliable each one is, whether each one is provisional, when they were last updated, and that they are demonstration ratings. It will never show your name, picture, age, gender division, or city and region. Anyone who visits that website will be able to see it, signed in or not. It will work only on the websites that app has registered with OPEN, and only while you keep the app linked. OPEN won't show it on other websites. There is no setting to turn the card off: to stop it, remove the app. This includes players aged 13 to 17, under the same rules as adults.

In "Partner apps", "Apps you allow", at the end:

> When an app asks to see your ratings, the OPEN page that asks you will say that the app can also show your rating card on its website.

In "Partner apps", "Removing an app", at the end:

> Removing the app will also stop your rating card on its website. A page that is already open may keep showing the card until it is reloaded. A reload within 5 minutes of the card loading may show your browser's saved copy. The app can still look up your ratings, as any partner app can, but it can't show OPEN's card of them.

In "Cookies and browser storage", under a new heading "On partner websites":

> When a partner website shows a rating card, your browser loads the card from OPEN's server, api.openpb.org. OPEN sets no cookies with the card, reads none, and saves nothing in your browser. OPEN doesn't learn who you are from it, even if you are signed in to OPEN. Cloudflare may set its __cf_bm cookie for api.openpb.org, as described in "In the OPEN app" above. OPEN's server sees your IP address, as with any visit, to limit how many cards one address can load.

## Consequences

- A player's card shows only where they chose, and stops when they remove the app. No player needs to find a setting.
- An app must call OPEN from its server to show a card, so a static page with no server can't show one. That is the price of knowing the app.
- The card costs one more lookup per request (the Linked App check), under the same per-IP limits.
- Every page that used the v1 card or script shows "Rating not available" from the build's release on. No partner was pointed at it, and in production no player turned it on.
- A change to ADR 0117's rule for Linked Apps or their scopes now also changes who is shown on cards.
- `frame-ancestors` is no longer the same for every card, so `config/tests/test_security_headers.py` and ADR 0040's rule change for the v2 route only.

## Alternatives not chosen

- **Check the framing site's address (the `Referer` or `Origin`).** It can be missing, and the script's own `no-referrer` and many sites' policies remove it. It is not a check.
- **Put the client secret, or a token made from it, in the page.** A secret in a browser is no secret.
- **A token that never expires.** A copied address would work for as long as the player keeps the app linked.
- **A player's token in the card address.** It would put the player's own access in a public page, and the app shows cards when the player is not there.
- **Changing the v1 address in place.** It names only a player, so it cannot know the app. A new version keeps the v1 contract honest.
- **`frame-ancestors` from the redirect URIs.** The sign-in host is often not the page host, and a redirect URI means something else.
- **Asking every player who linked before the change again.** No real player exists yet, and the pilot reset erases every Account (point 9).
- **An on or off setting.** The owner decided there is none.

## Work left in #717 (not done here)

- `create_rating_cards` and its signed token, with `RATING_CARD_URL_SECONDS`, kept out of request logs and Sentry.
- `card_origins` on the Partner Application, set at registration, and its owner operation.
- The v2 card (`/embed/v2/cards/{token}`) with its per-application `frame-ancestors`, the `Sec-Fetch-Dest` check, and `Vary: Sec-Fetch-Dest`; and the v2 script (`/embed/v2/card.js`) with its `card` attribute.
- The v1 card always neutral, and the v1 script showing it.
- The one check function that replaces `public_card_shown()`.
- `RATING_CARDS_ENABLED`, off unless set, and on in the sandbox setup.
- Removing `public_card`: the migration, the API, the export (`format_version` `"6"`), the sandbox data, and the personal data inventory.
- The new consent text for `ratings:read`.
- Tests for every hidden case in `HIDDEN` (`apps/embed/tests/test_card_visibility.py`), plus an expired token, a token for another app's origins, an app the player removed, a token signed with another key, `Sec-Fetch-Dest: document`, and a player with only an Organizer's link.
- Updates to `docs/partners/rating-card.md`, `docs/partners/sandbox.md`, `.claude/rules/embed.md`, CONTEXT.md, `openapi/openapi.json`, and `docs/partners/error-codes.md`.
- A comment on openpickleball/frontend#754 (closed) with what the app needs. The policy text goes to openpickleball/frontend#778.
