"""The four optional links on the staff Operations pages (#806).

``OPERATIONS_APP_PLATFORM_URL``, ``OPERATIONS_SENTRY_URL``,
``OPERATIONS_STATUS_PAGE_URL``, and ``OPERATIONS_RUNBOOK_URL`` are each
empty or one https URL. A refused value stops startup, naming the variable
and never echoing the value. Made-up hosts only.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

NAMES = (
    "OPERATIONS_APP_PLATFORM_URL",
    "OPERATIONS_SENTRY_URL",
    "OPERATIONS_STATUS_PAGE_URL",
    "OPERATIONS_RUNBOOK_URL",
)
MARKER = "links-q7z.example.org"
PRINT = f"""
import json
import django
from django.conf import settings
django.setup()
print(json.dumps([getattr(settings, name) for name in {NAMES!r}]))
"""


def _loaded(env: dict[str, str]) -> list[str]:
    result = _run(["-c", PRINT], env)
    assert result.returncode == 0, result.stderr
    loaded: list[str] = json.loads(result.stdout)
    return loaded


@pytest.mark.parametrize("env", [PRODUCTION_LIKE, LOCAL_DEBUG])
def test_unset_or_empty_is_no_link(env: dict[str, str]) -> None:
    assert _loaded({**env, NAMES[0]: "  "}) == ["", "", "", ""]


def test_each_https_url_loads() -> None:
    values = [
        f"https://{MARKER}/",
        f"https://{MARKER}/issues/?project=1&query=is%3Aunresolved",
        f"https://{MARKER}",
        f"https://{MARKER}:8443/a/blob/main/runbook.md",
    ]

    assert _loaded({**PRODUCTION_LIKE, **dict(zip(NAMES, values, strict=True))}) == (
        values
    )


@pytest.mark.parametrize("name", NAMES)
def test_each_name_is_checked(name: str) -> None:
    _assert_refused(name, f"http://{MARKER}/")


@pytest.mark.parametrize(
    "value",
    [
        f"javascript:alert('{MARKER}')",
        f"//{MARKER}/",
        MARKER,
        "https://",
        "https:///path",
        f"https://staff@{MARKER}/",
        f"https://staff:pw@{MARKER}/",
        f"https://{MARKER}/#part",
        f"https://{MARKER}/#",
        f"https://{MARKER}/a b",
        f"https://{MARKER}\\@example.org/",
        f"https://{MARKER}/a\tb",
        f"https://{MARKER}/a\nb",
        f"https://{MARKER}:99999/",
        f"https://{MARKER}:port/",
    ],
)
def test_anything_but_a_plain_https_url_is_refused(value: str) -> None:
    _assert_refused(NAMES[1], value)


def _assert_refused(name: str, value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert MARKER not in result.stderr
