# 0141. The rating card script shows the hosted card in a frame

- Status: Proposed
- Amended by: [ADR 0149](0149-rating-card-only-on-linked-apps.md) (#717: a v2 script takes the signed card address in a `card` attribute; the v1 script shows the neutral card)
- Amended by: [ADR 0167](0167-no-provisional-label-for-readers.md) (#864: the full card also has room beside a scrollbar)
- Amends: [ADR 0140](0140-public-rating-card.md) (a script that puts the card on a page, served beside it)
- Date: 2026-12-18
- Updated: 2026-12-19 (#96: shorter heights for the compact card)

This answers issue #121.

## Context

ADR 0140 gives partners an iframe to copy. They must choose its height for their own layout, and a phone and a desktop need different heights. Issue #121 asks for one script line and one tag instead. It was written when a public ratings endpoint was expected. There is none, by the project owner's decision on #96.

## Decision

- `GET /embed/v1/card.js` defines one custom element, `<open-rating-card open-id theme size>`. It puts the card of ADR 0140 in an iframe inside a shadow root and draws nothing itself. So the content, look, labels, and "Rating not available" card are the hosted card's own. The element's name, its three attributes, and the script's address are the contract of `v1`.
- **The height is fixed for each width and size.** The card runs no script, so it cannot say how tall it is, and it stays that way. A message with its height would tell the page's own scripts whether the player turned the card on and how many ratings they have. The frame has room for two ratings at its width, so a card with less in it has space to spare. For the compact card, it also has room for the card as laid out beside a scrollbar. Otherwise a card that overflows for a moment while its fonts load gets a scrollbar, becomes narrower and taller, and keeps it.
- **It runs on other people's pages, so it does little.** It reads no cookie or storage, adds no global, and makes no request but the frame's, which sends no referrer. An attribute only chooses the frame's address, title, and height: the code must look like a code, and `theme` and `size` must be known values. Nothing is parsed as HTML.
- **The card's address comes from the script's own address**, so the same file works in the partner sandbox. It must come from a real script element, because a page element named `currentScript` could otherwise stand in for it.
- **It works under a strict Content Security Policy.** Its styles are a constructed style sheet, so a partner allows OPEN's host in `script-src` and `frame-src` and nothing inline.
- The script is the same for everyone and holds nothing of a player, so it is `public, max-age=3600` with an ETag, unlike the card. It has no CORS header and no limit of its own.

## Consequences

- A change to the card that makes it taller must change the heights in the script too. A test in a real browser compares them.
- A browser may use an old script for an hour after a release, so for that hour the old script must still work with the new card. The other way around, a new script can meet a card kept for up to five minutes. If the new heights are shorter, that card may scroll until it is loaded again.
- Websites copy the iframe with the heights in the guide, and keep them. So a later card must still fit every height the guide has given.
- The script changes in place, so a partner cannot pin it with Subresource Integrity. A partner who will not run OPEN's script uses the iframe.

## Alternatives not chosen

- **A script in the card that reports its height.** It would fit the card exactly, and tell the page about the player.
- **Drawing the card in the partner's page.** It needs a public ratings endpoint, and a second copy of the card to keep the same.
- **A file under `/static/`.** Its address would be outside the `/embed/v1/` contract, and away from the cards it looks for beside itself.
