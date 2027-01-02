"""OPEN's branding in every email (issue #306, ADR 0044, ADR 0104).

Every email renders, as text and HTML, from the shared layout with the
ivory palette and, when ``BACKEND_URL`` is set, the OPEN logo as its one
image. The hygiene checks pass on each, and still fail on any other
image or remote resource. Made-up values only.
"""

import logging
import re
import struct
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.mail import EmailMultiAlternatives
from django.test import Client, override_settings
from pytest_django.fixtures import Settings

from apps.emails.branding import LOGO_PATH, LOGO_SIZE, PALETTE, logo_url
from apps.emails.rendering import render_email
from apps.emails.tests.hygiene import assert_clean_message, assert_clean_template

FRONTEND_URL: str = settings.FRONTEND_URL
TEMPLATES_DIR = Path(settings.BASE_DIR) / "templates"
LAYOUT_DIR = TEMPLATES_DIR / "emails"
BACKEND = "https://api.made-up.example.org"
TO = "branding-recipient@example.org"

# Every variable any email template reads, with made-up values, so each
# email renders in full. Links point into the web app, as real ones do.
_URL = f"{FRONTEND_URL}/matches/M-MADE"
CONTEXT: dict[str, Any] = {
    "activate_url": f"{FRONTEND_URL}/account/verify-email/made-up-key",
    "password_reset_url": f"{FRONTEND_URL}/account/password/reset/key/made-up",
    "signup_url": f"{FRONTEND_URL}/account/signup",
    "sessions_url": f"{FRONTEND_URL}/account/sessions",
    "export_url": f"{FRONTEND_URL}/account/export/made-up-key",
    "invite_url": f"{FRONTEND_URL}/organizer/invites/made-up-key",
    "settings_url": f"{FRONTEND_URL}/settings",
    "url": _URL,
    "code": "M-MADE",
    "played_on": date(2026, 11, 2),
    "ends_on": date(2026, 11, 30),
    "scores": "11-7, 11-9",
    "matches": [
        {
            "code": "M-MADE",
            "played_on": date(2026, 11, 2),
            "scores": "11-7, 11-9",
            "url": _URL,
        }
    ],
    "client": "a browser",
    "signed_in_at": "2 November 2026 at 14:05 UTC",
    "changed_at": "2 November 2026 at 14:05 UTC",
    "approved_at": "2 November 2026 at 14:05 UTC",
    "disabled_at": "2 November 2026 at 14:05 UTC",
    "expires_at": "3 November 2026 at 14:05 UTC",
    "answer_by": "9 November 2026 at 14:05 UTC",
    "contact": "security@example.org",
    "club_code": "C-MADE",
    "organizer_code": "O-MADE",
    "role_label": "an admin",
    "admin_added": True,
    "flag_count": 3,
    "opened_at": "2 November 2026 at 14:05 UTC",
    "client_id": "made-up-client-id",
    "connected_at": "2 November 2026 at 14:05 UTC",
    "connected_apps_url": _URL,
    "endpoint_code": "W-MADE",
    "scope_set_label": "Read only",
    "summary": "A made-up summary.",
    "follow_up": "A made-up follow-up.",
    "player_code": "P-MADE",
    "upload_blocked": False,
    "dispute_until": date(2026, 12, 2),
    "upheld": True,
    # The rating change email (#58): both ratings, each with every line.
    "demonstration": True,
    "lines": [
        {
            "name": name,
            "change": "3.42 to 3.51",
            "reliability": "Building",
        }
        for name in ("Doubles", "Singles")
    ],
    # The notice digest (#37): one section of each kind.
    "any_player": True,
    "any_organizer": True,
    "sections": [
        {
            "kind": kind,
            "matches": [
                {
                    "code": "M-MADE",
                    "played_on": date(2026, 11, 2),
                    "scores": "11-7, 11-9",
                    "url": _URL,
                    "ends_on": date(2026, 11, 30),
                    "as_organizer": True,
                    "dispute_until": date(2026, 12, 2),
                    "upheld": True,
                }
            ],
        }
        for kind in (
            "match_voided",
            "match_void_disputed",
            "match_disputed",
            "match_held",
            "match_confirmation_requested",
            "match_recorded",
        )
    ],
}

# Declarations that set a color or a font. Only the shared layout and
# partials in templates/emails/ may hold them (ADR 0044).
_STYLE_DECLARATION = re.compile(
    r"(?:\bcolor\s*:|background|bgcolor|font-family|font\s*:|border[\w-]*\s*:)",
    re.IGNORECASE,
)
_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
# A color written any other way than a palette hex value.
_OTHER_COLOR = re.compile(
    r"(?:rgba?\(|hsla?\(|\b(?:white|black|gray|grey|red|green|blue)\b"
    r"|(?:color|bgcolor)\s*+[:=]\s*+(?!\"?#))",
    re.IGNORECASE,
)


def _email_prefixes() -> list[str]:
    """Every email's template prefix, from the ``_message.html`` files."""
    return sorted(
        str(path.relative_to(TEMPLATES_DIR)).removesuffix("_message.html")
        for path in TEMPLATES_DIR.glob("*/email/*_message.html")
    )


def _email_templates() -> list[Path]:
    """Every email template file: each email's and the shared layout's."""
    files = [p for p in TEMPLATES_DIR.glob("*/email/*") if p.is_file()]
    files += [p for p in LAYOUT_DIR.iterdir() if p.is_file()]
    return sorted(files)


def _template_id(path: Path) -> str:
    return str(path.relative_to(TEMPLATES_DIR))


def _html(message: EmailMultiAlternatives) -> str:
    [(content, mimetype)] = message.alternatives
    assert mimetype == "text/html"
    return str(content)


def _render(prefix: str) -> EmailMultiAlternatives:
    return render_email(prefix, TO, CONTEXT)


def test_every_email_is_found() -> None:
    # The allauth account emails, the match emails, and OPEN's other
    # emails, so a new one is rendered below without being listed here.
    prefixes = _email_prefixes()

    assert "account/email/email_confirmation_signup" in prefixes
    assert "accounts/email/email_changed" in prefixes
    assert "accounts/email/sign_in_changed" in prefixes
    assert "matches/email/recorded_notice" in prefixes
    assert "matches/email/void_notice" in prefixes
    assert "matches/email/notice_digest" in prefixes
    assert "matches/email/void_dispute_notice" in prefixes
    assert "partners/email/assistant_connected" in prefixes
    assert "ratings/email/rating_change" in prefixes
    assert len(prefixes) == 25, prefixes


@pytest.mark.parametrize("prefix", _email_prefixes())
def test_every_email_renders_with_the_logo_and_is_clean(
    prefix: str, settings: Settings
) -> None:
    settings.BACKEND_URL = BACKEND
    logo = f"{BACKEND}/static/{LOGO_PATH}"
    assert logo_url() == logo

    message = _render(prefix)
    html = _html(message)

    assert_clean_message(message)
    assert html.startswith("<!DOCTYPE html>")
    assert html.count("<img") == 1
    assert f'<img src="{logo}" alt="OPEN" width="48" height="48"' in html
    # The text version keeps the OPEN heading and has no image or markup.
    assert str(message.body).splitlines()[0] == "OPEN"
    assert "<" not in str(message.body)
    assert logo not in str(message.body)


@pytest.mark.parametrize("prefix", _email_prefixes())
def test_without_a_backend_url_every_email_shows_the_wordmark(
    prefix: str, settings: Settings
) -> None:
    settings.BACKEND_URL = ""

    message = _render(prefix)
    html = _html(message)

    assert_clean_message(message)
    assert "<img" not in html
    assert 'uppercase;">OPEN</p>' in html
    assert str(message.body).splitlines()[0] == "OPEN"


@pytest.mark.parametrize("prefix", _email_prefixes())
def test_with_images_blocked_the_email_still_shows_open(
    prefix: str, settings: Settings
) -> None:
    # A client that blocks images shows the alt text in the tag's place.
    settings.BACKEND_URL = BACKEND
    html = _html(_render(prefix))

    blocked = re.sub(r'<img [^>]*alt="([^"]*)"[^>]*>', r"\1", html)
    body = blocked.split("<body", 1)[1].split(">", 1)[1]
    text = re.sub(r"<[^>]+>", " ", body)

    assert text.split()[0] == "OPEN"


def test_the_logo_url_is_the_same_for_every_message(
    settings: Settings,
) -> None:
    settings.BACKEND_URL = BACKEND
    one = _html(render_email("accounts/email/email_changed", TO, CONTEXT))
    other = _html(
        render_email(
            "matches/email/dispute_notice",
            "someone-else@example.org",
            {**CONTEXT, "code": "M-OTHER", "url": f"{FRONTEND_URL}/matches/M-OTHER"},
        )
    )

    srcs = [re.findall(r'<img src="([^"]*)"', html) for html in (one, other)]
    assert srcs[0] == srcs[1] == [f"{BACKEND}/static/{LOGO_PATH}"]


def test_a_missing_manifest_entry_drops_the_logo_not_the_email(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    settings.BACKEND_URL = BACKEND
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
        },
    }
    settings.STATIC_ROOT = "/nonexistent-made-up-static-root"

    with caplog.at_level(logging.WARNING, logger="apps.emails.branding"):
        assert logo_url() is None
    assert [r.getMessage() for r in caplog.records] == ["EmailLogoMissing"]


@pytest.mark.parametrize("path", _email_templates(), ids=_template_id)
def test_every_template_file_is_clean(path: Path) -> None:
    assert_clean_template(path)


def test_only_the_shared_layout_holds_an_image() -> None:
    holders = [p.name for p in _email_templates() if "<img" in p.read_text()]

    assert holders == ["base_message.html"]


@pytest.mark.parametrize("path", _email_templates(), ids=_template_id)
def test_no_template_uses_a_color_outside_the_brand_palette(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    colors = {value.lower() for value in _HEX.findall(text)}
    assert colors <= set(PALETTE.values()), (path, colors)
    assert _OTHER_COLOR.findall(text) == [], path


@pytest.mark.parametrize("path", _email_templates(), ids=_template_id)
def test_only_the_shared_layout_and_partials_set_colors_or_fonts(
    path: Path,
) -> None:
    if path.parent == LAYOUT_DIR:
        return
    assert _STYLE_DECLARATION.findall(path.read_text(encoding="utf-8")) == [], path


def test_the_layout_follows_the_brand_rules() -> None:
    layout = (LAYOUT_DIR / "base_message.html").read_text(encoding="utf-8")

    assert '<meta name="color-scheme" content="light">' in layout
    assert '<meta name="supported-color-schemes" content="light">' in layout
    assert 'role="presentation"' in layout
    assert "max-width: 600px;" in layout
    # Outlook's Word engine ignores max-width: a 600px table only it reads.
    assert '<!--[if mso]><table role="presentation" width="600"' in layout
    assert "font-family: 'Instrument Sans', Arial, Helvetica, sans-serif;" in layout
    assert "font-family: 'Krona One', Arial, Helvetica, sans-serif;" in layout
    assert "letter-spacing: 0.1em; text-transform: uppercase;" in layout
    assert "background-color: #f7f3e8;" in layout


def test_the_action_button_is_ink_with_ivory_text() -> None:
    button = (LAYOUT_DIR / "action_link.html").read_text(encoding="utf-8")

    assert 'bgcolor="#17150f"' in button
    assert "background-color: #17150f; color: #f7f3e8;" in button


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(one: str, two: str) -> float:
    dark, light = sorted((_luminance(one), _luminance(two)))
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize(
    ("foreground", "background"),
    [
        ("text", "background"),
        ("text", "surface"),
        ("muted", "background"),
        ("muted", "surface"),
        ("faint", "background"),
        ("faint", "surface"),
        # The button: ivory text on ink.
        ("background", "text"),
    ],
)
def test_text_colors_meet_wcag_aa_contrast(foreground: str, background: str) -> None:
    # WCAG AA asks 4.5:1 for normal text.
    assert _contrast(PALETTE[foreground], PALETTE[background]) >= 4.5


def test_the_logo_is_the_brand_mark_at_twice_its_shown_size() -> None:
    found = finders.find(LOGO_PATH)
    assert found is not None
    data = Path(str(found)).read_bytes()

    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    assert (width, height) == (2 * LOGO_SIZE, 2 * LOGO_SIZE)


# The hygiene checks still refuse every other image and remote resource.

LOGO = f"{BACKEND}/static/{LOGO_PATH}"
GOOD_IMG = (
    f'<img src="{LOGO}" alt="OPEN" width="48" height="48" '
    'style="display: block; border: 0;">'
)


def _message(html: str) -> EmailMultiAlternatives:
    message = EmailMultiAlternatives("Subject", "OPEN\n\nBody", to=[TO])
    message.attach_alternative(f"<!DOCTYPE html><body>{html}</body>", "text/html")
    return message


def test_the_logo_alone_passes(settings: Settings) -> None:
    settings.BACKEND_URL = BACKEND
    assert_clean_message(_message(GOOD_IMG))


@pytest.mark.parametrize(
    "html",
    [
        GOOD_IMG + GOOD_IMG,
        GOOD_IMG.replace(LOGO, f"{LOGO}?r=made-up"),
        GOOD_IMG.replace(LOGO, f"{LOGO}#made-up"),
        GOOD_IMG.replace(LOGO, "https://tracker.made-up.example.org/p.png"),
        GOOD_IMG.replace('alt="OPEN"', 'alt=""'),
        GOOD_IMG.replace("border: 0;", "border: 0; background: url(x);"),
        GOOD_IMG.replace(">", ' srcset="https://made-up.example.org/x.png">'),
        GOOD_IMG.replace("display: block; ", ""),
        '<img src="data:image/png;base64,AAAA" alt="OPEN">',
        '<img src="cid:logo" alt="OPEN" width="48" height="48" '
        'style="display: block; border: 0;">',
        GOOD_IMG + "<style>p { color: #17150f; }</style>",
        GOOD_IMG + '<link rel="stylesheet" href="https://made-up.example.org/s.css">',
        GOOD_IMG + '<p style="font-family: x; @font-face {}">x</p>',
        GOOD_IMG + '<td background="https://made-up.example.org/b.png">x</td>',
        GOOD_IMG + '<svg><image href="x"/></svg>',
        GOOD_IMG + '<script src="https://made-up.example.org/x.js"></script>',
        GOOD_IMG + '<td background ="{{ url }}">x</td>',
        GOOD_IMG + "<td background =x>x</td>",
        GOOD_IMG + '<video poster="x"></video>',
        GOOD_IMG + "<p style=\"background: image-set('x.png' 1x);\">x</p>",
    ],
)
def test_anything_but_the_logo_fails(html: str, settings: Settings) -> None:
    settings.BACKEND_URL = BACKEND

    with pytest.raises(AssertionError):
        assert_clean_message(_message(html))


def test_without_a_backend_url_even_the_logo_tag_fails(
    settings: Settings,
) -> None:
    settings.BACKEND_URL = ""

    with pytest.raises(AssertionError):
        assert_clean_message(_message(GOOD_IMG))


@pytest.mark.parametrize(
    "tag",
    [
        '<img src="{{ logo_url }}" alt="OPEN" width="48" height="48" '
        'style="display: block; border: 0;">',
    ],
)
def test_a_template_may_hold_the_logo_tag(tag: str, tmp_path: Path) -> None:
    good = tmp_path / "good.html"
    good.write_text(f"{{% if logo_url %}}{tag}{{% endif %}}\n")
    assert_clean_template(good)


@pytest.mark.parametrize(
    "tag",
    [
        '<img src="https://made-up.example.org/logo.png" alt="OPEN" width="48" '
        'height="48" style="display: block; border: 0;">',
        '<img src="{{ other_url }}" alt="OPEN" width="48" height="48" '
        'style="display: block; border: 0;">',
        '<img src="{{ logo_url }}?v={{ id }}" alt="OPEN" width="48" height="48" '
        'style="display: block; border: 0;">',
    ],
)
def test_a_template_may_hold_no_other_image(tag: str, tmp_path: Path) -> None:
    bad = tmp_path / "bad.html"
    bad.write_text(f"{tag}\n")
    with pytest.raises(AssertionError):
        assert_clean_template(bad)


# Serving the logo logs nothing with the client IP (#306, ADR 0104).

CLIENT_IP = "203.0.113.77"
PROXY_IP = "198.51.100.23"


@override_settings(WHITENOISE_USE_FINDERS=True, WHITENOISE_AUTOREFRESH=True)
def test_serving_the_logo_logs_nothing_with_the_client_ip(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A new Client builds the middleware chain, so WhiteNoise reads the
    # settings above and serves the file from the app's static directory.
    client = Client(REMOTE_ADDR=CLIENT_IP, HTTP_DO_CONNECTING_IP=PROXY_IP)

    with caplog.at_level(logging.DEBUG):
        response = client.get(f"/static/{LOGO_PATH}")
        body = b"".join(response.streaming_content)  # type: ignore[attr-defined]

    assert response.status_code == 200
    assert body[:8] == b"\x89PNG\r\n\x1a\n"
    for record in caplog.records:
        logged = f"{record.getMessage()} {record.args!r} {vars(record)!r}"
        assert CLIENT_IP not in logged, record
        assert PROXY_IP not in logged, record
