"""The rating card's fonts (issue #96, ADR 0140).

OPEN serves both brand fonts itself, with their license texts beside them.
A frame with the documented ``sandbox`` attribute has an opaque origin, so
the browser asks for a font as a cross-origin request: only the card's font
files answer with a CORS header, and no other static file does.
"""

import hashlib
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.test import Client, override_settings

import apps.embed

STATIC = Path(apps.embed.__file__).parent / "static" / "embed"
# The files in openpickleball/brand-assets, unchanged.
FONTS = {
    "instrument-sans-latin-var.woff2": "d90d822a83319b76066f0a9aaea173184dd9044ef9b258c5bc20600b8a97e12a",
    "krona-one-latin.woff2": "7730763b7f1f1aef81b43ff7ebfdea51f99430d19d98d08394844e8271634da2",
}
WHITENOISE_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"


def test_the_fonts_are_the_brand_files_with_their_licenses() -> None:
    folder = STATIC / "fonts"

    assert {path.name for path in folder.iterdir()} == {
        *FONTS,
        "OFL-InstrumentSans.txt",
        "OFL-KronaOne.txt",
    }
    for name, digest in FONTS.items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    for name in ("OFL-InstrumentSans.txt", "OFL-KronaOne.txt"):
        assert "SIL OPEN FONT LICENSE" in (folder / name).read_text().upper()


def test_the_stylesheet_loads_only_those_two_fonts() -> None:
    css = (STATIC / "card.css").read_text()

    assert sorted(re.findall(r"url\(([^)]*)\)", css)) == sorted(
        f'"fonts/{name}"' for name in FONTS
    )
    assert "@import" not in css
    assert css.count("font-display: swap;") == 2


@pytest.mark.parametrize("origin", ["null", "https://club.example.org"])
def test_only_the_font_files_answer_another_origin(tmp_path: Path, origin: str) -> None:
    storages = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": WHITENOISE_STORAGE},
    }
    with override_settings(
        DEBUG=False,
        STATIC_ROOT=str(tmp_path),
        STORAGES=storages,
        WHITENOISE_AUTOREFRESH=False,
        WHITENOISE_USE_FINDERS=False,
    ):
        call_command("collectstatic", interactive=False, verbosity=0)
        client = Client(headers={"origin": origin})
        [sheet] = [p for p in (tmp_path / "embed").glob("card.*.css")]
        urls = re.findall(r'url\("([^"]+)"\)', sheet.read_text())
        assert len(urls) == 2
        for url in urls:
            # The hashed name the collected stylesheet points at.
            assert re.fullmatch(r"fonts/[a-z-]+\.[0-9a-f]{12}\.woff2", url)
            font = client.get(f"/static/embed/{url}")
            assert font.status_code == 200
            assert font["Content-Type"] == "font/woff2"
            assert font["Access-Control-Allow-Origin"] == "*"
            assert "Access-Control-Allow-Credentials" not in font
        for other in (
            f"/static/embed/{sheet.name}",
            "/static/embed/fonts/OFL-KronaOne.txt",
            "/static/admin/css/base.css",
            "/static/emails/open-mark-ink.png",
        ):
            response = client.get(other)
            assert response.status_code == 200
            assert "Access-Control-Allow-Origin" not in response, other
