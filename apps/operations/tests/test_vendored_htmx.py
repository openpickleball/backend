"""The one pinned HTMX file, and what the pages ask of it (#806, ADR 0165).

``docs/operations-dashboard.md`` records where the file came from and how
to upgrade it.
"""

import hashlib
import json
import re
from html import unescape
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory

VERSION = "2.0.11"
STATIC = settings.BASE_DIR / "apps/operations/static/operations"
VENDOR = STATIC / "vendor/htmx"
LIBRARY = VENDOR / f"htmx-{VERSION}.min.js"
# sha256 of dist/htmx.min.js in the npm package. Our file only adds the line
# break at its end that the end-of-file hook asks for.
SHA256 = "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"
INTEGRITY = (
    "sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt"
    "636dtamA=="
)
TEMPLATES = settings.BASE_DIR / "apps/operations/templates/admin/operations"


def test_the_file_is_the_npm_file() -> None:
    npm_file = LIBRARY.read_bytes().removesuffix(b"\n")
    assert hashlib.sha256(npm_file).hexdigest() == SHA256
    assert f'version:"{VERSION}"'.encode() in npm_file
    assert "Zero-Clause BSD" in (VENDOR / "LICENSE").read_text()


def test_there_is_one_copy_of_the_library() -> None:
    copies = settings.BASE_DIR.glob("apps/*/static/**/*htmx*.js")
    assert list(copies) == [LIBRARY]


def test_the_docs_record_the_file() -> None:
    docs = (settings.BASE_DIR / "docs/operations-dashboard.md").read_text()
    for fact in (LIBRARY.name, VERSION, SHA256, INTEGRITY):
        assert fact in docs


def test_production_storage_collects_the_files(tmp_path: Path) -> None:
    storages = {
        **settings.STORAGES,
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        },
    }
    with override_settings(STATIC_ROOT=tmp_path, STORAGES=storages, DEBUG=False):
        call_command("collectstatic", "--noinput", verbosity=0)
        for name in ("dashboard.css", "dashboard.js", f"vendor/htmx/{LIBRARY.name}"):
            url = staticfiles_storage.url(f"operations/{name}")
            assert re.search(r"\.[0-9a-f]{12}\.(css|js)$", url), url


def test_no_attribute_holds_code() -> None:
    """The policy refuses it, and HTMX would need eval for it."""
    for path in TEMPLATES.glob("*.html"):
        text = path.read_text()
        assert not re.search(r"hx-on|hx-vals|hx-vars|js:|javascript:", text), path
        # A trigger filter is in square brackets.
        assert not re.search(r"hx-trigger", text), path


@pytest.fixture
def staff_client(client: Client) -> Client:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    return client


def _html(client: Client, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


@pytest.mark.django_db
def test_htmx_is_set_up_before_it_runs(staff_client: Client) -> None:
    html = _html(staff_client, reverse("admin:operations"))

    found = re.search(r'<meta name="htmx-config" content="([^"]+)">', html)
    assert found
    assert json.loads(unescape(found.group(1))) == {
        "includeIndicatorStyles": False,
        "allowEval": False,
        "historyCacheSize": 0,
        "refreshOnHistoryMiss": True,
        "attributesToSettle": ["class"],
        "scrollIntoViewOnBoost": False,
        "timeout": 30000,
    }
    assert html.index("htmx-config") < html.index(LIBRARY.name)


@pytest.mark.django_db
def test_htmx_is_on_the_operations_pages_only(staff_client: Client) -> None:
    for name in ("admin:index", "admin:matches_match_changelist"):
        assert "htmx" not in _html(staff_client, reverse(name))
    with override_settings(DEBUG=True):
        assert "htmx" not in _html(staff_client, reverse("admin:charts_demo"))


@pytest.mark.django_db
def test_only_the_dashboards_own_links_are_boosted(staff_client: Client) -> None:
    """Any other link has to open as a page."""
    html = _html(staff_client, reverse("admin:operations"))
    boosted = re.findall(r'<(?:nav|div) [^>]*hx-boost="true"[^>]*>', html)

    assert len(boosted) == 3
    assert html.count("hx-boost") == 3
    for name in ("operations-tabs", "operations-ranges", "operations-tiles"):
        [tag] = [tag for tag in boosted if name in tag]
        assert 'hx-target="#operations-panel"' in tag
        assert 'hx-swap="outerHTML"' in tag
        # A later click wins over an earlier one, and over a refresh.
        assert 'hx-sync="#operations-panel:replace"' in tag
