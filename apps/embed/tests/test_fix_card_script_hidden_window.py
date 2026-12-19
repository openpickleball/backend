"""Two pages on which ``card.js`` threw an error (issue #121).

Each test opens one page in the installed Chrome (``browser.py``).
"""

import pytest

from apps.embed.tests.browser import Open, Site

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_copy_with_no_web_address_does_nothing(open_page: Open) -> None:
    """A ``blob:`` or ``data:`` address does not say where OPEN is."""
    found = open_page(
        """
        report(async () => {
          const failures = [];
          addEventListener("error", (event) => failures.push(event.message));
          const text = await (await fetch("/embed/v1/card.js")).text();
          const type = "text/javascript";
          await loadScript(URL.createObjectURL(new Blob([text], { type })));
          await loadScript(`data:${type},${encodeURIComponent(text)}`);
          return { failures, ran: text.includes("open-rating-card"),
                   defined: customElements.get("open-rating-card") !== undefined };
        });
        """
    )

    assert found == {"failures": [], "ran": True, "defined": False}


def test_an_element_named_default_view_does_not_stop_the_card(
    open_page: Open, site: tuple[Site, str]
) -> None:
    """An element with this name hides the document's real window."""
    hiding = '<img name="defaultView" src="data:," alt="">'
    site[0].add("/room", "", body=hiding)
    found = open_page(
        """
        const look = async (card) => {
          await tick();
          const box = frameOf(card)?.getBoundingClientRect();
          return box ? [box.width, box.height] : "no card";
        };
        report(async () => {
          const failures = [];
          addEventListener("error", (event) => failures.push(event.message));
          await loadScript(`${OPEN}/embed/v1/card.js`);
          const room = document.createElement("iframe");
          room.src = "/room";
          document.body.append(room);
          await new Promise((resolve) => { room.onload = resolve; });

          const card = document.querySelector("open-rating-card");
          const out = { hidden: document.defaultView !== window };
          out.here = await look(card);
          room.contentDocument.body.append(card);
          await tick();
          document.body.prepend(card);
          out.back = await look(card);
          out.failures = failures;
          return out;
        });
        """,
        body=hiding + '<open-rating-card open-id="zzz"></open-rating-card>',
    )

    assert found == {
        "hidden": True,
        "here": [500, 320],
        "back": [500, 320],
        "failures": [],
    }
