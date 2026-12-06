"""Checks that an email carries nothing but its message (issue #36).

No scripts, remote stylesheets or fonts, tracking, or marketing, no link
anywhere but the web app (``FRONTEND_URL``), and no image but the OPEN
logo (ADR 0044): one ``<img>``, in the shared layout, whose ``src`` is
exactly ``apps.emails.branding.logo_url()``.
"""

import html
import re
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMessage

from apps.emails.branding import logo_url

FORBIDDEN_MARKUP = (
    "<img",
    "<svg",
    "<picture",
    "<source",
    "<video",
    "<audio",
    "<script",
    "<style",
    "<link",
    "<iframe",
    "<object",
    "<embed",
    "<form",
    "url(",
    "@import",
    "@font-face",
    "srcset",
    "background-image",
    "image-set(",
    "data:",
    "cid:",
    "unsubscribe",
)
PROMOTIONAL_WORDS = (
    "offer",
    "sale",
    "discount",
    "premium",
    "upgrade",
    "sponsor",
    "donate",
    "subscribe",
)
_URL = re.compile(r"https?://[^\s\"'<>]+")
# Every href attribute, and its value when quoted. An unquoted value is
# counted but not captured, so it fails the check.
_HREF_ATTR = re.compile(r"\bhref\s*=", re.IGNORECASE)
_HREF = re.compile(r"\bhref\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE)
# A template's href may only be one template variable, such as {{ url }}.
_TEMPLATE_VARIABLE = re.compile(r"\{\{\s*[\w.]+\s*\}\}")
# The logo's tag. In a template, its src is exactly {{ logo_url }}; in a
# message, it is the logo's URL. Nothing else in the tag loads anything:
# the tag is removed before the forbidden markup check, so its attributes
# are checked here.
_IMG = re.compile(r"<img\b[^<>]*>", re.IGNORECASE)
_IMG_SRC = re.compile(r'\ssrc="([^"]*)"')
_LOGO_ATTRIBUTES = re.compile(
    r'<img src="[^"]*" alt="OPEN" width="\d+" height="\d+" style="[^"]*">'
)
_TEMPLATE_LOGO_SRC = "{{ logo_url }}"


def hrefs(text: str) -> list[str]:
    """Every quoted href value, refusing any href that is not quoted."""
    values = [double or single for double, single in _HREF.findall(text)]
    assert len(values) == len(_HREF_ATTR.findall(text)), "unquoted href"
    return values


def _without_logo(text: str, src: str | None) -> str:
    """``text`` with the logo's tag removed, refusing any other image.

    At most one ``<img>``, with ``src`` exactly ``src``, ``alt="OPEN"``,
    a width and height, ``display: block`` and ``border: 0``, and no
    other attribute. With ``src`` None, no image at all.
    """
    tags = _IMG.findall(text)
    if not tags:
        return text
    assert src is not None, "an image, but emails show no logo"
    assert len(tags) == 1, "more than one image"
    tag = tags[0]
    assert _LOGO_ATTRIBUTES.fullmatch(tag), tag
    assert _IMG_SRC.findall(tag) == [src], tag
    assert "display: block;" in tag, tag
    assert "border: 0;" in tag, tag
    rest = tag.removeprefix("<img").replace(f'src="{src}"', "")
    assert _problems(rest) == [], tag
    return text.replace(tag, "")


# Attributes that load a resource, with any space before the "=".
_RESOURCE_ATTRIBUTE = re.compile(
    r"\b(?:src|srcset|background|poster|lowsrc|dynsrc)\s*=", re.IGNORECASE
)


def _problems(text: str) -> list[str]:
    lowered = text.lower()
    found = [item for item in FORBIDDEN_MARKUP if item in lowered]
    found += _RESOURCE_ATTRIBUTE.findall(text)
    found += [word for word in PROMOTIONAL_WORDS if re.search(rf"\b{word}\b", lowered)]
    return found


def assert_clean_template(path: Path) -> None:
    """A template file has no forbidden markup, words, or literal links."""
    text = _without_logo(path.read_text(encoding="utf-8"), _TEMPLATE_LOGO_SRC)
    assert _problems(text) == [], path
    assert _URL.findall(text) == [], path
    for value in hrefs(text):
        assert _TEMPLATE_VARIABLE.fullmatch(value), (path, value)


def assert_clean_message(message: EmailMessage) -> None:
    """A rendered message has no forbidden markup or words, and links only
    to the web app."""
    alternatives = list(getattr(message, "alternatives", []))
    logo = logo_url()
    if logo is not None:
        assert "?" not in logo, logo
        assert "#" not in logo, logo
    parts = [str(message.subject), str(message.body)]
    parts += [_without_logo(str(content), logo) for content, _ in alternatives]
    for part in parts:
        assert _problems(part) == []
        for url in _URL.findall(part):
            assert url.startswith(f"{settings.FRONTEND_URL}/"), url
    for content, _ in alternatives:
        assert_links_only_to_the_web_app(str(content))


def assert_links_only_to_the_web_app(html_body: str) -> None:
    """Every href in an HTML body is an absolute link into the web app.

    This catches what the http(s) scan misses: a relative link, a
    scheme-relative ``//host`` link, and ``mailto:``.
    """
    for value in hrefs(html_body):
        url = html.unescape(value)
        assert url.startswith(f"{settings.FRONTEND_URL}/"), url
