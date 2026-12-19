"""Pages that broke ``<open-rating-card>`` or its script (issue #121).

Each browser test opens one page in the installed Chrome (``browser.py``).
"""

import pytest
from django.test import Client

from apps.embed.tests.browser import Open, Site

URL = "/embed/v1/card.js"


def test_a_failed_precondition_is_not_kept_in_place_of_the_script() -> None:
    response = Client().get(URL, headers={"If-Match": '"x"'})

    assert response.status_code == 412
    assert "public" not in response.get("Cache-Control", "")
    assert "max-age" not in response.get("Cache-Control", "")


@pytest.mark.django_db(transaction=True)
def test_a_card_keeps_its_look_in_another_document(
    open_page: Open, site: tuple[Site, str]
) -> None:
    """A card moved to another document of the page, and back again."""
    site[0].add("/room", "")
    found = open_page(
        """
        const look = async (card) => {
          await tick();
          const frame = frameOf(card);
          const box = frame.getBoundingClientRect();
          const border = card.ownerDocument.defaultView
            .getComputedStyle(frame).borderTopWidth;
          return [box.width, box.height, border];
        };
        report(async () => {
          await loadScript(`${OPEN}/embed/v1/card.js`);
          const failures = [];
          addEventListener("error", (event) => failures.push(event.message));
          const room = document.createElement("iframe");
          room.src = "/room";
          room.style.cssText = "width: 800px; height: 700px";
          document.body.append(room);
          await new Promise((resolve) => { room.onload = resolve; });

          const card = newCard({ "open-id": "zzz" });
          document.body.prepend(card);
          const out = { here: await look(card) };
          room.contentDocument.body.append(card);
          out.there = await look(card);
          document.body.prepend(card);
          out.back = await look(card);
          // A template's document has no window.
          const template = document.createElement("template");
          template.content.append(card);
          await tick();
          document.body.prepend(card);
          out.afterATemplate = await look(card);
          out.failures = failures;
          return out;
        });
        """
    )

    look = [500, 320, "0px"]
    assert found == {
        "here": look,
        "there": look,
        "back": look,
        "afterATemplate": look,
        "failures": [],
    }


@pytest.mark.django_db(transaction=True)
def test_a_row_does_not_squeeze_the_card(open_page: Open) -> None:
    """Never under 240px, unless the place it is in is narrower than that."""
    found = open_page(
        """
        const TEXT = "<p>Quite a long line of words about the club.</p>".repeat(3);
        const CARD = "<open-rating-card open-id='zzz'></open-rating-card>";
        const PLACES = {
          row: `<div style="width: 343px; display: flex">${CARD}${TEXT}</div>`,
          rowOfTwo: `<div style="width: 343px; display: flex">${CARD}${CARD}</div>`,
          narrowRow: `<div style="width: 200px; display: flex">${CARD}${TEXT}</div>`,
          narrowBox: `<div style="width: 200px">${CARD}</div>`,
          narrowGrid: `<div style="width: 200px; display: grid">${CARD}</div>`,
          gridCell: `<div style="width: 400px; display: grid;
            grid-template-columns: 1fr 1fr">${CARD}<p>Text</p></div>`,
          float: `<div style="width: 343px">${CARD.replace(
            "<open-rating-card", "<open-rating-card style='float: left'")}</div>`,
        };
        report(async () => {
          await loadScript(`${OPEN}/embed/v1/card.js`);
          const out = {};
          for (const [name, html] of Object.entries(PLACES)) {
            const place = document.createElement("div");
            place.innerHTML = html;
            document.body.prepend(place);
            await tick();
            out[name] = Math.round(
              place.querySelector("open-rating-card").getBoundingClientRect().width);
            place.remove();
          }
          return out;
        });
        """
    )

    assert found == {
        "row": 240,
        "rowOfTwo": 240,
        "narrowRow": 200,
        "narrowBox": 200,
        "narrowGrid": 200,
        "gridCell": 200,
        "float": 343,
    }


@pytest.mark.django_db(transaction=True)
def test_a_copy_inside_the_page_does_nothing(open_page: Open) -> None:
    """Without an address of its own the script cannot tell where OPEN is."""
    found = open_page(
        """
        report(async () => {
          const failures = [];
          addEventListener("error", (event) => failures.push(event.message));
          const script = document.createElement("script");
          script.textContent = await (await fetch("/embed/v1/card.js")).text();
          document.head.append(script);
          await tick();
          return { failures, ran: script.textContent.includes("open-rating-card"),
                   defined: customElements.get("open-rating-card") !== undefined };
        });
        """
    )

    assert found == {"failures": [], "ran": True, "defined": False}


@pytest.mark.django_db(transaction=True)
def test_a_vertical_page_does_not_turn_the_card(open_page: Open) -> None:
    found = open_page(
        """
        report(async () => {
          await loadScript(`${OPEN}/embed/v1/card.js`);
          const card = newCard({ "open-id": "zzz" });
          card.style.width = "300px";
          document.body.prepend(card);
          await tick();
          const box = frameOf(card).getBoundingClientRect();
          return [box.width, box.height];
        });
        """,
        head="<style>html { writing-mode: vertical-rl }</style>",
    )

    assert found == [300, pytest.approx(393.6, abs=0.1)]
