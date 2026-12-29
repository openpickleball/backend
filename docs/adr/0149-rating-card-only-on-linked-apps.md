# 0149. The rating card shows only on apps the player linked

- Status: Accepted
- Date: 2026-12-20
- Amends: [ADR 0140](0140-public-rating-card.md) (who is shown, the card's address, who may frame it, and one added `Vary` header; the card's content, look, cookies rule, throttle, fonts, and `Cache-Control` stay)
- Amends: [ADR 0141](0141-rating-card-script.md) (a v2 script whose element takes a signed card address in place of an OPEN Code; the heights and the rest stay)
- Amends: [ADR 0002](0002-player-identity.md) (no setting decides the card; it shows a linked player's ratings, adult or aged 13 to 17, on that app's registered sites, without an OPEN sign-in, to whoever the app lets see it)
- Amends: [ADR 0009](0009-personal-data.md) (the `public_card` setting is gone; a Linked App with `ratings:read` can show a player's card, with their ratings, to whoever the app lets see it, with no OPEN sign-in)
- Amends: [ADR 0031](0031-rating-lookup-and-history.md) (the one rating read without an OPEN sign-in is the card on a Linked App's registered sites, to whoever the app lets see it, not the card of an adult who turned it on)
- Amends: [ADR 0040](0040-security-headers-and-cookies.md) (the v2 card's `frame-ancestors` is its application's own list of origins, not `*`)
- Amends: [ADR 0051](0051-player-data-export.md) (`profile.privacy` loses `public_card`, so `format_version` is `"7"`)
- Amends: [ADR 0064](0064-organizer-and-application-vetting.md) (the owner can change one part of an application's registration after registering it, its `card_origins`, with MFA and no review)
- Amends: [ADR 0074](0074-player-rankings.md) (current ratings show on the card of a player who linked an app, adult or aged 13 to 17, without an OPEN sign-in, to whoever the app lets see it; rankings still need sign-in)
- Amends: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (current ratings show on the card of a player who linked an app, adult or aged 13 to 17, without an OPEN sign-in, to whoever the app lets see it; everything else still needs sign-in)
- Amends: [ADR 0115](0115-log-in-with-open.md) (the consent text for `ratings:read` says the app can show the player's rating card on the websites it registered with OPEN)
- Amends: [ADR 0116](0116-remembered-link-consent.md) (a Link Consent that holds `ratings:read` also allows the app's rating cards of that player)
- Amends: [ADR 0117](0117-player-removes-a-linked-app.md) (removing a Linked App also stops its rating cards of that player)
- Amended by: [ADR 0174](0174-finished-features-have-no-switch.md) (2026-12-28, #900: `RATING_CARDS_ENABLED` is gone and the cards are always on)

This answers the first task of issue #717. It records the project owner's decision of 2026-12-19 (openpickleball/frontend#754, #95). It was built in #717, with `RATING_CARDS_ENABLED` off.

Amended in place on 2026-12-29, by the owner's decision on #711: the pilot reset is withdrawn ([ADR 0152](0152-pilot-reset-recreates-the-database.md)) and Accounts stay, so it is no longer a reason in point 9. The reason is now that no player consented to the old text.

## Context

ADR 0140 and ADR 0141 built a card that any website can frame. It shows the ratings of an adult who turned on `public_card`. v0.2.0 shipped it. The app has no control for the setting, so a player could turn it on only through the API (`PATCH /api/v1/me/player`). Partners were not pointed at the card.

On 2026-12-19 the project owner decided three things, on openpickleball/frontend#754 and on #95:

1. There is no on or off setting for players.
2. A player's card works only on a site or app the player has connected to OPEN. Connecting is the consent.
3. Players aged 13 to 17 are included, under the same rules as adults.

On 2026-12-20, on PR #744, the owner added two more:

4. A partner's page is not open to anyone by assumption. The partner decides who can see the pages that show the card: they may be behind the partner's sign-in, membership, or other rules. OPEN does not know or control that.
5. Once a player links an app and grants it `ratings:read`, who sees the card on that app's sites, and the privacy there, is the player's and the app's responsibility, under the app's own terms and policy. It is beyond OPEN's control.

The built card cannot meet these. Its address is a plain public address that names only a player. It does not know which site frames it: the framing site's address, the `Referer`, can be missing, and the script's frame sends none anyway (`referrerpolicy="no-referrer"`, ADR 0141). A plain address can also be copied to any site. The card can show ratings only where it knows the app and can check that the player linked it. An app's client secret must never reach a browser.

A partner with `ratings:read` can already read any shared player's ratings through the API by OPEN Code (ADR 0086). The card adds one thing: those ratings, with their labels, shown on the app's sites to whoever the app lets see them, with no OPEN sign-in.

## Decision

### How the card knows which app is asking

**1. The app's server asks for a signed card address.**

- A new partner operation, `create_rating_cards` (`POST /api/v1/rating-cards`), takes up to 100 OPEN Codes and returns a card address for each. It needs a client credentials token with `ratings:read` in its Scope Set (ADR 0068). A player's token is not needed: the app shows the card when the player is not there.
- The address is `/embed/v2/cards/{token}`. OPEN signs the token with Django's signer and its own salt. It holds the application's `client_id`, the OPEN Code, and when it was made. It expires `RATING_CARD_URL_SECONDS` after it was made (3600, fixed). The signer uses `SECRET_KEY`, so a key rotation can keep old tokens valid with Django's `SECRET_KEY_FALLBACKS`. OPEN does not set that setting today. `theme` and `size` stay unsigned query options, as in ADR 0140.
- The operation answers the same way for every well-formed code. An unknown code, a player who did not link the app, and a player who may not be shared all get an address, and that address shows the neutral card. A malformed code is a 422 on its field, from its shape only. So the operation says nothing about a player, and one function still decides who is shown (point 2).
- The token is not a secret from whoever the app lets see a page that shows the card: they see it in the page. OPEN keeps it out of its request logs and Sentry, like the Link Request handle (ADR 0115).
- The app's client secret stays on the app's server. Nothing in the card or the script needs it.

### Who is shown

**2. The card is checked on every request.** One function decides. It replaces `public_card_shown()`. Anything missing means the neutral card:

- `RATING_CARDS_ENABLED` is on (point 10);
- the signature is valid and the token has not expired;
- the application still exists, has production approval and linking approval, and is not suspended or revoked;
- the application's Scope Set still holds `ratings:read`;
- the code names a Player who may be shared with partners (`shared_with_partners`, ADR 0123): an active Account, a birth year and month that were not removed, and not under 13. A player aged 13 to 17 passes like an adult;
- that Player's Account has the application as a Linked App with `ratings:read` among its scopes (point 3).

Everyone else gets the neutral card of ADR 0140, "Rating not available". This record keeps its body and its status (200) the same for every hidden case. Here it departs from #717's task wording ("the same in body, status, and headers"): the headers can differ between tokens. `frame-ancestors` is `'none'` only when the signature is bad or the application no longer exists; otherwise it is the application's `card_origins` (point 4). The headers depend only on the token's signature and its application, so they are the same for every hidden case of one token and tell nothing about the player. It never says whether a code exists or why a rating is missing. The v2 check keeps v1's rule that an unknown code and a hidden player run the same queries (`test_an_unknown_and_an_opted_out_code_run_the_same_queries`), widened to every hidden case, so the time an answer takes does not tell them apart.

### What counts as connected

**3. A Linked App with `ratings:read`.**

- The application is a Linked App of the player's Account by ADR 0117's one rule (decision 8: a Link Consent, a live player token, an unexchanged authorization code, or the player's own `oauth_linked` Platform Player Link). `ratings:read` is among the Linked App's scopes (ADR 0117 decision 9's union). This is what the player sees on their connected apps page, so what they can see is what they can remove.
- The scopes come only from the Link Consent, the live player tokens, and the unexchanged codes (`apps/partners/linked_apps.py`). The player's own `oauth_linked` Platform Player Link carries no scope. So a platform link alone never makes the card show.
- So a card can stop with no action by the player: when the app's player tokens lapse and there is no Link Consent. A consent page made before the app's current linking approval writes no Link Consent (ADR 0116).
- `profile:read` or `eligibility:read` alone does not count. The card shows ratings, so the player must have allowed the app to see ratings.
- An Organizer's `organizer_confirmed` Platform Player Link never counts. The player did not make it (ADR 0083, ADR 0117 decision 8).
- Client credentials tokens never count. They have no player.
- The build uses one narrow check for one Account and one application, not the full list that `linked_apps()` builds.

### Which sites may frame it

**4. Each application lists its card origins.**

- A Partner Application gains `card_origins`: up to 10 exact https origins (scheme, host, and port, no path) where its cards may be framed. In the local partner sandbox, `http` on a loopback host is allowed too. The owner sets them at registration and can change them with a new owner operation. They need no moderator review. They only narrow where the app's own signed cards may be framed, and the app could show the same ratings itself through `ratings:read`.
- A v2 card's `frame-ancestors` is `'none'` only when the token's signature is bad or its application no longer exists. A token with a good signature gets its application's `card_origins` (or `'none'` when the list is empty), whether the token expired or not, and whatever the application's state: suspended, revoked, or with linking withdrawn. So an expired token on a listed site is framed and shows the neutral card. The headers depend only on the token's signature and its application, never on the player or the reason a card is hidden. `X-Frame-Options` stays off the card route only, as in ADR 0140.
- A browser sends `Sec-Fetch-Dest`. When it is present and is not `iframe`, the answer is the neutral card, so a copied address opened in a browser tab shows no rating, and neither does a `<frame>` element (`frame`). When it is missing (an old browser, or a program that is not a browser), the other checks still apply. The card adds `Vary: Sec-Fetch-Dest`. Its `Cache-Control` is unchanged.

### The limits of copying

**5. What a copied address or copied HTML can and cannot do.**

- Another site frames a copied address, or copies the script and the element with a copied token: the browser refuses the frame (`frame-ancestors`). Current browsers enforce `frame-ancestors`. A very old browser that neither enforces it nor sends `Sec-Fetch-Dest` could show a copied address framed anywhere.
- A copied address opened in a browser tab: the neutral card.
- A program that is not a browser, with a copied address: it can read that card's HTML until the token expires, at most one hour after the token was made, and only while the player keeps the app linked.
- The limit is per token, not per player. A page of the app that shows the card, seen by whoever the app lets see it, holds a fresh token each time. So anyone the app lets see such a page can see the token, and a server the app lets in could fetch the card without `Sec-Fetch-Dest` and relay its HTML while the player keeps the app linked. That is the app's and the player's responsibility, under the app's own terms and policy, not a gap OPEN closes (the owner's decisions 4 and 5). OPEN controls the browser limits above (`frame-ancestors`, `Sec-Fetch-Dest`), and its per-IP card limits slow any relay. Anyone who sees a card can copy what it shows (ADR 0140).

### When the player removes the app

**6. New requests stop at once. A loaded card stays until the page reloads.**

- These all give the neutral card to every new request for that app's card of that player, at once, whatever the token's expiry: removing the Linked App (ADR 0117); a moderator's suspension, revocation, or withdrawal of linking approval; a moderator moving the app to a Scope Set without `ratings:read`; Account deletion; an inactive Account; and a moderator's removal of the birth year and month. The operation still returns addresses for that player, and they show the neutral card.
- Suspension, revocation, and withdrawal of linking approval also delete every Link Consent to the app and end its player tokens (`apps/partners/approval.py`). So after a reinstatement, the app's cards stay neutral until each player links it again.
- A card already on a visitor's screen stays until the page is reloaded or left. The card has no script and makes no request after it loads (ADR 0141). `Cache-Control: private, max-age=300` (unchanged from ADR 0140) tells the browser a saved card is fresh for five minutes, so a reload in that time may show it; after that, a reload gets the neutral card. That is how long a copy is fresh, not how long the browser keeps it: the Back and Forward buttons may still show a saved card later. It is never `public`, so no shared cache may keep it.
- The app must not keep a card's address longer than the token lasts. A page that keeps the address in its own cache (a CDN in front of the app) shows the neutral card after the token expires. The partner guide says so.

### The current addresses

**7. A new version replaces v1, and v1 turns neutral.**

- `/embed/v1/players/{code}/card` and `/embed/v1/card.js` stay at their addresses, so pages that use them do not break. From the build's release on, the v1 card is the neutral card for every code. The v1 script keeps working and shows that card. A later release may remove both, with a note in the release changelog. The v1 card cannot be changed in place to meet the decision: its address names only a player, and anyone can make it.
- The new card is `/embed/v2/cards/{token}`, and the new script is `/embed/v2/card.js`. The script defines the same element, `<open-rating-card>`, with a `card` attribute that holds the token, and `theme` and `size` as before. A page uses one of the two scripts, not both: they define the same element, so the second one to load fails.
- Everything else in ADR 0140 and ADR 0141 stays for v2: no script in the card, no cookies (`EmbedCookiesMiddleware`), the per-IP limits, the neutral card with status 200 and the same body, the fonts, the fixed heights, and the content and look.
- Partners are not pointed at either card until the build ships and a Privacy Policy version that covers it is live (#717, "Until this lands").

**8. `public_card` goes.** The build removes the setting from the model (a migration drops the column), from the API (`GET` and `PATCH /api/v1/me/player`), from the data export (`profile.privacy` loses `public_card`, so `format_version` becomes `"7"`, as each removed key did before), from the sandbox data, and from the personal data inventory. No player changes anything about the card.

### The consent screen, and players who linked before

**9. The player is told on the consent screen.**

- The consent text for `ratings:read` (`CONSENT_DESCRIPTIONS` in `apps/partners/scopes.py`) changes from "See OPEN ratings, yours included, as any partner can." to "See OPEN ratings, yours included, and show your rating card on the websites it registered with OPEN."
- A player who linked an app before this change keeps their Link Consent, and is not asked again. No player consented to the old text: v0.3.0, tagged on 2026-12-27, has the new one, and the owner said on 2026-12-28 that production had no users (#711). And `RATING_CARDS_ENABLED` stays off until a Privacy Policy version that describes the card is live (point 10).
- If real players exist when the build ships, this point must be decided again before it ships. The plain option then is to count only Link Consents given after the new consent text.

### Off until the Privacy Policy lists it

**10. `RATING_CARDS_ENABLED`** is false unless set, like ADR 0145's email setting. While it is off, every v2 card is the neutral card. The operation still answers, so partners can build against it in the sandbox, where the sandbox setup turns it on. It is turned on in production only after a published Privacy Policy version holds the text below. The v1 card is neutral whether it is on or off.

### Players aged 13 to 17

**11.** Players aged 13 to 17 are shown like adults, under the same rules (the owner's decision 3, and ADR 0123). Their before-18 privacy defaults and locks do not change, and none of them governs the card. The card still shows no name, picture, age, or division (ADR 0140).

## Privacy Policy text needed

The published Privacy Policy (version 25) does not mention the card. It says profiles are only for signed-in players. Before `RATING_CARDS_ENABLED` goes on, a policy version must add the passages below. They can go in the same weekly version as other pending changes (openpickleball/frontend#778 collects them). Each is written to be quoted as is. The card shows ratings only after a published policy version holds this text.

In "Who can see what", after "Profiles are only for signed-in players. Visitors who are not signed in can't see them.":

> One exception: your rating card. If you link your OPEN account to a partner app and allow it to see your ratings, that app can show your rating card on the websites it registered with OPEN. The app decides who on those websites can see the card, and they don't need to be signed in to OPEN. The app's own terms and privacy policy cover that. OPEN doesn't control it. This includes players aged 13 to 17. See "Your rating card on partner websites" below.

In "Partner apps", as a new item after "Your age and gender division":

> Your rating card on partner websites: if you link your OPEN account to an app and allow it to see your ratings, the app will be able to show a small card from OPEN on the websites it registered with OPEN. The card will show your OPEN Code, your singles and doubles ratings, how reliable each one is, whether each one is provisional, when they were last updated, and that they are demonstration ratings. It will never show your name, picture, age, gender division, or city and region. The app will decide who on its websites can see the card, and they won't need to be signed in to OPEN. The app's own terms and privacy policy will cover that. OPEN won't control it. The card will work only while you keep the app linked and allowed to see your ratings. There is no setting to turn the card off: to stop it, remove the app. This includes players aged 13 to 17, under the same rules as adults.

In "Partner apps", "Apps you allow", at the end:

> When an app asks to see your ratings, the OPEN page that asks you will say that the app can also show your rating card on the websites it registered with OPEN.

In "Partner apps", "Removing an app", at the end:

> Removing the app will also stop OPEN's rating card on its websites. Copies that others already made of what it showed are not removed. A page that is already open may keep showing the card until it is reloaded. For up to 5 minutes after the card loaded, a reload may show a visitor's saved copy, and the Back button may show one later. The app can still look up your ratings, as any partner app can, but it can't show OPEN's card of them.

In "Cookies and browser storage", under a new heading "On partner websites":

> When a partner website shows a rating card, your browser loads the card from OPEN's server, api.openpb.org. OPEN sets no cookies with the card and reads none. Your browser keeps copies of the card and of OPEN's script, style and font files in its own cache, as it does for any website. OPEN tells it to use a saved card again for at most 5 minutes, but the Back button may still show a saved card later. None of these copies holds anything about who loaded the card. OPEN doesn't learn who you are from the card, even if you are signed in to OPEN. Cloudflare may set its __cf_bm cookie for api.openpb.org, as described in "In the OPEN app" above. OPEN's server sees your IP address, as with any visit, to limit how many cards one address can load.

## Consequences

- A player's card shows only where they chose, and stops when they remove the app. No player needs to find a setting.
- Who sees the card on an app's sites is the app's and the player's matter, under the app's own terms and policy. OPEN controls what the card shows, where browsers may frame it, and when it stops.
- An app must call OPEN from its server to show a card, so a static page with no server can't show one. That is the price of knowing the app.
- The card costs one more lookup per request (the Linked App check), under the same per-IP limits.
- Every page that used the v1 card or script shows "Rating not available" from the build's release on. Partners were not pointed at it.
- A change to ADR 0117's rule for Linked Apps or their scopes now also changes who is shown on cards.
- `frame-ancestors` is no longer the same for every card, so `config/tests/test_security_headers.py` and ADR 0040's rule change for the v2 route only.

## Alternatives not chosen

- **Check the framing site's address (the `Referer` or `Origin`).** It can be missing, and the script's own `no-referrer` and many sites' policies remove it. It is not a check.
- **Put the client secret, or a token made from it, in the page.** A secret in a browser is no secret.
- **A token that never expires.** A copied address would work for as long as the player keeps the app linked.
- **A player's token in the card address.** It would put the player's own access in a page that whoever the app lets see it can read, and the app shows cards when the player is not there.
- **Changing the v1 address in place.** It names only a player, so it cannot know the app. A new version keeps the v1 contract honest.
- **`frame-ancestors` from the redirect URIs.** The sign-in host is often not the page host, and a redirect URI means something else.
- **Asking every player who linked before the change again.** No player consented to the old text (point 9).
- **An on or off setting.** The owner decided there is none.

## The work in #717

This is the list the build followed. Two notes from it:

- This record first planned `format_version` `"6"`. ADR 0150 (#746) was built first and took it, so this change takes `"7"`.
- `create_rating_cards` refuses a player's token with a 403 `forbidden`.

- `create_rating_cards` and its signed token, with `RATING_CARD_URL_SECONDS`, kept out of request logs and Sentry.
- `card_origins` on the Partner Application (its migration, and its entry in `docs/privacy/personal-data-inventory.md`), set at registration, and its owner operation.
- The v2 card (`/embed/v2/cards/{token}`) with its per-application `frame-ancestors`, the `Sec-Fetch-Dest` check, and `Vary: Sec-Fetch-Dest`; and the v2 script (`/embed/v2/card.js`) with its `card` attribute.
- The v1 card always neutral, and the v1 script showing it.
- The one check function that replaces `public_card_shown()`, with the same queries for every hidden case.
- `RATING_CARDS_ENABLED`, off unless set, and on in the sandbox setup.
- Removing `public_card`: the migration, the API, the export (`format_version` `"7"`, and its history sentence in `docs/data-export.md`), the sandbox data, the personal data inventory, and its code in `apps/accounts/deletion.py`, `apps/players/services.py` (`_refuse_public_card`), and `apps/players/public_card.py`.
- The new consent text for `ratings:read`.
- Tests for the new check's hidden cases. They replace `HIDDEN`'s `_opted_out` and `_no_privacy_row` (`apps/embed/tests/test_card_visibility.py`); `_minor` becomes a player under 13, and a player aged 13 to 17 is shown. Add: an app A token for a player who linked only app B, a Linked App with only `profile:read`, an Organizer's link only, `RATING_CARDS_ENABLED` off, a suspended app, an app with linking withdrawn, a Scope Set without `ratings:read`, a revoked application, a deleted application (its token gets `frame-ancestors 'none'`), an app the player removed (`revoke_linked_app`, which keeps revoked refresh tokens, so the card must still be neutral), an expired token, a bad signature, and `Sec-Fetch-Dest: document`.
- `config/tests/test_security_headers.py` for the v2 route's `frame-ancestors`, including that app A's token is not framed on app B's `card_origins`.
- Updates to `docs/partners/rating-card.md`, `docs/partners/sandbox.md`, `.claude/rules/embed.md`, CONTEXT.md, `openapi/openapi.json`, and `docs/partners/error-codes.md`.
- A comment on openpickleball/frontend#754 (closed) with what the app needs. The policy text goes to openpickleball/frontend#778.
