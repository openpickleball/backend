// <open-rating-card card="..." theme="auto" size="compact">
//
// Puts a player's OPEN rating card on a page. "card" is the signed token your
// server gets from OPEN for that player. It is the card OPEN serves, in a
// frame: this script draws nothing, keeps nothing, and tells the page nothing
// about the player. How to use it: docs/partners/rating-card.md.
(() => {
  "use strict";

  const NAME = "open-rating-card";
  const script = document.currentScript;
  // A page element named "currentScript" hides the real one. Then, in a module,
  // or in a copy inside the page, there is no address to trust: do nothing.
  if (!(script instanceof HTMLScriptElement) || !/^https?:/.test(script.src)) return;
  if (customElements.get(NAME)) return;

  // The cards are on the host that served this script.
  const CARDS = new URL("cards/", script.src).href;
  const TOKEN = /^[0-9A-Za-z_:-]{1,4200}$/;
  const THEMES = ["auto", "light", "dark"];
  const SIZES = ["compact", "full"];

  // The height never depends on the player: the card cannot say how tall it
  // is, and the page must not learn anything from it. Each height holds the
  // tallest card at that width: two ratings, or at some widths one rating beside
  // "No Doubles rating yet". An em is the visitor's own text size, which is also
  // the size the card is drawn with. A test measures the real card.
  //
  // The full card has two columns from 30em; the 0.1em more is for a browser
  // that rounds the frame's width down. The compact card's heights start 17px
  // after the width where the card gets shorter. If the card is too tall for a
  // moment, while its fonts load, a scrollbar makes it that much narrower. A
  // height that does not hold the narrower card keeps the scrollbar for good.
  // (With smaller text, or a page zoomed out, the margin is less than that.)
  const STYLE = `
    :host {
      display: block;
      width: 100%;
      min-width: min(240px, 100%);
      max-width: 500px;
      writing-mode: horizontal-tb;
    }
    :host([hidden]) { display: none; }
    div {
      container-type: inline-size;
      contain-intrinsic-inline-size: 320px;
      font: medium sans-serif;
    }
    iframe {
      display: block;
      width: 100%;
      height: 34.5em;
      border: 0;
      color-scheme: light dark;
    }
    @container (min-width: 13.8em) {
      iframe { height: 28.5em; }
    }
    @container (min-width: 14.6em) {
      iframe { height: 27.3em; }
    }
    @container (min-width: 18.1em) {
      iframe { height: 23.1em; }
    }
    @container (min-width: 19.9em) {
      iframe { height: 21.5em; }
    }
    @container (min-width: 21.3em) {
      iframe { height: 20em; }
    }
    @container (min-width: 26.6em) {
      iframe { height: 18.5em; }
    }
    .full { height: 57.5em; }
    @container (min-width: 12.5em) {
      .full { height: 52em; }
    }
    @container (min-width: 14em) {
      .full { height: 48em; }
    }
    @container (min-width: 15em) {
      .full { height: 44em; }
    }
    @container (min-width: 18.75em) {
      .full { height: 41.5em; }
    }
    @container (min-width: 30.1em) {
      .full { height: 30.5em; }
    }
  `;

  class OpenRatingCard extends HTMLElement {
    static observedAttributes = ["card", "theme", "size"];

    #box = document.createElement("div");
    #frame = null;
    #waiting = false;

    constructor() {
      super();
      this.attachShadow({ mode: "open" }).append(this.#box);
      this.#dress();
    }

    // Moved to another document, such as a frame's.
    adoptedCallback() {
      this.#dress();
    }

    connectedCallback() {
      this.#update();
    }

    attributeChangedCallback() {
      this.#update();
    }

    // Not a <style> element, which a page's own policy can block. A sheet works
    // only in the document that made it. A template's has no window, and an
    // element named "defaultView" hides a document's.
    #dress() {
      const here = this.ownerDocument === document;
      const Sheet = here ? CSSStyleSheet : this.ownerDocument.defaultView?.CSSStyleSheet;
      if (typeof Sheet !== "function") return;
      const sheet = new Sheet();
      sheet.replaceSync(STYLE);
      this.shadowRoot.adoptedStyleSheets = [sheet];
    }

    // Several changes in one go load the card once.
    #update() {
      if (this.#waiting) return;
      this.#waiting = true;
      queueMicrotask(() => {
        this.#waiting = false;
        if (this.isConnected) this.#show();
      });
    }

    #show() {
      const size = this.#choice("size", SIZES);
      // Joined as text: on its own, a token with a ":" would read as an address
      // with a scheme.
      const address = new URL(`${CARDS}${this.#token() || "unknown"}`);
      address.searchParams.set("theme", this.#choice("theme", THEMES));
      address.searchParams.set("size", size);
      if (this.#frame?.src === address.href) return;

      // A new frame, not a new address for the old one: that would add a step
      // to the visitor's Back button.
      const frame = document.createElement("iframe");
      frame.title = "Pilot rating from OPEN";
      frame.className = size;
      frame.setAttribute("sandbox", "allow-popups allow-popups-to-escape-sandbox");
      frame.setAttribute("loading", "lazy");
      frame.setAttribute("referrerpolicy", "no-referrer");
      frame.src = address.href;
      this.#box.replaceChildren(frame);
      this.#frame = frame;
    }

    // The token, or "" for text that cannot be one. OPEN decides the rest.
    #token() {
      const token = (this.getAttribute("card") ?? "").trim();
      return TOKEN.test(token) ? token : "";
    }

    // The first option is the default.
    #choice(name, options) {
      const value = this.getAttribute(name);
      return options.includes(value) ? value : options[0];
    }
  }

  customElements.define(NAME, OpenRatingCard);
})();
