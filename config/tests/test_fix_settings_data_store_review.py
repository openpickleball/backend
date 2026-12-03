"""Review fixes for the data store TLS rule (issue #103, ADR 0087).

- A query option whose name has spaces got past the TLS and host checks:
  django-environ keeps ``sslmode `` apart from ``sslmode``, and libpq
  reads it as sslmode. With DEBUG off, any option name that is not a
  plain lowercase libpq keyword is refused.
- The pooled-mode option refusal compared exact keys, so a padded
  ``prepare_threshold`` got past it.
- libpq's PGHOSTADDR, PGSERVICE, and PGSERVICEFILE reroute a URL that the
  loopback exemption let through. With DEBUG off, settings refuse them.
- A password of only spaces counted as a password.

Each error names the variable, never its value.
"""

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _check

MARKER = "made-up-pw-REVIEWq4"

TLS_DB = f"postgres://open:{MARKER}@db.example.org:5432/open?sslmode=require"
TLS_REDIS = f"rediss://default:{MARKER}@cache.example.org:6379/0"
BASE = {**PRODUCTION_LIKE, "DATABASE_URL": TLS_DB, "REDIS_URL": TLS_REDIS}
POOL = f"postgres://open:{MARKER}@pool.example.org:25061/open-pool?sslmode=require"


def _assert_refused(env: dict[str, str], *words: str) -> None:
    result = _check(env)
    assert result.returncode != 0, result.stdout
    assert "ImproperlyConfigured" in result.stderr
    for word in words:
        assert word in result.stderr
    assert MARKER not in result.stderr
    assert MARKER not in result.stdout


@pytest.mark.parametrize("name", ["DATABASE_URL", "DIRECT_DATABASE_URL"])
@pytest.mark.parametrize(
    "query",
    [
        "?sslmode=require&sslmode+=disable",
        "?sslmode=require&%20sslmode=disable",
        "?sslmode=require&sslmode%20=disable",
        "?sslmode=require&SSLMODE=disable",
        f"?sslmode=require&hostaddr+=x{MARKER}",
    ],
)
def test_debug_off_refuses_an_option_name_that_is_not_plain(
    name: str, query: str
) -> None:
    url = f"postgres://open:{MARKER}@db.example.org:5432/open{query}"
    env = (
        {**BASE, "DATABASE_URL": url}
        if name == "DATABASE_URL"
        else {**BASE, "DATABASE_URL": POOL, "DIRECT_DATABASE_URL": url}
    )

    _assert_refused(env, name)


def test_debug_off_refuses_a_padded_host_option_on_a_loopback_url() -> None:
    url = f"postgres://open@localhost:5432/open?hostaddr+=x{MARKER}"

    _assert_refused({**BASE, "DATABASE_URL": url}, "DATABASE_URL")


@pytest.mark.parametrize("option", ["prepare_threshold", "assume_role", "pool"])
def test_a_padded_session_option_in_the_pool_url_is_refused(option: str) -> None:
    # DEBUG on, so only the pooled-mode check can refuse it.
    env = {
        **LOCAL_DEBUG,
        "DATABASE_URL": f"postgres://open@localhost:6432/open?{option}+=0",
        "DIRECT_DATABASE_URL": "postgres://open@localhost:5432/open",
    }

    _assert_refused(env, "DATABASE_URL", option)


@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"])
def test_debug_off_refuses_libpq_variables_that_reroute(name: str) -> None:
    env = {
        **BASE,
        "DATABASE_URL": "postgres://open@localhost:5432/open",
        name: f"x{MARKER}",
    }

    _assert_refused(env, name)


@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"])
def test_debug_on_allows_libpq_variables(name: str) -> None:
    result = _check({**LOCAL_DEBUG, name: "x"})

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", ["DATABASE_URL", "DIRECT_DATABASE_URL"])
@pytest.mark.parametrize("password", ["%20", "%20%20", "%09"])
def test_debug_off_refuses_a_blank_database_password(name: str, password: str) -> None:
    url = f"postgres://open:{password}@db.example.org:5432/open?sslmode=require"
    env = (
        {**BASE, "DATABASE_URL": url}
        if name == "DATABASE_URL"
        else {**BASE, "DATABASE_URL": POOL, "DIRECT_DATABASE_URL": url}
    )

    _assert_refused(env, name, "password")


@pytest.mark.parametrize("password", ["%20", "%20%20", "%09"])
def test_debug_off_refuses_a_blank_redis_password(password: str) -> None:
    url = f"rediss://default:{password}@cache.example.org:6379/0"

    _assert_refused({**BASE, "REDIS_URL": url}, "REDIS_URL", "password")
