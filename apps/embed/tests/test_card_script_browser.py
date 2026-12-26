"""``<open-rating-card>`` in a real browser, on another site's page (#121).

Each test opens one page in the installed Chrome (``browser.py``). Made-up
data only.
"""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from pytest_django.fixtures import Settings

from apps.embed.cards import TOKEN_MAX_LENGTH, card_token
from apps.embed.tests.browser import Open, Site
from apps.embed.tests.cards import add_rating, card_app, link, shown_player
from apps.matches.models import RatingFormat
from apps.partners.models import PartnerApplication
from apps.players.tests.factories import PlayerFactory

SCRIPT = "/embed/v1/card.js"
UNKNOWN = "/embed/v1/players/unknown/card?theme=auto&size=compact"

# The server answers from another thread, so the players must be committed.
pytestmark = pytest.mark.django_db(transaction=True)


# The widest scrollbar a browser puts inside a frame.
SCROLLBAR = 17


def _tokens(address: str) -> dict[str, str]:
    """A card token for each kind of card, which the page at ``address`` may
    frame. The date is the widest one measured, and
    so is the level, "Building". Every rating is provisional, one more line,
    but for those of "settled"."""
    when = datetime(2040, 5, 30, 12, tzinfo=UTC)
    widest: dict[str, Any] = {
        "updated_at": when,
        "reliability": 41.5,
    }
    settled: dict[str, Any] = {
        "updated_at": when,
        "reliability": 72.0,
        "established": True,
        "calculated_as_of": date(2040, 5, 29),
    }
    two, settled_two, doubles, singles, none = (
        link(PlayerFactory.create()) for _ in range(5)
    )
    add_rating(two, **widest)
    add_rating(two, RatingFormat.SINGLES, **widest)
    add_rating(settled_two, **settled)
    add_rating(settled_two, RatingFormat.SINGLES, **settled)
    add_rating(doubles, **widest)
    add_rating(singles, RatingFormat.SINGLES, **widest)
    _shown_on(address)
    codes = {
        "two": two.public_code,
        "settled": settled_two.public_code,
        "doubles": doubles.public_code,
        "singles": singles.public_code,
        "none": none.public_code,
        "unavailable": "zzz",
    }
    return {
        kind: card_token(card_app().client_id, code) for kind, code in codes.items()
    }


def _shown_on(*origins: str) -> None:
    """Let the app's cards show on these sites and no other."""
    PartnerApplication.objects.filter(pk=card_app().pk).update(
        card_origins=" ".join(origins)
    )


def test_attributes_make_a_safe_address_and_a_title(open_page: Open) -> None:
    card = "/embed/v1/players/{}/card?theme={}&size={}"
    long = "P" * 64
    # The attributes, then the address after OPEN's host, and the title.
    cases: list[tuple[dict[str, str], str, str]] = [
        ({}, UNKNOWN, "OPEN rating"),
        ({"open-id": ""}, UNKNOWN, "OPEN rating"),
        (
            {"open-id": " P-1X2C-SRQ1\n"},
            card.format("P-1X2C-SRQ1", "auto", "compact"),
            "OPEN rating for P-1X2C-SRQ1",
        ),
        (
            {"open-id": long, "theme": "dark", "size": "full"},
            card.format(long, "dark", "full"),
            f"OPEN rating for {long}",
        ),
        (
            {"open-id": "zzz", "theme": "light", "size": "compact"},
            card.format("zzz", "light", "compact"),
            "OPEN rating for zzz",
        ),
        (
            {"open-id": "zzz", "theme": "DARK&size=full", "size": "toString"},
            card.format("zzz", "auto", "compact"),
            "OPEN rating for zzz",
        ),
        *(
            ({"open-id": bad}, UNKNOWN, "OPEN rating")
            for bad in (
                "P" * 65,
                "../../../admin",
                "..",
                "a/b",
                "//evil.example/x",
                "https://evil.example/",
                "javascript:alert(1)",
                "P-1?theme=dark",
                "P-1#x",
                "P-1%2F..",
                "P-1 X",
                "P-1\nX",
                "P\\1",
                "\uff30-1",
                '"><img src=x onerror="window.hacked=1">',
            )
        ),
    ]
    found = open_page(
        f"const CASES = {[case[0] for case in cases]!r};"
        """
        report(async () => {
          await loadScript(`${OPEN}/embed/v1/card.js?v=2#x`);
          const frames = [];
          for (const attributes of CASES) {
            const card = newCard(attributes);
            document.body.append(card);
            await tick();
            const frame = frameOf(card);
            frames.push({
              count: card.shadowRoot.querySelectorAll("iframe").length,
              src: frame.src.replace(OPEN, ""),
              title: frame.title,
              other: ["sandbox", "loading", "referrerpolicy"].map(
                (name) => frame.getAttribute(name)),
              names: frame.getAttributeNames().length,
            });
            card.remove();
          }
          return { frames, hacked: "hacked" in window };
        });
        """
    )

    assert len(found["frames"]) == len(cases)
    for (attributes, src, title), frame in zip(cases, found["frames"], strict=True):
        assert (frame["src"], frame["title"]) == (src, title), attributes
        assert frame["count"] == 1
        assert frame["other"] == [
            "allow-popups allow-popups-to-escape-sandbox",
            "lazy",
            "no-referrer",
        ]
        assert frame["names"] == 6
    assert not found["hacked"]


def test_the_second_script_makes_a_safe_address_from_a_token(open_page: Open) -> None:
    address = "/embed/v2/cards/{}?theme={}&size={}"
    unknown = address.format("unknown", "auto", "compact")
    token = card_token("made-up-client", "P-AAAA-AAAA")
    longest = "a" * TOKEN_MAX_LENGTH
    # The attributes, then the address after OPEN's host.
    cases: list[tuple[dict[str, str], str]] = [
        ({}, unknown),
        ({"open-id": "P-1X2C-SRQ1"}, unknown),
        ({"card": ""}, unknown),
        ({"card": f" {token}\n"}, address.format(token, "auto", "compact")),
        (
            {"card": longest, "theme": "dark", "size": "full"},
            address.format(longest, "dark", "full"),
        ),
        (
            {"card": "zzz", "theme": "DARK&size=full", "size": "toString"},
            address.format("zzz", "auto", "compact"),
        ),
        # A colon never reads as a scheme or a host.
        (
            {"card": "https:evil"},
            address.format("https:evil", "auto", "compact"),
        ),
        (
            {"card": "javascript:alert"},
            address.format("javascript:alert", "auto", "compact"),
        ),
        *(
            ({"card": bad}, unknown)
            for bad in (
                "a" * (TOKEN_MAX_LENGTH + 1),
                "../../../admin",
                "..",
                "a/b",
                "//evil.example/x",
                "https://evil.example/",
                "javascript:alert(1)",
                "a?theme=dark",
                "a#x",
                "a%2F..",
                "a b",
                "a\nb",
                "a\\b",
                "\uff30-1",
                '"><img src=x onerror="window.hacked=1">',
            )
        ),
    ]
    found = open_page(
        f"const CASES = {[case[0] for case in cases]!r};"
        """
        report(async () => {
          await loadScript(`${OPEN}/embed/v2/card.js?v=2#x`);
          const frames = [];
          for (const attributes of CASES) {
            const card = newCard(attributes);
            document.body.append(card);
            await tick();
            const frame = frameOf(card);
            frames.push({
              count: card.shadowRoot.querySelectorAll("iframe").length,
              src: frame.src.replace(OPEN, ""),
              title: frame.title,
              other: ["sandbox", "loading", "referrerpolicy"].map(
                (name) => frame.getAttribute(name)),
              names: frame.getAttributeNames().length,
            });
            card.remove();
          }
          return { frames, hacked: "hacked" in window };
        });
        """
    )

    assert not found["hacked"]
    for (attributes, src), frame in zip(cases, found["frames"], strict=True):
        assert frame == {
            "count": 1,
            "src": src,
            # Never the code: a page cannot tell it from the token.
            "title": "OPEN rating",
            "other": [
                "allow-popups allow-popups-to-escape-sandbox",
                "lazy",
                "no-referrer",
            ],
            "names": 6,
        }, attributes


def test_the_second_element_follows_its_attributes(
    open_page: Open, site: tuple[Site, str]
) -> None:
    found = open_page(
        """
        report(async () => {
          const before = Object.getOwnPropertyNames(window).length;
          const failures = [];
          addEventListener("error", (event) => failures.push(event.message));
          await loadScript(`${OPEN}/embed/v2/card.js`);
          const defined = customElements.get("open-rating-card");
          const card = newCard({ card: "aaa" });
          const first = loaded(card);
          document.body.prepend(card);
          await first;
          const second = loaded(card);
          card.setAttribute("card", "a:b:c");
          card.setAttribute("theme", "dark");
          await second;
          // A page uses one script or the other: the first one stays.
          await loadScript(`${OPEN}/embed/v1/card.js`);
          return {
            src: frameOf(card).src.replace(OPEN, ""),
            sameClass: customElements.get("open-rating-card") === defined,
            newGlobals: Object.getOwnPropertyNames(window).length - before,
            kept: [document.cookie, localStorage.length, sessionStorage.length],
            failures,
          };
        });
        """
    )

    assert found == {
        "src": "/embed/v2/cards/a:b:c?theme=dark&size=compact",
        "sameClass": True,
        "newGlobals": 0,
        "kept": ["", 0, 0],
        "failures": [],
    }
    cards = [one for one in site[0].seen if one.path.startswith("/embed/v2/cards/")]
    assert len(cards) == 2
    for seen in cards:
        assert "Referer" not in seen.headers
        assert "Cookie" not in seen.headers
        assert seen.headers["Sec-Fetch-Dest"] == "iframe"


def test_the_element_lives_as_a_page_expects(
    open_page: Open, site: tuple[Site, str]
) -> None:
    pages, _ = site
    # An element with this name hides the real document.currentScript.
    pages.add(
        "/clobbered",
        """
        loadScript(`${OPEN}/embed/v1/card.js`).then(() => parent.postMessage(
          customElements.get("open-rating-card") === undefined));
        """,
        body='<img name="currentScript" src="data:,">',
    )
    found = open_page(
        """
        const added = [];  // The address of every frame the element makes.
        const watch = (card) => new MutationObserver((changes) => {
          for (const change of changes) {
            for (const node of change.addedNodes) added.push(node.src.replace(OPEN, ""));
          }
        }).observe(card.shadowRoot, { childList: true, subtree: true });
        const taken = () => added.splice(0).length;

        report(async () => {
          const globals = () => Object.getOwnPropertyNames(window).length;
          const globalsBefore = globals();
          const early = document.querySelector("open-rating-card");
          const failures = [];
          addEventListener("error", (event) => failures.push(event.message));
          await loadScript(`${OPEN}/embed/v1/card.js`);
          const defined = customElements.get("open-rating-card");
          await loaded(early);
          const out = { early: frameOf(early).src.replace(OPEN, "") };

          await loadScript(`${OPEN}/embed/v1/card.js?again`);
          out.sameClass = customElements.get("open-rating-card") === defined;
          out.newGlobals = globals() - globalsBefore;

          const card = newCard({ "open-id": "zzz" });
          watch(card);
          await tick();
          out.beforeItIsOnThePage = taken();
          const first = loaded(card);
          document.body.prepend(card);
          await first;
          out.onThePage = taken();
          const history = window.history.length;

          const second = loaded(card);
          card.setAttribute("theme", "dark");
          card.setAttribute("size", "full");
          card.setAttribute("open-id", "other");
          await second;
          out.threeChanges = [...added];
          added.length = 0;

          card.setAttribute("open-id", " other ");
          card.setAttribute("size", "full");
          card.setAttribute("class", "wide");
          await tick();
          out.sameAddress = taken();

          const third = loaded(card);
          card.removeAttribute("theme");
          await third;
          out.removedAttribute = [...added];
          added.length = 0;

          const moved = loaded(card);
          document.body.append(card);
          card.scrollIntoView();
          await moved;
          out.moved = taken();

          card.remove();
          card.setAttribute("theme", "light");
          await tick();
          out.changedOffThePage = taken();
          const back = loaded(card);
          document.body.prepend(card);
          await back;
          out.addedAgain = frameOf(card).src.replace(OPEN, "");
          out.frames = card.shadowRoot.querySelectorAll("iframe").length;
          out.newHistoryEntries = window.history.length - history;

          const copy = card.cloneNode();
          document.body.prepend(copy);
          await loaded(copy);
          out.copy = frameOf(copy).src.replace(OPEN, "");

          card.hidden = true;
          out.hiddenHeight = card.getBoundingClientRect().height;

          const clobbered = new Promise((resolve) => {
            addEventListener("message", (event) => resolve(event.data));
          });
          const page = document.createElement("iframe");
          page.src = "/clobbered";
          document.body.append(page);
          out.clobberedDoesNothing = await clobbered;

          out.kept = [document.cookie, localStorage.length, sessionStorage.length];
          out.failures = failures;
          return out;
        });
        """,
        body='<open-rating-card open-id="P-1" theme="dark"></open-rating-card>',
    )

    card = "/embed/v1/players/{}/card?theme={}&size={}"
    assert found == {
        "early": card.format("P-1", "dark", "compact"),
        "sameClass": True,
        "newGlobals": 0,
        "beforeItIsOnThePage": 0,
        "onThePage": 1,
        "threeChanges": [card.format("other", "dark", "full")],
        "sameAddress": 0,
        "removedAttribute": [card.format("other", "auto", "full")],
        "moved": 0,
        "changedOffThePage": 0,
        "addedAgain": card.format("other", "light", "full"),
        "frames": 1,
        "newHistoryEntries": 0,
        "copy": card.format("other", "light", "full"),
        "hiddenHeight": 0,
        "clobberedDoesNothing": True,
        "kept": ["", 0, 0],
        "failures": [],
    }
    # All the browser asked OPEN for: the script, the cards, and their files.
    for seen in pages.seen:
        assert seen.host.startswith("localhost:")
        assert seen.path.startswith((SCRIPT, "/embed/v1/players/", "/static/embed/"))
        assert "Cookie" not in seen.headers
        if seen.path.startswith("/embed/v1/players/"):
            assert "Referer" not in seen.headers
            assert seen.headers["Sec-Fetch-Dest"] == "iframe"


def test_it_works_under_a_strict_policy(
    open_page: Open, site: tuple[Site, str]
) -> None:
    _, address = site
    open_host = address.replace("127.0.0.1", "localhost")
    found = open_page(
        """
        const refused = [];
        document.addEventListener("securitypolicyviolation", (event) => {
          refused.push(`${event.violatedDirective} ${event.blockedURI}`);
        });
        report(async () => {
          await customElements.whenDefined("open-rating-card");
          const card = newCard({ "open-id": "zzz" });
          const first = loaded(card);
          document.body.prepend(card);
          await first;
          const full = loaded(card);
          card.setAttribute("size", "full");
          await full;
          const box = frameOf(card).getBoundingClientRect();
          return { refused, width: box.width, tall: box.height > 400,
                   border: getComputedStyle(frameOf(card)).borderTopWidth };
        });
        """,
        head=f'<script src="{open_host}{SCRIPT}" async></script>',
        headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'self' {open_host}; "
                f"frame-src {open_host}; connect-src 'self'; "
                "require-trusted-types-for 'script'; trusted-types 'none'"
            )
        },
    )

    assert found == {"refused": [], "width": 500, "tall": True, "border": "0px"}


# For a page that measures cards. It loads each card again under its own name,
# where it may look inside.
MEASURE = """
// A card in a frame of the page's own, as wide as its code gets.
const openCard = async (token, theme, size) => {
  const frame = document.createElement("iframe");
  frame.style.cssText = "border: 0; height: 3000px";
  frame.src = `/embed/v2/cards/${token}?theme=${theme}&size=${size}`;
  document.body.prepend(frame);
  await new Promise((resolve) => { frame.onload = resolve; });
  const inside = frame.contentDocument;
  const shown = inside.querySelector(".code");
  if (shown) shown.textContent = "P-WMWM-WMWM";
  await inside.fonts.ready;
  return frame;
};
// With the usual text size, these stay on one line and inside their boxes.
const WHOLE = ".wordmark, .code, .badge, .value, .meter";
const usual = getComputedStyle(document.documentElement).fontSize === "16px";
const broken = (inside) => usual && [...inside.querySelectorAll(WHOLE)].some((part) => {
  if (part.scrollWidth > part.clientWidth) return true;
  const text = [...part.childNodes].findLast((node) => node.data?.trim())
    ?? part.firstChild;
  const range = inside.createRange();
  range.selectNodeContents(text);
  return new Set([...range.getClientRects()].map((box) => box.top)).size > 1;
});
// How tall the card's content is at each width, or what is wrong with it.
const needsOf = (frame, widths) => {
  const inside = frame.contentDocument;
  const main = inside.querySelector("main");
  // The neutral card is as tall as its frame. Measure its content alone.
  main.style.minHeight = "0";
  const needs = widths.map((width) => {
    frame.style.width = `${width}px`;
    const root = inside.documentElement;
    if (root.scrollWidth > root.clientWidth) return "too wide";
    if (broken(inside)) return "broken text";
    return main.getBoundingClientRect().bottom;
  });
  main.style.minHeight = "";
  return needs;
};
// How tall the element makes its frame at each width.
const heightsOf = async (token, size, widths) => {
  const card = newCard({ card: token, size });
  card.style.maxWidth = "none";
  document.body.prepend(card);
  await tick();
  const heights = widths.map((width) => {
    card.style.width = `${width}px`;
    const box = frameOf(card).getBoundingClientRect();
    return box.width === width ? box.height : `${box.width} wide`;
  });
  card.remove();
  return heights;
};
// Both, for every card of these sizes.
const measure = async (tokens, sizes, widths) => {
  await loadScript(`${OPEN}/embed/v2/card.js`);
  const rows = [];
  for (const size of sizes) {
    for (const [kind, token] of Object.entries(tokens)) {
      const heights = await heightsOf(token, size, widths);
      for (const theme of ["light", "dark"]) {
        const frame = await openCard(token, theme, size);
        const inside = frame.contentDocument;
        rows.push({
          size, theme, kind, heights,
          ratings: inside.querySelectorAll(".value").length,
          badge: [...inside.querySelectorAll(".badge")].map((e) => e.textContent),
          needs: needsOf(frame, widths),
        });
        frame.remove();
      }
    }
  }
  return rows;
};
"""


@pytest.fixture(params=[False, True], ids=["before", "pilot"])
def label(request: pytest.FixtureRequest, settings: Settings) -> str:
    """The badge's words, before OPEN's pilot opens and after."""
    settings.PILOT_OPEN = request.param
    return "Pilot rating" if request.param else "Demonstration"


def _measure(
    open_page: Open,
    address: str,
    sizes: list[str],
    widths: list[int],
    text_size: int = 16,
) -> list[dict[str, Any]]:
    """Each card's ``heights`` (the frame's) and ``needs`` (the content's),
    by width."""
    rows: list[dict[str, Any]] = open_page(
        f"{MEASURE} report(() => measure({_tokens(address)!r}, {sizes!r}, {widths!r}));",
        text_size=text_size,
    )
    assert len(rows) == len(sizes) * 2 * 6
    for row in rows:
        name = (row["size"], row["theme"], row["kind"])
        for found in ("heights", "needs"):
            row[found] = dict(zip(widths, row[found], strict=True))
            wrong = {w: v for w, v in row[found].items() if isinstance(v, str)}
            assert not wrong, name
    return rows


@pytest.mark.parametrize("text_size", [16, 20, 24])
def test_every_card_fits_the_height(
    open_page: Open, site: tuple[Site, str], text_size: int, label: str
) -> None:
    """The frame's height at each width holds the real card, whoever it is of."""
    widths = list(range(240, 601))
    rows = _measure(open_page, site[1], ["compact", "full"], widths, text_size)

    for row in rows:
        name = (row["size"], row["theme"], row["kind"])
        heights, needs = row["heights"], row["needs"]
        ratings = {"two": 2, "settled": 2, "doubles": 1, "singles": 1}.get(
            row["kind"], 0
        )
        badge = [label] if ratings else []
        assert (row["ratings"], row["badge"]) == (ratings, badge), name
        assert not [w for w in widths if needs[w] > heights[w]], name
        # The size never says anything about the player.
        unavailable = next(
            other
            for other in rows
            if (other["size"], other["kind"]) == (row["size"], "unavailable")
        )
        assert heights == unavailable["heights"], name
        if row["size"] == "compact":
            # A scrollbar that shows for a moment, while the fonts load, makes
            # the card narrower. If it is then too tall, the scrollbar stays.
            beside = {w: needs[w - SCROLLBAR] for w in widths[SCROLLBAR:]}
            assert not [w for w in beside if beside[w] > heights[w]], name
            if row["kind"] == "two":
                # And no more room than that asks for. Each height starts a
                # little over 1em after the width where the card gets shorter.
                step = text_size * 5 // 4
                spare = [
                    (heights[w] - needs[w - step]) / text_size for w in widths[step:]
                ]
                assert max(spare) <= (2 if text_size == 16 else 7), name
        elif row["kind"] == "two":
            # Two ratings leave little room below them, above all with the
            # usual text size. The card has two columns from 30em, and the
            # element a moment later, so that rounding never clips the card.
            spare = [
                (heights[w] - needs[w]) / text_size
                for w in widths
                if not 30 <= w / text_size < 30.1
            ]
            assert max(spare) <= (4 if text_size == 16 else 7), name


@pytest.mark.usefixtures("label")
def test_the_compact_card_is_short(open_page: Open, site: tuple[Site, str]) -> None:
    rows = _measure(open_page, site[1], ["compact"], [271, 272, 320, 343, 500])
    # The room below the content, at most. The neutral card is in the middle,
    # so half of its room is above it.
    room = {
        "two": (6, 6, 6),
        "settled": (30, 30, 30),
        "doubles": (30, 30, 6),
        "singles": (30, 30, 6),
        "none": (123, 123, 99),
        "unavailable": (2 * 139, 2 * 127, 2 * 115),
    }

    for row in rows:
        name = (row["theme"], row["kind"])
        heights, needs = row["heights"], row["needs"]
        assert [heights[w] for w in (320, 343, 500)] == [368, 344, 320], name
        left = [heights[w] - needs[w] for w in (320, 343, 500)]
        assert all(
            0 <= one <= most for one, most in zip(left, room[row["kind"]], strict=True)
        ), (name, left)
        if row["kind"] in ("two", "settled", "singles"):
            # The two tiles go side by side.
            assert needs[271] - needs[272] > 60, name


# card.js before the card got shorter, kept by a browser for up to an hour:
# the height in em from each width in em.
OLD_HEIGHTS = ((0, 42.5), (14, 37), (15, 35), (30.1, 24.375))


@pytest.mark.usefixtures("label")
@pytest.mark.parametrize("text_size", [16, 20, 24])
def test_the_card_fits_the_heights_already_in_use(
    open_page: Open, site: tuple[Site, str], text_size: int
) -> None:
    widths = list(range(240, 601))
    for row in _measure(open_page, site[1], ["compact"], widths, text_size):
        name = (row["theme"], row["kind"])
        needs = row["needs"]
        for width in widths:
            height = text_size * next(
                height
                for start, height in reversed(OLD_HEIGHTS)
                if width >= start * text_size
            )
            assert needs[width] <= height, (name, width)
            assert needs[max(240, width - SCROLLBAR)] <= height, (name, width)
        if text_size == 16:
            # The iframes in our guide, which partners copy: the sizes it gives
            # now, and the ones it gave before.
            for width, height in ((500, 320), (320, 370), (500, 390), (320, 560)):
                assert needs[width - SCROLLBAR] <= height, (name, width)
                assert needs[width] <= height, (name, width)


@pytest.mark.parametrize("text_size", [16, 17, 24])
def test_the_neutral_card_is_in_the_middle(
    open_page: Open, site: tuple[Site, str], text_size: int
) -> None:
    _shown_on(site[1])
    token = card_token(card_app().client_id, "zzz")
    found = open_page(
        MEASURE
        + f"const TOKEN = {token!r};"
        + """
        report(async () => {
          const rows = [];
          for (const size of ["compact", "full"]) {
            const frame = await openCard(TOKEN, "light", size);
            const inside = frame.contentDocument;
            const root = inside.documentElement;
            for (const width of [240, 320.5, 343, 500]) {
              for (const height of [239, 240.3, 317, 320.4, 344.5, 391, 560.7]) {
                frame.style.width = `${width}px`;
                frame.style.height = `${height}px`;
                const top = inside.querySelector(".wordmark").getBoundingClientRect();
                const end = inside.querySelector("h1").getBoundingClientRect();
                rows.push({
                  size, width, height,
                  scrolls: root.scrollHeight > root.clientHeight
                    || root.scrollWidth > root.clientWidth
                    || frame.contentWindow.innerWidth !== root.clientWidth,
                  above: top.top,
                  below: root.clientHeight - end.bottom,
                  before: end.left,
                  after: root.clientWidth - end.right,
                });
              }
            }
            frame.remove();
          }
          return rows;
        });
        """,
        text_size=text_size,
    )

    assert len(found) == 2 * 4 * 7
    for row in found:
        assert not row["scrolls"], row
        if row["size"] == "compact":
            assert row["above"] == pytest.approx(row["below"], abs=1), row
            assert row["before"] == pytest.approx(row["after"], abs=1), row
        else:
            # The full card's is at the top, as it was.
            assert row["above"] == text_size, row
            assert row["before"] == text_size, row


def test_the_card_shows_on_a_listed_site_and_on_no_other(
    open_page: Open, site: tuple[Site, str]
) -> None:
    """One address, two sites. This page is at 127.0.0.1, and localhost is
    another site to a browser. A frame of OPEN's own that the browser refused
    has an error page inside, so its document is out of reach."""
    pages, address = site
    here, other = address, address.replace("127.0.0.1", "localhost")
    token = card_token(card_app().client_id, shown_player().public_code)
    script = (
        f"const CARD = '/embed/v2/cards/{token}';"
        """
        report(async () => {
          const frame = document.createElement("iframe");
          frame.src = CARD;
          document.body.append(frame);
          await new Promise((resolve) => { frame.onload = resolve; });
          const text = frame.contentDocument?.body.textContent ?? "refused";
          const tab = await (await fetch(CARD)).text();
          return { framed: text.includes("3.51"), refused: text === "refused",
                   fetched: tab.includes("3.51") };
        });
        """
    )

    _shown_on(here)
    assert open_page(script) == {"framed": True, "refused": False, "fetched": False}
    _shown_on(other)
    assert open_page(script) == {"framed": False, "refused": True, "fetched": False}
    _shown_on()
    assert open_page(script) == {"framed": False, "refused": True, "fetched": False}
    assert {
        seen.headers["Sec-Fetch-Dest"] for seen in pages.seen if token in seen.path
    } == {"iframe", "empty"}
