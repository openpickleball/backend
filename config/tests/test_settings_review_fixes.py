"""Regression tests for review findings on environment-based settings.

Each case runs a fresh Python process with every settings variable set
explicitly, using the helpers from test_settings.
"""

from config.tests.test_settings import (
    LOCAL_DEBUG,
    PRODUCTION_LIKE,
    TEST_SECRET_KEY,
    _check,
    _settings,
)

# Made-up password for tests only. It must never reach any output.
SENTINEL_PASSWORD = "S3CRETPW"


# django-environ treats a leading $ as a reference to another variable.
#
# Settings must read every value literally (finding F1).


def test_dollar_key_with_debug_on_is_kept_literally() -> None:
    key = "$" + TEST_SECRET_KEY
    values = _settings({**LOCAL_DEBUG, "DJANGO_SECRET_KEY": key})
    assert values["SECRET_KEY"] == key


def test_dollar_key_with_debug_off_is_kept_literally() -> None:
    key = "$" + TEST_SECRET_KEY
    values = _settings({**PRODUCTION_LIKE, "DJANGO_SECRET_KEY": key})
    assert values["SECRET_KEY"] == key


def test_dollar_home_key_is_not_expanded() -> None:
    values = _settings({**PRODUCTION_LIKE, "DJANGO_SECRET_KEY": "$HOME"})
    assert values["SECRET_KEY"] == "$HOME"


def test_dollar_redis_url_is_not_expanded() -> None:
    # Read literally, '$HOME' is not a Redis URL, so startup fails.
    result = _check({**PRODUCTION_LIKE, "REDIS_URL": "$HOME"})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "REDIS_URL" in result.stderr


def test_dollar_in_redis_password_stays_literal() -> None:
    url = "rediss://u:$HOME@cache.example.org:6379/0"
    values = _settings({**PRODUCTION_LIKE, "REDIS_URL": url})
    assert values["REDIS_URL"] == url


def test_dollar_database_url_is_not_expanded() -> None:
    # Read literally, '$HOME' is not a database URL, so startup fails.
    result = _check({**PRODUCTION_LIKE, "DATABASE_URL": "$HOME"})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "DATABASE_URL" in result.stderr


# Finding F3.


def test_allowed_hosts_entries_are_stripped() -> None:
    values = _settings(
        {**PRODUCTION_LIKE, "DJANGO_ALLOWED_HOSTS": "a.example, b.example "}
    )
    assert values["ALLOWED_HOSTS"] == ["a.example", "b.example"]


def test_csrf_trusted_origins_entries_are_stripped() -> None:
    values = _settings(
        {
            **PRODUCTION_LIKE,
            "CSRF_TRUSTED_ORIGINS": "https://a.example, https://b.example",
        }
    )
    assert values["CSRF_TRUSTED_ORIGINS"] == ["https://a.example", "https://b.example"]


def test_blank_list_entries_are_dropped() -> None:
    values = _settings(
        {
            **PRODUCTION_LIKE,
            "DJANGO_ALLOWED_HOSTS": " ",
            "CSRF_TRUSTED_ORIGINS": " , ",
        }
    )
    assert values["ALLOWED_HOSTS"] == []
    assert values["CSRF_TRUSTED_ORIGINS"] == []


# Finding F4.


def _assert_fails_naming(values: dict[str, str], name: str) -> None:
    for args in ((), ("--deploy",)):
        result = _check(values, *args)
        assert result.returncode != 0, result.stdout
        assert "ImproperlyConfigured" in result.stderr
        assert name in result.stderr
        assert SENTINEL_PASSWORD not in result.stderr
        assert SENTINEL_PASSWORD not in result.stdout


def test_blank_database_url_fails() -> None:
    _assert_fails_naming({**PRODUCTION_LIKE, "DATABASE_URL": "   "}, "DATABASE_URL")


def test_host_only_database_url_fails() -> None:
    _assert_fails_naming(
        {**PRODUCTION_LIKE, "DATABASE_URL": "localhost"}, "DATABASE_URL"
    )


def test_schemeless_database_url_fails_without_echoing_password() -> None:
    url = f"//open:{SENTINEL_PASSWORD}@db.example.org:5432/open"
    _assert_fails_naming({**PRODUCTION_LIKE, "DATABASE_URL": url}, "DATABASE_URL")


def test_blank_redis_url_fails() -> None:
    _assert_fails_naming({**PRODUCTION_LIKE, "REDIS_URL": "   "}, "REDIS_URL")


# Finding F5.


def test_blank_key_with_debug_off_fails() -> None:
    result = _check({**PRODUCTION_LIKE, "DJANGO_SECRET_KEY": "   "})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "DJANGO_SECRET_KEY" in result.stderr


def test_non_blank_key_is_kept_unchanged() -> None:
    key = f"  {TEST_SECRET_KEY} "
    values = _settings({**PRODUCTION_LIKE, "DJANGO_SECRET_KEY": key})
    assert values["SECRET_KEY"] == key
