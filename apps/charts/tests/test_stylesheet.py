"""The chart colors: WCAG AA contrast in both themes (#805).

The palette's distance for color blind readers was checked by hand with a
validator (``docs/charts.md``). The dash pattern and fill differ as well.
"""

import re

import pytest
from django.conf import settings
from django.contrib import admin

from apps.charts.components import HEAT_LEVELS, MAX_SERIES, Status

CSS = (settings.BASE_DIR / "apps/charts/static/charts/charts.css").read_text()
BLOCKS = {
    "light": r':root,\s*html\[data-theme="light"\] \{(.*?)\}',
    "dark, from the system": r"prefers-color-scheme: dark\) \{\s*:root \{(.*?)\}",
    "dark": r'\n\s*html\[data-theme="dark"\] \{(.*?)\}',
}
TEXT = ("--chart-text", "--chart-text-quiet")
MARKS = (
    *(f"--chart-series-{n}" for n in range(1, MAX_SERIES + 1)),
    *(f"--chart-heat-{n}" for n in range(1, HEAT_LEVELS + 1)),
    *(f"--chart-status-{status.value}" for status in Status),
    "--chart-edge",
    "--chart-text-quiet",
)


def colors(theme: str) -> dict[str, str]:
    block = re.search(BLOCKS[theme], CSS, re.DOTALL)
    assert block is not None
    return dict(re.findall(r"(--chart-[a-z0-9-]+): (#[0-9a-f]{6});", block.group(1)))


def _luminance(color: str) -> float:
    channels = [int(color[at : at + 2], 16) / 255 for at in (1, 3, 5)]
    red, green, blue = (
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: str, other: str) -> float:
    lighter, darker = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("theme", BLOCKS)
def test_text_and_marks_meet_aa(theme: str) -> None:
    found = colors(theme)
    surface = found["--chart-surface"]
    poor = {
        name: round(contrast(found[name], surface), 2)
        for names, least in ((TEXT, 4.5), (MARKS, 3))
        for name in names
        if contrast(found[name], surface) < least
    }
    assert poor == {}


def test_every_theme_sets_the_same_colors() -> None:
    assert colors("light").keys() == colors("dark").keys()
    assert colors("dark") == colors("dark, from the system")
    assert len(set(colors("light").values())) > MAX_SERIES


@pytest.mark.parametrize(("theme", "file"), [("light", "base"), ("dark", "dark_mode")])
def test_the_surface_is_the_admin_background(theme: str, file: str) -> None:
    from pathlib import Path

    css = Path(admin.__file__).parent / f"static/admin/css/{file}.css"
    found = re.search(r"--body-bg: #([0-9a-f]{3,6});", css.read_text())
    assert found is not None
    expected = found.group(1)
    if len(expected) == 3:
        expected = "".join(digit * 2 for digit in expected)
    assert colors(theme)["--chart-surface"] == f"#{expected}"
