"""What the rating card shows (issue #96, ADR 0140, ADR 0149).

Plain HTML with no script, in the OPEN app's own display: Doubles first,
each rating with its reliability level and the pilot label, in every theme
and size. It never says "Provisional" (ADR 0167). Made-up data only.
"""

import re
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.test import Client

import apps.embed
from apps.embed.tests.cards import (
    SIZES,
    THEMES,
    add_rating,
    card_url,
    link,
    shown_player,
)
from apps.matches.models import RatingFormat
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


class _Page(HTMLParser):
    """The page's tags, and its text as a screen reader gets it: nothing
    from inside an ``aria-hidden`` svg, the head, or a tag's attributes."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.parts: list[str] = []
        self._hidden: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))
        if self._hidden is None and (
            tag == "head" or dict(attrs).get("aria-hidden") == "true"
        ):
            self._hidden = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._hidden:
            self._hidden = None

    def handle_data(self, data: str) -> None:
        if self._hidden is None and data.strip():
            self.parts.append(" ".join(data.split()))

    @property
    def text(self) -> str:
        return " ".join(self.parts)

    def named(self, tag: str) -> list[dict[str, str | None]]:
        return [attrs for name, attrs in self.tags if name == tag]


def _html(player: Player, query: str = "") -> str:
    response = Client().get(card_url(player.public_code) + query)
    assert response.status_code == 200
    assert response["Content-Type"] == "text/html; charset=utf-8"
    return response.content.decode()


def _page(player: Player, query: str = "") -> _Page:
    page = _Page()
    page.feed(_html(player, query))
    return page


def test_the_card_shows_the_code_and_the_rating_with_its_labels() -> None:
    player = link(PlayerFactory.create())
    add_rating(
        player,
        RatingFormat.SINGLES,
        rating=4.126,
        reliability=72.0,
        established=True,
        calculated_as_of=date(2026, 12, 17),
    )
    add_rating(player, RatingFormat.DOUBLES, rating=3.512, reliability=41.5)

    text = _page(player).text

    assert text == (
        f"OPEN {player.public_code} Ratings Pilot rating "
        "Doubles 3.51 Pilot rating Reliability: Building "
        "Singles 4.13 Pilot rating Reliability: Reliable "
        "Last updated 18 Dec 2026 See this player on OPEN (opens in a new tab)"
    )


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
def test_no_theme_or_size_shows_a_rating_without_its_labels(
    theme: str, size: str
) -> None:
    player = shown_player()
    add_rating(player, RatingFormat.SINGLES)

    page = _page(player, f"?theme={theme}&size={size}")

    [root] = page.named("html")
    assert root["class"] == f"theme-{theme} size-{size}"
    assert page.text.count("3.51") == 2
    assert page.text.count("Reliability: Building") == 2
    assert page.text.count(" Pilot rating Reliability: ") == 2
    assert [a.get("class") for a in page.named("p")].count("badge") == 1


def test_the_defaults_are_auto_and_compact() -> None:
    player = shown_player()

    assert _html(player) == _html(player, "?theme=auto&size=compact")


@pytest.mark.parametrize(
    "query",
    ["?theme=neon&size=huge", "?theme=&size=", "?theme=DARK", "?theme=%3Cb%3E&x=1"],
)
def test_an_unknown_theme_or_size_falls_back_to_the_default(query: str) -> None:
    player = shown_player()

    assert _html(player, query) == _html(player)


def test_the_compact_card_has_one_date_the_latest() -> None:
    player = shown_player()
    add_rating(
        player, RatingFormat.SINGLES, updated_at=datetime(2026, 11, 2, 23, tzinfo=UTC)
    )

    page = _page(player)

    assert [attrs["datetime"] for attrs in page.named("time")] == ["2026-12-18"]
    assert "Last updated 18 Dec 2026" in page.text


def test_the_full_card_dates_each_rating_and_explains_the_labels() -> None:
    player = shown_player()
    add_rating(
        player, RatingFormat.SINGLES, updated_at=datetime(2026, 11, 2, 23, tzinfo=UTC)
    )

    page = _page(player, "?size=full")

    assert [attrs["datetime"] for attrs in page.named("time")] == [
        "2026-12-18",
        "2026-11-02",
    ]
    assert "Last updated 2 Nov 2026" in page.text
    for line in (
        # The email's words, cut to fit the card's fixed heights.
        "Pilot ratings can change. Confirmed matches will count toward official "
        "ratings.",
        "Reliability is how settled a rating is, and how much varied play it rests on.",
    ):
        assert line in page.text
        assert line not in _page(player).text


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
def test_the_card_uses_pilot_words_only(theme: str, size: str) -> None:
    """They never call it an OPEN rating or say that it carries over:
    official ratings are calculated again from the whole Ledger."""
    player = shown_player()
    add_rating(player, RatingFormat.SINGLES)

    html = _html(player, f"?theme={theme}&size={size}")

    assert "<title>OPEN pilot rating card</title>" in html
    for words in ("demonstration", "open rating", "carry over", "carries over"):
        assert words not in html.lower(), words


@pytest.mark.parametrize("size", SIZES)
def test_the_neutral_card_has_the_same_title(size: str) -> None:
    html = _html(PlayerFactory.create(), f"?size={size}")

    assert "Rating not available" in html
    assert html.count("<title>OPEN pilot rating card</title>") == 1
    assert html.lower().count("pilot") == 1


@pytest.mark.parametrize(
    ("reliability", "established", "level", "filled"),
    [
        (0.0, False, "New", 1),
        (29.99, False, "New", 1),
        (59.6, True, "Building", 2),
        (60.0, False, "Building", 2),
        (60.0, True, "Reliable", 3),
        (100.0, True, "Reliable", 3),
    ],
)
def test_reliability_is_the_level_in_words_and_a_ring_with_no_number(
    reliability: float, *, established: bool, level: str, filled: int
) -> None:
    player = link(PlayerFactory.create())
    add_rating(player, reliability=reliability, established=established)

    page = _page(player, "?size=full")

    assert f"Reliability: {level} " in page.text
    assert "out of 100" not in page.text
    assert str(reliability) not in page.text
    [meter] = [
        a for a in page.named("p") if (a.get("class") or "").startswith("meter ")
    ]
    assert meter["class"] == f"meter {level.lower()}"
    parts = [a["class"] for a in page.named("path") if a.get("class")]
    assert parts == ["filled"] * filled + ["open"] * (3 - filled)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize(
    ("rated", "tiles"),
    [
        (("singles", "doubles"), ["Doubles 3.51", "Singles 3.51"]),
        (("doubles",), ["Doubles 3.51"]),
        (("singles",), ["Doubles No Doubles rating yet", "Singles 3.51"]),
        ((), ["Doubles No Doubles rating yet"]),
    ],
    ids=["both", "doubles_only", "singles_only", "neither"],
)
def test_doubles_always_has_a_tile_and_singles_only_when_rated(
    rated: tuple[str, ...], tiles: list[str], size: str, theme: str
) -> None:
    player = link(PlayerFactory.create())
    for rating_format in rated:
        add_rating(player, rating_format)
    query = f"?size={size}&theme={theme}"

    page = _page(player, query)

    assert len(page.named("li")) == len(page.named("h2")) == len(tiles)
    positions = [page.text.index(tile) for tile in tiles]
    assert positions == sorted(positions)
    if "singles" not in rated:
        # Left out completely, hidden text and attributes included.
        assert "singles" not in _html(player, query).lower()


@pytest.mark.parametrize("size", SIZES)
def test_a_card_with_no_rating_labels_dates_and_explains_nothing(size: str) -> None:
    player = link(PlayerFactory.create())

    assert _page(player, f"?size={size}").text == (
        f"OPEN {player.public_code} Ratings Doubles No Doubles rating yet "
        "See this player on OPEN (opens in a new tab)"
    )


def test_one_tile_takes_the_whole_row() -> None:
    # Two columns would leave an empty half beside it.
    css = (Path(apps.embed.__file__).parent / "static/embed/card.css").read_text()

    assert re.search(r"li:only-child \{\s*grid-column: 1 / -1;\s*\}", css)


def test_no_text_is_smaller_than_14_pixels() -> None:
    css = (Path(apps.embed.__file__).parent / "static/embed/card.css").read_text()

    sizes = re.findall(r"font-size: ([^;]+);", css)

    assert sizes
    assert min(float(size.removesuffix("rem")) for size in sizes) >= 14 / 16


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize(
    ("established", "live_updates", "level"),
    [(False, 0, "Building"), (False, 2, "Building"), (True, 2, "Reliable")],
)
def test_no_card_says_provisional(
    theme: str, size: str, *, established: bool, live_updates: int, level: str
) -> None:
    """Not for a rating that is not established, and not for one with live
    updates (ADR 0167). The level and the pilot label still show."""
    player = link(PlayerFactory.create())
    add_rating(
        player,
        reliability=72.0,
        established=established,
        calculated_as_of=date(2026, 12, 17),
        live_updates_since_recalculation=live_updates,
    )
    query = f"?theme={theme}&size={size}"

    # The whole page: the head, the attributes, and hidden text too.
    assert "provisional" not in _html(player, query).lower()
    assert f" Pilot rating Reliability: {level} " in _page(player, query).text


def test_a_doubles_category_is_never_shown() -> None:
    # It would name the player's gender division (ADR 0024).
    player = link(PlayerFactory.create(gender_division=GenderDivision.WOMENS))
    add_rating(player, RatingFormat.DOUBLES)
    add_rating(player, RatingFormat.DOUBLES_WOMEN, rating=2.222)
    add_rating(player, RatingFormat.MIXED_DOUBLES, rating=2.333)

    for size in SIZES:
        text = _page(player, f"?size={size}").text
        assert "3.51" in text
        assert "2.22" not in text
        assert "2.33" not in text
        html = _html(player, f"?size={size}")
        assert "omen" not in html
        assert "ixed" not in html


def test_a_rating_only_in_a_category_shows_nothing_of_it() -> None:
    player = link(PlayerFactory.create(gender_division=GenderDivision.MENS))
    add_rating(player, RatingFormat.DOUBLES_MEN)
    other = link(PlayerFactory.create())

    # The same as no rating at all.
    assert _html(player).replace(player.public_code, "CODE") == _html(other).replace(
        other.public_code, "CODE"
    )


def test_no_personal_detail_is_on_the_card() -> None:
    player = shown_player(
        first_name="Quenby",
        last_name="Marlowfield",
        city="Springfieldton",
        region="Ohiowa",
    )

    html = _html(player, "?size=full")

    for value in ("Quenby", "Marlowfield", "Springfieldton", "Ohiowa"):
        assert value not in html
    assert player.account.email not in html
    assert str(player.birth_year) not in html


def test_the_link_opens_the_public_profile_in_a_new_tab() -> None:
    player = shown_player()

    [link] = _page(player).named("a")

    assert link["href"] == f"https://app.openpb.org/players/{player.public_code}"
    assert link["target"] == "_blank"
    assert link["rel"] == "noopener noreferrer"


def test_any_spelling_of_the_code_gives_the_same_card() -> None:
    player = shown_player()
    plain = player.public_code.lower().replace("-", "")

    body = Client().get(card_url(plain)).content.decode()

    assert body == _html(player)


@pytest.mark.parametrize("size", SIZES)
def test_the_page_runs_and_styles_nothing_inline(size: str) -> None:
    page = _page(shown_player(), f"?size={size}")

    assert not {"script", "style", "iframe", "img", "form"} & {t for t, _ in page.tags}
    for _, attrs in page.tags:
        assert not [name for name in attrs if name == "style" or name.startswith("on")]
    assert [link["rel"] for link in page.named("link")] == ["stylesheet"]


def test_the_page_reads_well_with_a_screen_reader() -> None:
    page = _page(shown_player())

    [root] = page.named("html")
    assert root["lang"] == "en"
    assert [len(page.named(tag)) for tag in ("title", "h1", "main")] == [1, 1, 1]
    assert len(page.named("h2")) == 1
    # The mark and the ring.
    svgs = page.named("svg")
    assert [svg["aria-hidden"] for svg in svgs] == ["true", "true"]
    assert "opens in a new tab" in page.text


def test_the_neutral_card_says_only_that_there_is_no_rating() -> None:
    page = _Page()
    page.feed(Client().get(card_url("P-AAAA-AAAA")).content.decode())

    assert page.text == "OPEN Rating not available"
    assert page.named("a") == []
    assert page.named("main") == [{"class": "unavailable"}]
    # Only this card is in the middle of its frame, not one with no rating.
    assert _page(link(PlayerFactory.create())).named("main") == [{}]
