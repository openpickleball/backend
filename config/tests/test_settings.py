"""Tests for environment-based settings (issue #4).

Settings are read once at import, so each case starts a fresh Python
process with a fully controlled environment. Every variable the settings
read is set explicitly in every case ('' means absent). Values in the
process environment win over a .env file, so a developer's local .env
cannot leak into these tests.
"""

import json
import os
import ssl
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from cryptography.fernet import Fernet

from config.test_runner import generate_vapid_private_key

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SETTINGS_VARS = (
    "SENTRY_DSN",
    "SENTRY_ENVIRONMENT",
    "SENTRY_RELEASE",
    "SENTRY_TRACES_SAMPLE_RATE",
    "SENTRY_ENABLE_LOGS",
    "DJANGO_SECRET_KEY",
    "DJANGO_DEBUG",
    "FIELD_ENCRYPTION_KEYS",
    "VAPID_PRIVATE_KEY",
    "VAPID_SUBJECT",
    "DJANGO_ALLOWED_HOSTS",
    "DATABASE_URL",
    "DIRECT_DATABASE_URL",
    "DATABASE_POOLED",
    "REDIS_URL",
    "CSRF_TRUSTED_ORIGINS",
    "CORS_ALLOWED_ORIGINS",
    "MATCH_CONFIRMATION_EXPIRY_DAYS",
    "MATCH_DISPUTE_EXPIRY_DAYS",
    "OPEN_RATING_DELAY_THRESHOLD_SECONDS",
    "OPEN_PEAK_RATING_WINDOW_DAYS",
    "OPEN_EMAIL_DELAY_THRESHOLD_SECONDS",
    "OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS",
    "MATCH_DUPLICATE_HOLD_DAYS",
    "UNUSUAL_SUBMISSION_FIRST_MATCHES",
    "UNUSUAL_SUBMISSION_BATCH_SIZE",
    "UNUSUAL_SUBMISSION_DAILY_MATCHES",
    "UNUSUAL_SUBMISSION_PLAYER_DAILY_MATCHES",
    "ORGANIZER_TRIAL_MATCHES",
    "ORGANIZER_TRIAL_DAYS",
    "ORGANIZER_TRIAL_DAYS_BASIC",
    "PARTNER_TRIAL_MATCHES",
    "PARTNER_TRIAL_DAYS",
    "PARTNER_REVIEW_FLAG_COUNT",
    "ORGANIZER_REVIEW_WINDOW_DAYS",
    "ORGANIZER_VERIFICATION_REQUEST_DAYS",
    "ORGANIZER_REREVIEW_FLAG_COUNT",
    "ORGANIZER_CREATE_LIMIT_PER_ACCOUNT",
    "ORGANIZER_OPEN_INVITES_LIMIT",
    "ORGANIZER_INVITE_DAYS",
    "ORGANIZER_STEP_UP_SECONDS",
    "ORGANIZER_NEW_MEMBER_HOLD_HOURS",
    "CLUB_CREATE_LIMIT_PER_ACCOUNT",
    "CLUB_OPEN_INVITES_LIMIT",
    "CLUB_INVITE_DAYS",
    "PARTNER_APPLICATIONS_PER_ACCOUNT",
    "PARTNER_CLIENT_SECRET_OVERLAP_HOURS",
    "WEBHOOK_ENDPOINTS_PER_APPLICATION",
    "WEBHOOK_SECRET_OVERLAP_HOURS",
    "WEBHOOK_MAX_ATTEMPTS",
    "WEBHOOK_DISABLE_AFTER_FAILED_EVENTS",
    "RANKING_PAGE_SIZE",
    "RANKING_DEPTH",
    "RANKING_AREA_MINIMUM",
    "TERMS_OF_SERVICE_VERSION",
    "PRIVACY_POLICY_VERSION",
    "FRONTEND_URL",
    "BACKEND_URL",
    "EMAIL_BACKEND",
    "EMAIL_DAILY_BUDGET",
    "EMAIL_DIGEST_RESERVE",
    "EMAIL_BUDGET_WARNING_PERCENT",
    "RATING_CHANGE_EMAILS_ENABLED",
    "MATCH_PREDICTIONS_ENABLED",
    "RATING_SIMULATIONS_ENABLED",
    "RATING_CARDS_ENABLED",
    "STATUS_CHECKS_ALERT_ENABLED",
    "RESEND_API_KEY",
    "DEFAULT_FROM_EMAIL",
    "CSP_REPORT_ONLY",
    "ADMIN_URL",
    "ADMIN_SESSION_SECONDS",
    "ADMIN_REAUTHENTICATION_SECONDS",
    "PASSWORD_MIN_LENGTH",
    "PASSWORD_BREACH_TIMEOUT_SECONDS",
    "SESSION_MAX_AGE_DAYS",
    "SESSION_IDLE_DAYS",
    "ORGANIZER_SESSION_MAX_AGE_DAYS",
    "ORGANIZER_SESSION_IDLE_DAYS",
    "SIGN_IN_DEVICE_COOKIE_DAYS",
    "WEBAUTHN_RP_ID",
    "WEBAUTHN_ALLOWED_ORIGINS",
    "ADMIN_WEBAUTHN_ORIGIN",
    "PROFILE_PICTURES_ENABLED",
    "CLUB_PICTURES_ENABLED",
    "CLUB_MEMBERS_ENABLED",
    "PROFILE_PICTURES_BUCKET",
    "PROFILE_PICTURES_REGION",
    "PROFILE_PICTURES_ENDPOINT_URL",
    "PROFILE_PICTURES_ACCESS_KEY_ID",
    "PROFILE_PICTURES_SECRET_ACCESS_KEY",
    "GOOGLE_LOGIN_ENABLED",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_SECRET",
    "FACEBOOK_LOGIN_ENABLED",
    "FACEBOOK_CLIENT_ID",
    "FACEBOOK_SECRET",
    "OPEN_SANDBOX",
    "OPERATIONS_APP_PLATFORM_URL",
    "OPERATIONS_SENTRY_URL",
    "OPERATIONS_STATUS_URL",
    "OPERATIONS_RUNBOOK_URL",
)

DEPLOY_CHECK = "uv run python manage.py check --deploy --fail-level WARNING"
GENERATED_KEY_PREFIX = (
    "FIELD_ENCRYPTION_KEYS=\"$(uv run python -c 'from cryptography.fernet "
    "import Fernet; print(Fernet.generate_key().decode())')\" "
    "VAPID_PRIVATE_KEY=\"$(uv run python -c 'import base64; "
    "from cryptography.hazmat.primitives.asymmetric import ec; "
    "k = ec.generate_private_key(ec.SECP256R1()); "
    "print(base64.urlsafe_b64encode(k.private_numbers().private_value.to_bytes(32, "
    '"big")).decode().rstrip("="))\')" '
)

# Made-up values for tests only. Not a real secret.
TEST_SECRET_KEY = "test-only-" + "k3y" * 16
TEST_RESEND_API_KEY = "re_made_up_test_only_" + "x" * 16
RESEND_BACKEND = "anymail.backends.resend.EmailBackend"

# libpq's own variables that settings refuse with DEBUG off (ADR 0087).
LIBPQ_VARS = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")

PRODUCTION_LIKE = {
    "DJANGO_SECRET_KEY": TEST_SECRET_KEY,
    # Generated at test time: no key is ever committed (ADR 0046).
    "FIELD_ENCRYPTION_KEYS": Fernet.generate_key().decode(),
    # Generated at test time too: no VAPID key is ever committed (ADR 0075).
    "VAPID_PRIVATE_KEY": generate_vapid_private_key(),
    "VAPID_SUBJECT": "mailto:push@example.org",
    "DJANGO_DEBUG": "False",
    "DJANGO_ALLOWED_HOSTS": "api.example.org,www.example.org",
    # Made-up passwords. With DEBUG off, a database or Valkey off localhost
    # needs TLS and a password (ADR 0087).
    "DATABASE_URL": (
        "postgres://open:made-up-db-pw@db.example.org:5432/open?sslmode=require"
    ),
    "REDIS_URL": "rediss://default:made-up-cache-pw@cache.example.org:6379/0",
    "CSRF_TRUSTED_ORIGINS": "https://api.example.org",
    "CORS_ALLOWED_ORIGINS": "https://app.example.org",
    "FRONTEND_URL": "https://app.example.org",
    "EMAIL_BACKEND": RESEND_BACKEND,
    "RESEND_API_KEY": TEST_RESEND_API_KEY,
    "DEFAULT_FROM_EMAIL": "OPEN <noreply@example.org>",
    # Made up: production's path is a secret set by hand (#101).
    "ADMIN_URL": "staff-test-x7/",
    # The made-up hosts' registrable domain, so the deploy check's
    # accounts.W001 (passkey origins under the relying party ID) holds.
    "WEBAUTHN_RP_ID": "example.org",
}

LOCAL_DEBUG = {
    "DJANGO_SECRET_KEY": "",
    "DJANGO_DEBUG": "True",
    "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1",
    "DATABASE_URL": "postgres://open@localhost:5432/open",
    "REDIS_URL": "redis://localhost:6379/0",
    "CSRF_TRUSTED_ORIGINS": "",
    "CORS_ALLOWED_ORIGINS": "",
    "FRONTEND_URL": "http://localhost:8081",
    "WEBAUTHN_RP_ID": "localhost",
}

PRINT_SETTINGS = """
import json
import django
from django.conf import settings
django.setup()
db = settings.DATABASES['default']
print(json.dumps({
    'DEBUG': settings.DEBUG,
    'SECRET_KEY': settings.SECRET_KEY,
    'ALLOWED_HOSTS': settings.ALLOWED_HOSTS,
    'CSRF_TRUSTED_ORIGINS': settings.CSRF_TRUSTED_ORIGINS,
    'CORS_ALLOWED_ORIGINS': settings.CORS_ALLOWED_ORIGINS,
    'REDIS_URL': settings.REDIS_URL,
    'DB_ENGINE': db['ENGINE'],
    'DB_NAME': db['NAME'],
    'DB_USER': db['USER'],
    'DB_HOST': db['HOST'],
    'DB_PORT': str(db['PORT']),
    'SECURE_PROXY_SSL_HEADER': settings.SECURE_PROXY_SSL_HEADER,
    'SECURE_SSL_REDIRECT': settings.SECURE_SSL_REDIRECT,
    'SESSION_COOKIE_SECURE': settings.SESSION_COOKIE_SECURE,
    'CSRF_COOKIE_SECURE': settings.CSRF_COOKIE_SECURE,
    'SECURE_HSTS_SECONDS': settings.SECURE_HSTS_SECONDS,
    'SECURE_HSTS_INCLUDE_SUBDOMAINS': settings.SECURE_HSTS_INCLUDE_SUBDOMAINS,
    'SECURE_HSTS_PRELOAD': settings.SECURE_HSTS_PRELOAD,
    'SESSION_COOKIE_NAME': settings.SESSION_COOKIE_NAME,
    'CSRF_COOKIE_NAME': settings.CSRF_COOKIE_NAME,
    'SESSION_COOKIE_DOMAIN': settings.SESSION_COOKIE_DOMAIN,
    'CSRF_COOKIE_DOMAIN': settings.CSRF_COOKIE_DOMAIN,
    'SESSION_COOKIE_PATH': settings.SESSION_COOKIE_PATH,
    'CSRF_COOKIE_PATH': settings.CSRF_COOKIE_PATH,
    'SESSION_COOKIE_HTTPONLY': settings.SESSION_COOKIE_HTTPONLY,
    'CSRF_COOKIE_HTTPONLY': settings.CSRF_COOKIE_HTTPONLY,
    'SESSION_COOKIE_SAMESITE': settings.SESSION_COOKIE_SAMESITE,
    'CSRF_COOKIE_SAMESITE': settings.CSRF_COOKIE_SAMESITE,
    'SILENCED_SYSTEM_CHECKS': settings.SILENCED_SYSTEM_CHECKS,
    'CACHE_BACKEND': settings.CACHES['default']['BACKEND'],
    'CACHE_LOCATION': settings.CACHES['default'].get('LOCATION'),
    'CACHE_KEY_PREFIX': settings.CACHES['default'].get('KEY_PREFIX'),
    'CACHE_TIMEOUT': settings.CACHES['default'].get('TIMEOUT'),
}))
"""

# Builds the cache's connection pool without connecting to a server.
PRINT_CACHE_POOL = """
import json
import django
from django.core.cache import caches
django.setup()
pool = caches['default']._cache._get_connection_pool(write=True)
# Constructing a connection object does not connect.
connection = pool.connection_class(**pool.connection_kwargs)
print(json.dumps({
    'CONNECTION_CLASS': pool.connection_class.__name__,
    'CERT_REQS': int(getattr(connection, 'cert_reqs', -1)),
    'CHECK_HOSTNAME': getattr(connection, 'check_hostname', None),
    'SERVERS': len(caches['default']._servers),
}))
"""

# A made-up host that must never appear in any output.
CSRF_MARKER = "csrf-marker-x4k.example.org"

# A made-up password that must never appear in any output.
REDIS_MARKER = "not-a-real-pw-MARKER"

REJECTED_REDIS_URLS = (
    f"http://u:{REDIS_MARKER}@cache.example.org:6379/0",
    f"unix://u:{REDIS_MARKER}@/tmp/valkey.sock",
    f"postgres://u:{REDIS_MARKER}@cache.example.org/db",
    f"u:{REDIS_MARKER}@cache.example.org:6379",
    "redis://",
    f"redis://u:{REDIS_MARKER}@",
    f"redis://u:{REDIS_MARKER}@cache.example.org:notaport/0",
    f"redis://u:{REDIS_MARKER}@cache.example.org:99999/0",
    # redis-py matches the scheme case-sensitively and fails on first use.
    f"REDIS://u:{REDIS_MARKER}@cache.example.org:6379/0",
    f"Rediss://u:{REDIS_MARKER}@cache.example.org:6379/0",
    # Query arguments override settings, TLS verification included.
    f"rediss://u:{REDIS_MARKER}@cache.example.org:6379/0?ssl_cert_reqs=none",
    f"rediss://u:{REDIS_MARKER}@cache.example.org:6379/0?ssl_check_hostname=false",
    f"redis://u:{REDIS_MARKER}@cache.example.org:6379/0?socket_timeout=0",
    f"redis://u:{REDIS_MARKER}@cache.example.org:6379/0?foo=bar",
    f"redis://u:{REDIS_MARKER}@cache.example.org:6379/0?",
    f"redis://u:{REDIS_MARKER}@cache.example.org:6379/0#frag",
    f"redis://u:{REDIS_MARKER}@cache.example.org:6379/0#",
    # redis-py reads port 0 as unset and a non-numeric db as 0.
    f"redis://u:{REDIS_MARKER}@cache.example.org:0/0",
    f"redis://u:{REDIS_MARKER}@cache.example.org:6379/abc",
    f"redis://u:{REDIS_MARKER}@cache.example.org:6379/0/1",
)

ACCEPTED_REDIS_URLS = (
    "redis://localhost:6379/0",
    "redis://localhost:6379",
    "redis://localhost:6379/",
    "redis://localhost",
    "rediss://u:p@cache.example.org:25061/0",
)


def _env(values: dict[str, str]) -> dict[str, str]:
    """Build a subprocess environment that sets every settings variable."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "DJANGO_SETTINGS_MODULE": "config.settings",
    }
    if "HOME" in os.environ:
        env["HOME"] = os.environ["HOME"]
    for name in SETTINGS_VARS:
        env[name] = values.get(name, "")
    # libpq reads an empty PGSERVICEFILE as a file named "", so these are
    # passed only when a case sets them, and never from the outer shell.
    for name in LIBPQ_VARS:
        if values.get(name):
            env[name] = values[name]
    return env


def _run(args: list[str], values: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=BASE_DIR,
        env=_env(values),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _check(values: dict[str, str], *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(["manage.py", "check", *extra], values)


def _settings(values: dict[str, str]) -> dict[str, object]:
    result = _run(["-c", PRINT_SETTINGS], values)
    if result.returncode != 0:
        raise AssertionError(f"settings failed to load:\n{result.stderr}")
    settings: dict[str, object] = json.loads(result.stdout)
    return settings


def _cache_pool(values: dict[str, str]) -> dict[str, object]:
    result = _run(["-c", PRINT_CACHE_POOL], values)
    if result.returncode != 0:
        raise AssertionError(f"cache pool failed to build:\n{result.stderr}")
    pool: dict[str, object] = json.loads(result.stdout)
    return pool


def _env_example() -> dict[str, str]:
    """Parse simple KEY=VALUE lines from .env.example."""
    values: dict[str, str] = {}
    for line in (BASE_DIR / ".env.example").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip()
    return values


def test_debug_off_without_key_fails_naming_the_variable() -> None:
    result = _check({**PRODUCTION_LIKE, "DJANGO_SECRET_KEY": ""})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "DJANGO_SECRET_KEY" in result.stderr


def test_debug_unset_defaults_off_and_requires_key() -> None:
    result = _check({**PRODUCTION_LIKE, "DJANGO_SECRET_KEY": "", "DJANGO_DEBUG": ""})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "DJANGO_SECRET_KEY" in result.stderr


def test_debug_false_string_means_off() -> None:
    values = _settings({**PRODUCTION_LIKE, "DJANGO_DEBUG": "false"})
    assert values["DEBUG"] is False


def test_debug_on_without_key_uses_labeled_development_key() -> None:
    result = _check(LOCAL_DEBUG)
    assert result.returncode == 0, result.stderr
    values = _settings(LOCAL_DEBUG)
    assert values["DEBUG"] is True
    assert str(values["SECRET_KEY"]).startswith("django-insecure-")


def test_provided_key_is_used() -> None:
    values = _settings(PRODUCTION_LIKE)
    assert values["SECRET_KEY"] == TEST_SECRET_KEY


def test_error_never_echoes_the_secret_key() -> None:
    result = _check({**PRODUCTION_LIKE, "DATABASE_URL": ""})
    assert result.returncode != 0
    assert TEST_SECRET_KEY not in result.stderr
    assert TEST_SECRET_KEY not in result.stdout


def test_empty_database_url_fails_naming_the_variable() -> None:
    result = _check({**PRODUCTION_LIKE, "DATABASE_URL": ""})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "DATABASE_URL" in result.stderr


def test_empty_redis_url_fails_naming_the_variable() -> None:
    result = _check({**PRODUCTION_LIKE, "REDIS_URL": ""})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "REDIS_URL" in result.stderr


def test_database_url_is_parsed() -> None:
    values = _settings(LOCAL_DEBUG)
    assert values["DB_ENGINE"] == "django.db.backends.postgresql"
    assert values["DB_NAME"] == "open"
    assert values["DB_USER"] == "open"
    assert values["DB_HOST"] == "localhost"
    assert values["DB_PORT"] == "5432"


def test_redis_url_is_stored() -> None:
    values = _settings(PRODUCTION_LIKE)
    assert values["REDIS_URL"] == PRODUCTION_LIKE["REDIS_URL"]


def test_cache_uses_redis_with_prefix_and_timeout(subtests: pytest.Subtests) -> None:
    for env in (PRODUCTION_LIKE, LOCAL_DEBUG):
        with subtests.test(redis_url=env["REDIS_URL"]):
            values = _settings(env)
            assert (
                values["CACHE_BACKEND"] == "django.core.cache.backends.redis.RedisCache"
            )
            assert values["CACHE_LOCATION"] == [env["REDIS_URL"]]
            assert values["CACHE_KEY_PREFIX"] == "open"
            assert values["CACHE_TIMEOUT"] == 300


def test_redis_scheme_uses_plain_connection() -> None:
    values = _cache_pool({**LOCAL_DEBUG, "REDIS_URL": "redis://localhost:6379/0"})
    assert values["CONNECTION_CLASS"] == "Connection"


def test_rediss_scheme_uses_tls_with_verification() -> None:
    values = _cache_pool(
        {**PRODUCTION_LIKE, "REDIS_URL": "rediss://u:p@cache.example.org:25061/0"}
    )
    assert values["CONNECTION_CLASS"] == "SSLConnection"
    assert values["CERT_REQS"] == int(ssl.CERT_REQUIRED)
    assert values["CHECK_HOSTNAME"] is True


def test_valid_redis_urls_load(subtests: pytest.Subtests) -> None:
    for url in ACCEPTED_REDIS_URLS:
        with subtests.test(url=url):
            values = _cache_pool({**PRODUCTION_LIKE, "REDIS_URL": url})
            assert values["CONNECTION_CLASS"] in ("Connection", "SSLConnection")


def test_invalid_redis_urls_fail_without_echoing_the_value(
    subtests: pytest.Subtests,
) -> None:
    for url in REJECTED_REDIS_URLS:
        with subtests.test(url=url):
            result = _check({**PRODUCTION_LIKE, "REDIS_URL": url})
            assert result.returncode != 0
            assert "ImproperlyConfigured" in result.stderr
            assert "REDIS_URL is not a Redis URL" in result.stderr
            assert REDIS_MARKER not in result.stderr
            assert REDIS_MARKER not in result.stdout
            assert "cache.example.org" not in result.stderr


def test_separator_in_password_stays_one_server() -> None:
    url = "redis://u:pa,ss;wd@localhost:6379/0"
    values = _settings({**LOCAL_DEBUG, "REDIS_URL": url})
    assert values["CACHE_LOCATION"] == [url]
    pool = _cache_pool({**LOCAL_DEBUG, "REDIS_URL": url})
    assert pool["SERVERS"] == 1


def test_comma_separated_lists() -> None:
    values = _settings(
        {
            **PRODUCTION_LIKE,
            "DJANGO_ALLOWED_HOSTS": "a.example,b.example",
            "CSRF_TRUSTED_ORIGINS": "https://a.example,https://b.example",
        }
    )
    assert values["ALLOWED_HOSTS"] == ["a.example", "b.example"]
    assert values["CSRF_TRUSTED_ORIGINS"] == ["https://a.example", "https://b.example"]


def test_csrf_trusted_origins_refuse_a_non_origin_without_echoing_it(
    subtests: pytest.Subtests,
) -> None:
    for value in (
        f"https://*.{CSRF_MARKER}",
        f"https://{CSRF_MARKER}/",
        f"https://{CSRF_MARKER}/path",
        f"https://{CSRF_MARKER}:443",
        f"http://{CSRF_MARKER}:80",
        CSRF_MARKER,
        "*",
    ):
        for env in (PRODUCTION_LIKE, LOCAL_DEBUG):
            with subtests.test(value=value, debug=env["DJANGO_DEBUG"]):
                result = _check({**env, "CSRF_TRUSTED_ORIGINS": value})
                assert result.returncode != 0
                assert "ImproperlyConfigured" in result.stderr
                assert "CSRF_TRUSTED_ORIGINS" in result.stderr
                assert CSRF_MARKER not in result.stderr
                assert CSRF_MARKER not in result.stdout


def test_csrf_trusted_origins_need_https_with_debug_off() -> None:
    value = f"https://a.example.org,http://{CSRF_MARKER}"
    result = _check({**PRODUCTION_LIKE, "CSRF_TRUSTED_ORIGINS": value})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "CSRF_TRUSTED_ORIGINS must list only https" in result.stderr
    assert CSRF_MARKER not in result.stderr


def test_csrf_trusted_origins_allow_http_with_debug_on() -> None:
    value = "http://localhost:8081,https://a.example.org"
    values = _settings({**LOCAL_DEBUG, "CSRF_TRUSTED_ORIGINS": value})
    assert values["CSRF_TRUSTED_ORIGINS"] == [
        "http://localhost:8081",
        "https://a.example.org",
    ]


def test_lists_default_empty() -> None:
    values = _settings(
        {**LOCAL_DEBUG, "DJANGO_ALLOWED_HOSTS": "", "CSRF_TRUSTED_ORIGINS": ""}
    )
    assert values["ALLOWED_HOSTS"] == []
    assert values["CSRF_TRUSTED_ORIGINS"] == []


def test_debug_off_sets_security_block() -> None:
    values = _settings(PRODUCTION_LIKE)
    assert values["SECURE_PROXY_SSL_HEADER"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    assert values["SECURE_SSL_REDIRECT"] is True
    assert values["SESSION_COOKIE_SECURE"] is True
    assert values["CSRF_COOKIE_SECURE"] is True
    assert values["SECURE_HSTS_SECONDS"] == 31536000
    assert values["SECURE_HSTS_INCLUDE_SUBDOMAINS"] is True
    assert values["SECURE_HSTS_PRELOAD"] is True


def test_debug_on_leaves_security_block_off() -> None:
    values = _settings(LOCAL_DEBUG)
    assert values["SECURE_PROXY_SSL_HEADER"] is None
    assert values["SECURE_SSL_REDIRECT"] is False
    assert values["SESSION_COOKIE_SECURE"] is False
    assert values["CSRF_COOKIE_SECURE"] is False
    assert values["SECURE_HSTS_SECONDS"] == 0


def test_production_like_values_pass_deploy_check() -> None:
    result = _check(PRODUCTION_LIKE, "--deploy", "--fail-level", "WARNING")
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert "System check identified no issues (0 silenced)." in output
    assert "WARNINGS" not in output


def test_a_deploy_warning_fails_the_deploy_check() -> None:
    # A short key is a deploy warning (security.W009), not an error.
    values = {**PRODUCTION_LIKE, "DJANGO_SECRET_KEY": "short-made-up-key"}
    result = _check(values, "--deploy", "--fail-level", "WARNING")
    assert result.returncode != 0
    assert "security.W009" in result.stdout + result.stderr


def test_ci_runs_the_deploy_check_with_values_that_pass() -> None:
    workflow = yaml.safe_load((BASE_DIR / ".github/workflows/ci.yml").read_text())
    [step] = [
        step
        for step in workflow["jobs"]["test-checks"]["steps"]
        if str(step.get("run", "")).endswith(DEPLOY_CHECK)
    ]
    # The step generates its field encryption key and its VAPID key
    # when it runs, so no key is stored in the workflow (ADR 0046, ADR
    # 0075). This test does the same.
    assert step["run"] == GENERATED_KEY_PREFIX + DEPLOY_CHECK
    env = {name: str(value) for name, value in step["env"].items()}
    assert "FIELD_ENCRYPTION_KEYS" not in env
    assert "VAPID_PRIVATE_KEY" not in env
    env["FIELD_ENCRYPTION_KEYS"] = Fernet.generate_key().decode()
    env["VAPID_PRIVATE_KEY"] = generate_vapid_private_key()
    assert env["DJANGO_DEBUG"] == "false"
    assert set(env) <= set(SETTINGS_VARS)
    result = _check(env, "--deploy", "--fail-level", "WARNING")
    assert result.returncode == 0, result.stdout + result.stderr


def test_no_system_check_is_silenced(subtests: pytest.Subtests) -> None:
    for env in (PRODUCTION_LIKE, LOCAL_DEBUG):
        with subtests.test(debug=env["DJANGO_DEBUG"]):
            assert _settings(env)["SILENCED_SYSTEM_CHECKS"] == []


def test_debug_off_uses_host_prefixed_cookies() -> None:
    values = _settings(PRODUCTION_LIKE)
    assert values["SESSION_COOKIE_NAME"] == "__Host-sessionid"
    assert values["CSRF_COOKIE_NAME"] == "__Host-csrftoken"
    assert values["SESSION_COOKIE_SECURE"] is True
    assert values["CSRF_COOKIE_SECURE"] is True


def test_debug_on_keeps_plain_cookie_names() -> None:
    values = _settings(LOCAL_DEBUG)
    assert values["SESSION_COOKIE_NAME"] == "sessionid"
    assert values["CSRF_COOKIE_NAME"] == "csrftoken"


def test_cookie_attributes_in_both_modes(subtests: pytest.Subtests) -> None:
    for env in (PRODUCTION_LIKE, LOCAL_DEBUG):
        with subtests.test(debug=env["DJANGO_DEBUG"]):
            values = _settings(env)
            assert values["SESSION_COOKIE_DOMAIN"] is None
            assert values["CSRF_COOKIE_DOMAIN"] is None
            assert values["SESSION_COOKIE_PATH"] == "/"
            assert values["CSRF_COOKIE_PATH"] == "/"
            assert values["SESSION_COOKIE_HTTPONLY"] is True
            # allauth's browser client reads the CSRF token.
            assert values["CSRF_COOKIE_HTTPONLY"] is False
            assert values["SESSION_COOKIE_SAMESITE"] == "Lax"
            assert values["CSRF_COOKIE_SAMESITE"] == "Lax"


def test_env_example_values_pass_check() -> None:
    values = _env_example()
    assert set(values) == set(SETTINGS_VARS)
    assert values["DJANGO_SECRET_KEY"] == ""
    result = _check(values)
    assert result.returncode == 0, result.stderr
    # A fresh .env passes with no warning either, accounts.W001 (passkey
    # origins under WEBAUTHN_RP_ID) included (#196).
    assert "System check identified no issues" in result.stdout
    assert "WARNINGS" not in result.stdout + result.stderr
