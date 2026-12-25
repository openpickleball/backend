"""DATABASE_URL must be a full database URL (review finding G2).

Only a scheme django-environ knows, in //host form, with a database name
is accepted. Anything else fails at startup naming DATABASE_URL and never
echoes the value.
"""

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _check, _settings

# Made-up password for tests only. It must never reach any output.
SENTINEL_PASSWORD = "S3CRETPW"

BAD_URLS = (
    "postgres:open@host",
    "postgres://",
    "localhost:5432",
    "db.example.org:5432/open",
    f"open:{SENTINEL_PASSWORD}@db.example.org:5432/open",
    f"postgress://open:{SENTINEL_PASSWORD}@db.example.org:5432/open",
    f"https://open:{SENTINEL_PASSWORD}@db.example.org:5432/open",
    f"postgres://open:{SENTINEL_PASSWORD}@db.example.org:5432/",
)


def test_malformed_urls_fail_naming_the_variable(subtests: pytest.Subtests) -> None:
    for url in BAD_URLS:
        with subtests.test(url=url.replace(SENTINEL_PASSWORD, "<password>")):
            result = _check({**PRODUCTION_LIKE, "DATABASE_URL": url})
            assert result.returncode != 0, result.stdout
            assert "ImproperlyConfigured" in result.stderr
            assert "DATABASE_URL" in result.stderr
            assert SENTINEL_PASSWORD not in result.stderr
            assert SENTINEL_PASSWORD not in result.stdout


def test_env_example_url_loads() -> None:
    values = _settings(LOCAL_DEBUG)
    assert values["DB_ENGINE"] == "django.db.backends.postgresql"
    assert values["DB_NAME"] == "open"


def test_full_url_with_password_loads() -> None:
    values = _settings(
        {
            **PRODUCTION_LIKE,
            "DATABASE_URL": "postgres://user:pass@host:5432/db?sslmode=require",
        }
    )
    assert values["DB_ENGINE"] == "django.db.backends.postgresql"
    assert values["DB_NAME"] == "db"
    assert values["DB_USER"] == "user"
    assert values["DB_HOST"] == "host"
    assert values["DB_PORT"] == "5432"
