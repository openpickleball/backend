"""The one static file exception to "no CORS header" (#96, ADR 0140).

The rating card (``apps.embed``) may sit in a frame with a ``sandbox``
attribute, whose origin is opaque, and a browser always loads a font with a
CORS request. So the card's own font files answer any origin. They are
public files under an open license, with no cookie and nothing of a player.
Every other static file keeps no CORS header.
"""

from typing import Final
from wsgiref.headers import Headers

CARD_FONTS_PATH: Final = "/static/embed/fonts/"


def add_font_cors(headers: Headers, path: str, url: str) -> None:
    """WhiteNoise's ``WHITENOISE_ADD_HEADERS_FUNCTION``."""
    if url.startswith(CARD_FONTS_PATH) and url.endswith(".woff2"):
        headers["Access-Control-Allow-Origin"] = "*"
