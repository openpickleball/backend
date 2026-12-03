"""TLS and passwords for the database and Valkey (issue #103, ADR 0087).

With DEBUG off, settings refuse to start when DATABASE_URL or a
non-blank DIRECT_DATABASE_URL names a host other than localhost or a
loopback IP without ``sslmode`` of ``require``, ``verify-ca``, or
``verify-full``, or without a password, and when REDIS_URL names such a
host without ``rediss://`` or a password. A database URL whose query
sets ``host``, ``hostaddr``, or ``service`` is refused too: those libpq
options replace the URL's host. The error names the variable, never the
value. With DEBUG on, nothing changes.

Settings are read once at import, so each case starts a fresh process.
"""

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _check

# A made-up password that must never appear in any output.
MARKER = "made-up-pw-MARKERq7"

TLS_DB = f"postgres://open:{MARKER}@db.example.org:5432/open?sslmode=require"
TLS_REDIS = f"rediss://default:{MARKER}@cache.example.org:6379/0"
BASE = {**PRODUCTION_LIKE, "DATABASE_URL": TLS_DB, "REDIS_URL": TLS_REDIS}
DIRECT_POOL = f"postgres://open:{MARKER}@pool.example.org:25061/open-pool"

DB_VARIABLES = ("DATABASE_URL", "DIRECT_DATABASE_URL")


def _db_env(name: str, url: str) -> dict[str, str]:
    """Return BASE with url in the named database variable."""
    if name == "DATABASE_URL":
        return {**BASE, "DATABASE_URL": url}
    # Pooled mode: the pool URL is fine, the direct URL is the one checked.
    return {
        **BASE,
        "DATABASE_URL": f"{DIRECT_POOL}?sslmode=require",
        "DIRECT_DATABASE_URL": url,
    }


def _assert_refused(env: dict[str, str], name: str, *words: str) -> None:
    result = _check(env)
    assert result.returncode != 0, result.stdout
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    for word in words:
        assert word in result.stderr
    assert MARKER not in result.stderr
    assert MARKER not in result.stdout


def _assert_accepted(env: dict[str, str]) -> None:
    result = _check(env)
    assert result.returncode == 0, result.stderr


def test_the_tls_base_values_start() -> None:
    _assert_accepted(BASE)


@pytest.mark.parametrize("name", DB_VARIABLES)
@pytest.mark.parametrize(
    "query",
    [
        "",
        "?sslmode=disable",
        "?sslmode=allow",
        "?sslmode=prefer",
        "?sslmode=bogus",
        "?sslmode=REQUIRE",
        "?sslmode=",
        "?connect_timeout=3",
        # django-environ keeps the first of a repeated option.
        "?sslmode=disable&sslmode=require",
    ],
)
def test_debug_off_refuses_a_database_url_without_tls(name: str, query: str) -> None:
    url = f"postgres://open:{MARKER}@db.example.org:5432/open{query}"

    _assert_refused(_db_env(name, url), name, "sslmode")


@pytest.mark.parametrize("name", DB_VARIABLES)
@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full"])
def test_debug_off_accepts_a_database_url_with_tls(name: str, mode: str) -> None:
    url = f"postgresql://open:{MARKER}@db.example.org:25060/open?sslmode={mode}"

    _assert_accepted(_db_env(name, url))


@pytest.mark.parametrize("name", DB_VARIABLES)
@pytest.mark.parametrize(
    "url",
    [
        "postgres://open@db.example.org:5432/open?sslmode=require",
        "postgres://open:@db.example.org:5432/open?sslmode=require",
    ],
)
def test_debug_off_refuses_a_database_url_without_a_password(
    name: str, url: str
) -> None:
    _assert_refused(_db_env(name, url), name, "password")


@pytest.mark.parametrize("name", DB_VARIABLES)
@pytest.mark.parametrize("option", ["host", "hostaddr", "service"])
@pytest.mark.parametrize("host", ["db.example.org", "localhost"])
def test_debug_off_refuses_a_database_url_that_overrides_its_host(
    name: str, option: str, host: str
) -> None:
    url = (
        f"postgres://open:{MARKER}@{host}:5432/open?sslmode=require&{option}=x{MARKER}"
    )

    _assert_refused(_db_env(name, url), name, option)


@pytest.mark.parametrize("name", DB_VARIABLES)
@pytest.mark.parametrize(
    "host", ["localhost", "LOCALHOST", "127.0.0.1", "127.1.2.3", "[::1]"]
)
def test_debug_off_accepts_a_plain_loopback_database_url(name: str, host: str) -> None:
    url = f"postgres://open@{host}:5432/open"

    _assert_accepted(_db_env(name, url))


@pytest.mark.parametrize("name", DB_VARIABLES)
@pytest.mark.parametrize(
    "url",
    [
        f"postgres://open:{MARKER}@localhost.example.org:5432/open",
        f"postgres://open:{MARKER}@127.0.0.1.example.org:5432/open",
        f"postgres://open:{MARKER}@10.0.0.1:5432/open",
        f"postgres://open:{MARKER}@localhost,db.example.org:5432/open",
        # An empty host is a Unix socket, which is not exempt.
        f"postgres://open:{MARKER}@/open",
    ],
)
def test_debug_off_refuses_a_loopback_lookalike(name: str, url: str) -> None:
    _assert_refused(_db_env(name, url), name)


def test_a_pool_url_without_tls_is_refused_in_pooled_mode() -> None:
    env = {
        **BASE,
        "DATABASE_URL": DIRECT_POOL,
        "DIRECT_DATABASE_URL": TLS_DB,
    }

    _assert_refused(env, "DATABASE_URL", "sslmode")


@pytest.mark.parametrize(
    "url",
    [
        f"redis://default:{MARKER}@cache.example.org:6379/0",
        f"redis://:{MARKER}@10.0.0.1:6379/0",
        f"redis://:{MARKER}@localhost.example.org:6379/0",
        f"redis://:{MARKER}@127.0.0.1.example.org:6379/0",
    ],
)
def test_debug_off_refuses_redis_without_tls(url: str) -> None:
    _assert_refused({**BASE, "REDIS_URL": url}, "REDIS_URL", "rediss://")


@pytest.mark.parametrize(
    "url",
    [
        "rediss://cache.example.org:6379/0",
        "rediss://default@cache.example.org:6379/0",
        "rediss://default:@cache.example.org:6379/0",
    ],
)
def test_debug_off_refuses_redis_without_a_password(url: str) -> None:
    _assert_refused({**BASE, "REDIS_URL": url}, "REDIS_URL", "password")


@pytest.mark.parametrize(
    "url",
    [
        "redis://localhost:6379/0",
        "redis://LOCALHOST:6379/0",
        "redis://127.0.0.1:6379/0",
        "redis://127.1.2.3:6379/0",
        "redis://[::1]:6379/0",
    ],
)
def test_debug_off_accepts_plain_loopback_redis(url: str) -> None:
    _assert_accepted({**BASE, "REDIS_URL": url})


def test_debug_on_accepts_plain_urls_to_any_host() -> None:
    env = {
        **LOCAL_DEBUG,
        "DATABASE_URL": "postgres://open@db:5432/open",
        "DIRECT_DATABASE_URL": "postgres://open@db.example.org:5432/open",
        "REDIS_URL": "redis://cache:6379/0",
    }

    _assert_accepted(env)
