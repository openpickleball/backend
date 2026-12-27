"""The one pinned Chart.js file, and that production can collect it (#805).

``docs/charts.md`` records where the file came from and how to upgrade it.
"""

import hashlib
import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.management import call_command
from django.test import override_settings

VERSION = "4.6.4"
VENDOR = settings.BASE_DIR / "apps/charts/static/charts/vendor/chartjs"
LIBRARY = VENDOR / f"chart-{VERSION}.umd.min.js"
# sha256 of dist/chart.umd.min.js in the npm package.
NPM_SHA256 = "372b48e7d4d88925b6209150e6089664f6fa8665bddf265d9996498c4d9f1f2f"
# The one thing taken out: collectstatic would look for the map file.
SOURCE_MAP_COMMENT = b"//# sourceMappingURL=chart.umd.min.js.map\n"
WHITENOISE_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"


def test_only_the_source_map_comment_differs_from_the_npm_file() -> None:
    library = LIBRARY.read_bytes()
    assert b"sourceMappingURL" not in library
    original = library + SOURCE_MAP_COMMENT
    assert hashlib.sha256(original).hexdigest() == NPM_SHA256


def test_the_library_names_its_version_and_has_its_license() -> None:
    assert f"Chart.js v{VERSION}".encode() in LIBRARY.read_bytes()[:200]
    assert "The MIT License" in (VENDOR / "LICENSE.md").read_text()


def test_there_is_one_copy_of_the_library() -> None:
    assert [path.name for path in VENDOR.glob("*.js")] == [LIBRARY.name]


def test_the_docs_record_the_file() -> None:
    docs = (settings.BASE_DIR / "docs/charts.md").read_text()
    for fact in (
        VERSION,
        NPM_SHA256,
        hashlib.sha256(LIBRARY.read_bytes()).hexdigest(),
        "sha512-gY/VvLgTTN1lLn3CPDjkaNp3SGj8rYbE0mQy3DAGJO4Gi8wyRz3045j8srUntjZpJCwErHBJ/bww1X9OGnZdAQ==",
    ):
        assert fact in docs


def test_production_storage_collects_the_chart_files(tmp_path: Path) -> None:
    storages = {**settings.STORAGES, "staticfiles": {"BACKEND": WHITENOISE_STORAGE}}
    with override_settings(STATIC_ROOT=tmp_path, STORAGES=storages, DEBUG=False):
        call_command("collectstatic", "--noinput", verbosity=0)
        for name in (
            "charts/charts.css",
            "charts/charts.js",
            f"charts/vendor/chartjs/{LIBRARY.name}",
        ):
            url = staticfiles_storage.url(name)
            assert re.search(r"\.[0-9a-f]{12}\.(css|js)$", url), url
            assert (tmp_path / url.removeprefix(settings.STATIC_URL)).is_file()
