"""``<open-rating-card>`` in a real browser, on another site's page (#121).

Each test opens one page in the installed Chrome (``browser.py``). Made-up
data only.
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pytest_django.live_server_helper import LiveServer

from apps.embed.tests.browser import Site, find_chrome, run_page, serve
from apps.embed.tests.cards import add_rating, turn_card_on
from apps.matches.models import RatingFormat
from apps.players.tests.factories import PlayerFactory

SCRIPT = "/embed/v1/card.js"
UNKNOWN = "/embed/v1/players/unknown/card?theme=auto&size=compact"

# The server answers from another thread, so the players must be committed.
pytestmark = pytest.mark.django_db(transaction=True)

type Open = Callable[..., Any]


@pytest.fixture
def site(settings: Any, live_server: LiveServer) -> Iterator[tuple[Site, str]]:
    settings.EMBED_CARD_THROTTLE_PER_MINUTE = 100_000
    with serve(live_server.url.removeprefix("http://")) as serving:
        yield serving


@pytest.fixture
def open_page(site: tuple[Site, str], tmp_path: Path) -> Open:
    """Open a page with these checks, and return what they found."""
    pages, address = site

    def opened(script: str, *, text_size: int = 16, **page: Any) -> Any:
        pages.add("/club", script, **page)
        return run_page(
            find_chrome(), pages, f"{address}/club", tmp_path, text_size=text_size
        )

    return opened


def _players() -> dict[str, str]:
    """A code for each kind of card. The date is as wide as a date gets."""
    when = datetime(2026, 5, 30, 12, tzinfo=UTC)
    two, one, none = (turn_card_on(PlayerFactory.create()) for _ in range(3))
    add_rating(two, updated_at=when)
    add_rating(two, RatingFormat.SINGLES, updated_at=when)
    add_rating(one, updated_at=when)
    return {
        "two": str(two.public_code),
        "one": str(one.public_code),
        "none": str(none.public_code),
        "unavailable": "zzz",
    }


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
          const card = document.querySelector("open-rating-card");
          await customElements.whenDefined("open-rating-card");
          await loaded(card);
          const full = loaded(card);
          card.setAttribute("size", "full");
          await full;
          const box = frameOf(card).getBoundingClientRect();
          return { refused, width: box.width, tall: box.height > 400,
                   border: getComputedStyle(frameOf(card)).borderTopWidth };
        });
        """,
        head=f'<script src="{open_host}{SCRIPT}" async></script>',
        body='<open-rating-card open-id="zzz"></open-rating-card>',
        headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'self' {open_host}; "
                f"frame-src {open_host}; connect-src 'self'; "
                "require-trusted-types-for 'script'; trusted-types 'none'"
            )
        },
    )

    assert found == {"refused": [], "width": 500, "tall": True, "border": "0px"}


@pytest.mark.parametrize("text_size", [16, 20, 24])
def test_every_card_fits_the_height(open_page: Open, text_size: int) -> None:
    """The frame's height at each width holds the real card, whoever it is of.

    The page loads each card again under its own name, where it may look
    inside, and measures it at every width.
    """
    players = _players()
    found = open_page(
        f"const PLAYERS = {players!r};"
        """
        const WIDTHS = [];
        for (let width = 240; width <= 600; width += 5) WIDTHS.push(width);

        report(async () => {
          await loadScript(`${OPEN}/embed/v1/card.js`);
          const rows = [];
          for (const size of ["compact", "full"]) {
            const heights = {};
            for (const [kind, code] of Object.entries(PLAYERS)) {
              const card = newCard({ "open-id": code, size });
              card.style.maxWidth = "none";
              document.body.prepend(card);
              await tick();
              heights[kind] = WIDTHS.map((width) => {
                card.style.width = `${width}px`;
                const box = frameOf(card).getBoundingClientRect();
                return box.width === width ? box.height : `${box.width} wide`;
              });
              card.remove();
            }
            for (const theme of ["light", "dark"]) {
              for (const [kind, code] of Object.entries(PLAYERS)) {
                const frame = document.createElement("iframe");
                frame.style.cssText = "border: 0; height: 3000px";
                frame.src = `/embed/v1/players/${code}/card?theme=${theme}&size=${size}`;
                document.body.prepend(frame);
                await new Promise((resolve) => { frame.onload = resolve; });
                const inside = frame.contentDocument;
                // As wide as a code gets.
                const shown = inside.querySelector(".code");
                if (shown) shown.textContent = "P-WMWM-WMWM";
                await inside.fonts.ready;
                rows.push({
                  size, theme, kind,
                  ratings: inside.querySelectorAll(".value").length,
                  badge: inside.querySelectorAll(".badge").length,
                  heights: heights[kind],
                  needs: WIDTHS.map((width) => {
                    frame.style.width = `${width}px`;
                    const root = inside.documentElement;
                    if (root.scrollWidth > root.clientWidth) return "too wide";
                    return inside.querySelector("main").getBoundingClientRect().bottom;
                  }),
                });
                frame.remove();
              }
            }
          }
          return { widths: WIDTHS, rows };
        });
        """,
        text_size=text_size,
    )

    rows = found["rows"]
    assert len(rows) == 2 * 2 * 4
    for row in rows:
        name = (row["size"], row["theme"], row["kind"])
        ratings = {"two": 2, "one": 1}.get(row["kind"], 0)
        assert (row["ratings"], row["badge"]) == (ratings, min(ratings, 1)), name
        clipped = [
            (width, height, needs)
            for width, height, needs in zip(
                found["widths"], row["heights"], row["needs"], strict=True
            )
            if isinstance(height, str) or isinstance(needs, str) or needs > height
        ]
        assert not clipped, name
        # The size never says anything about the player.
        unavailable = next(
            other
            for other in rows
            if (other["size"], other["kind"]) == (row["size"], "unavailable")
        )
        assert row["heights"] == unavailable["heights"]
        # Two ratings leave little room below them, above all with the usual
        # text size. The card has two columns from 30em, and the element a
        # moment later, so that rounding never clips the card.
        if row["kind"] == "two":
            spare = [
                (height - needs) / text_size
                for width, height, needs in zip(
                    found["widths"], row["heights"], row["needs"], strict=True
                )
                if not 30 <= width / text_size < 30.1
            ]
            assert max(spare) <= (4 if text_size == 16 else 7), name
