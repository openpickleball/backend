"""``ADMIN_URL`` under ``embed/`` stops startup (issue #96).

``EmbedCookiesMiddleware`` takes every cookie off a request under
``/embed/``, so an admin served there would start but nobody could sign in.
Settings are read once at import, so each case starts a fresh process.
"""

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run


@pytest.mark.parametrize("value", ["embed/", "embed/staff/", "EMBED/staff/"])
@pytest.mark.parametrize("env", [LOCAL_DEBUG, PRODUCTION_LIKE], ids=["debug", "prod"])
def test_an_admin_path_under_embed_stops_startup(
    env: dict[str, str], value: str
) -> None:
    result = _run(["manage.py", "check"], {**env, "ADMIN_URL": value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "ADMIN_URL" in result.stderr
