"""What the public rating card shows (issue #96, ADR 0140).

Plain HTML with no script. Every rating has its reliability, its
provisional status, and the demonstration label next to it, in every theme
and size. Made-up data only.
"""

import re
from datetime import UTC, date, datetime
from html.parser import HTMLParser

import pytest
from django.test import Client

from apps.embed.tests.cards import (
    SIZES,
    THEMES,
    add_rating,
    card_url,
    shown_player,
    turn_card_on,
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
    player = turn_card_on(PlayerFactory.create())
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

    assert "OPEN" in text
    assert player.public_code in text
    assert re.search(
        r"Singles 4\.13 Demonstration rating Reliability 72 out of 100, Reliable", text
    )
    assert re.search(
        r"Doubles 3\.51 Demonstration rating Provisional "
        r"Reliability 41 out of 100, Building",
        text,
    )
    assert text.index("Singles") < text.index("Doubles")
    assert "18 Dec 2026" in text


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
    assert page.text.count("Reliability 41 out of 100, Building") == 2
    assert page.text.count("Demonstration rating ") >= 2
    assert page.text.count("Provisional") == 2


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
        "2026-11-02",
        "2026-12-18",
    ]
    assert "Last updated 2 Nov 2026" in page.text
    assert "Reliability says how much" in page.text
    assert "A demonstration rating is" in page.text
    assert "Reliability says how much" not in _page(player).text


@pytest.mark.parametrize(
    ("reliability", "established", "shown"),
    [
        (0.0, False, "Reliability 0 out of 100, New"),
        (29.99, False, "Reliability 29 out of 100, New"),
        # Rounding up would read as 60 next to Building.
        (59.6, True, "Reliability 59 out of 100, Building"),
        (60.0, True, "Reliability 60 out of 100, Reliable"),
        (60.0, False, "Reliability 60 out of 100, Building"),
        (100.0, True, "Reliability 100 out of 100, Reliable"),
    ],
)
def test_reliability_is_rounded_down_next_to_its_level(
    reliability: float, *, established: bool, shown: str
) -> None:
    player = turn_card_on(PlayerFactory.create())
    add_rating(player, reliability=reliability, established=established)

    assert shown in _page(player).text


@pytest.mark.parametrize(
    ("established", "live_updates", "provisional"),
    [(True, 0, False), (True, 2, True), (False, 0, True)],
)
def test_provisional_until_established_and_replayed(
    *, established: bool, live_updates: int, provisional: bool
) -> None:
    player = turn_card_on(PlayerFactory.create())
    add_rating(
        player,
        established=established,
        calculated_as_of=date(2026, 12, 17),
        live_updates_since_recalculation=live_updates,
    )

    assert ("Provisional" in _page(player).text) is provisional


def test_a_doubles_category_is_never_shown() -> None:
    # It would name the player's gender division (ADR 0024).
    player = turn_card_on(PlayerFactory.create(gender_division=GenderDivision.WOMENS))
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
    [mark] = page.named("svg")
    assert mark["aria-hidden"] == "true"
    assert "opens in a new tab" in page.text


def test_the_neutral_card_says_only_that_there_is_no_rating() -> None:
    page = _Page()
    page.feed(Client().get(card_url("P-AAAA-AAAA")).content.decode())

    assert page.text == "OPEN rating Rating not available"
    assert page.named("a") == []
