"""The rating card's colors meet WCAG AA in both themes (issue #96).

Reads the values from the stylesheet itself: every text color on every
background it can sit on is at least 4.5 to 1.
"""

import re
from itertools import product
from pathlib import Path

import pytest

import apps.embed

CSS = (Path(apps.embed.__file__).parent / "static" / "embed" / "card.css").read_text()
AA = 4.5
TEXT = ("--text", "--muted")
BACKGROUNDS = ("--background", "--surface")


def _block(selector: str, css: str = CSS) -> dict[str, str]:
    """The custom properties of the first rule whose selector is ``selector``."""
    found = re.search(rf"(?m)^\s*{re.escape(selector)}\s*\{{([^}}]*)\}}", css)
    assert found, selector
    return dict(re.findall(r"(--[a-z]+):\s*(#[0-9a-f]{6})\s*;", found.group(1)))


def _dark_auto() -> dict[str, str]:
    media = re.search(
        r"@media \(prefers-color-scheme: dark\) \{(.*?)\n\}", CSS, re.DOTALL
    )
    assert media
    return _block(".theme-auto", media.group(1))


def _luminance(color: str) -> float:
    def channel(start: int) -> float:
        value = int(color[start : start + 2], 16) / 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)


def _contrast(first: str, second: str) -> float:
    light, dark = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


LIGHT = ".theme-light,\n.theme-auto"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_contrast_is_at_least_aa(theme: str) -> None:
    colors = _block(LIGHT) if theme == "light" else _block(".theme-dark")

    for text, background in product(TEXT, BACKGROUNDS):
        assert _contrast(colors[text], colors[background]) >= AA, (text, background)


def test_auto_is_the_light_theme_or_the_dark_one() -> None:
    assert _dark_auto() == _block(".theme-dark")


def test_no_color_is_set_outside_the_themes() -> None:
    # A color written into a rule would escape the checks above.
    rules = re.sub(r"--[a-z]+:\s*#[0-9a-f]{6}\s*;", "", CSS)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb|hsl|opacity", rules)
    used = set(re.findall(r"(?<![-\w])color:\s*([^;]+);", rules))
    assert used <= {f"var({name})" for name in TEXT}


def test_the_contrast_formula() -> None:
    assert _contrast("#000000", "#ffffff") == pytest.approx(21)
    assert _contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)
