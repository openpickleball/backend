"""OPEN's branding in emails (issue #306, ADR 0044, ADR 0104).

The logo is the one image an email may show: the OPEN mark in ink on
ivory, a PNG from ``openpickleball/brand-assets`` served as a static file
from the API's origin (``BACKEND_URL``). Every message and every recipient
gets the same URL, with no query string or fragment, so loading it tells
OPEN nothing about who opened which email.
"""

import logging

from django.conf import settings
from django.templatetags.static import static

logger = logging.getLogger(__name__)

LOGO_PATH = "emails/open-mark-ink.png"
# The logo is shown at this size; the PNG is twice it, for sharp screens.
LOGO_SIZE = 48

# The ivory palette from brand-assets' colors.json. Templates use these
# colors and no others (a test checks every template).
PALETTE = {
    "background": "#f7f3e8",
    "text": "#17150f",
    "muted": "#4d493f",
    "line": "#d8d1bf",
    "faint": "#6c6658",
    "surface": "#fcfaf3",
}


def logo_url() -> str | None:
    """The logo's absolute URL, or None when emails show no image.

    None when ``BACKEND_URL`` is empty, or when the static files storage
    has no entry for the logo (collectstatic not run), so a missing file
    never stops an email: the layout shows the wordmark as text instead.
    """
    origin: str = settings.BACKEND_URL
    if not origin:
        return None
    try:
        path = static(LOGO_PATH)
    except ValueError:
        # The manifest storage raises for a file collectstatic never saw.
        logger.warning("EmailLogoMissing")
        return None
    return f"{origin}{path}"
