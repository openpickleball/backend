"""Test runner for `manage.py test`.

It serves the suite over plain http, swaps the cache for an in-memory
one, runs Celery tasks eagerly, stores static files without the
collectstatic manifest, hashes passwords with a fast hasher, serves the
admin at admin/, encrypts personal data fields with a key generated
when this module is imported, signs web push with a VAPID key generated
the same way, points the breached password check at
a local port nothing listens on, and installs allauth's dummy social
login provider and Google's and Facebook's apps with no credentials, so
the tests need no cache server, broker, collectstatic step, stored key,
or network.
"""

import base64
from typing import Any

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import global_settings, settings
from django.test.runner import DiscoverRunner, ParallelTestSuite
from django.test.utils import override_settings

from config import settings as _base_settings

# With DEBUG off, settings turn on SECURE_SSL_REDIRECT, so every test
# client request would get a 301 to https. Tests run over plain http.
# Settings point the cache at Valkey. Tests use LocMemCache instead.
# Settings point Celery at a Valkey broker. Tests run tasks eagerly, with
# an in-memory broker, so no test can publish to a running Valkey.
# Settings store static files with hashed names from a manifest that
# collectstatic writes. Tests use the plain storage instead.
# Settings hash passwords with production-strength PBKDF2. Tests hash with
# fast MD5 first and keep the defaults, so identify_hasher still knows them.
# A developer's .env may give the admin a private path. Tests use admin/.
# Personal data fields need an encryption key (ADR 0046). Each process
# generates its own when it imports this module, so no key is ever
# stored; config/settings_test.py reads this one, so the two sets match.
# Web push needs a VAPID key with DEBUG off (ADR 0075). Each process
# generates its own the same way, so no key is ever stored, and the
# subject is a made-up address at an example domain.
# The breached password check (#100) would ask a public service. Tests
# point it at a local port nothing listens on, so a test that misses the
# pytest stand-in (conftest.py) fails open instead of reaching the network.
_UNREACHABLE_BREACH_API_URL = "http://127.0.0.1:9/range/"
# Social login (#176, ADR 0151): tests drive allauth's dummy provider,
# which signs in with a form instead of a real provider. Only the tests
# install it, and it needs no credentials (it uses no SocialApp).
# Production settings never list it, and a test checks that.
DUMMY_PROVIDER_APP = "allauth.socialaccount.providers.dummy"
# Google's app (#177) and Facebook's (#178) are off by default, and an app
# cannot be installed for one test, so the tests install both for all. With
# no credentials neither is listed or starts a login; google.py and
# facebook.py in apps/accounts/tests add made-up ones. Each is installed
# once, and with none, even when a developer's .env turns it on. A half-set
# .env still stops the tests: config.settings, imported above, refuses it.
GOOGLE_PROVIDER_APP = "allauth.socialaccount.providers.google"
FACEBOOK_PROVIDER_APP = "allauth.socialaccount.providers.facebook"


def _with_test_providers(apps: list[str]) -> list[str]:
    """``apps`` with the dummy provider, Google, and Facebook right after
    allauth.socialaccount, each once."""
    providers = [DUMMY_PROVIDER_APP, GOOGLE_PROVIDER_APP, FACEBOOK_PROVIDER_APP]
    others = [app for app in apps if app not in providers]
    after = others.index("allauth.socialaccount") + 1
    return [*others[:after], *providers, *others[after:]]


def generate_vapid_private_key() -> str:
    """Return a new VAPID private key as VAPID_PRIVATE_KEY takes it.

    Urlsafe base64, without padding, of the raw 32-byte P-256 private
    scalar. For tests only: never store the result.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    raw = key.private_numbers().private_value.to_bytes(32, "big")
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


_TEST_OVERRIDES: dict[str, Any] = {
    "SECURE_SSL_REDIRECT": False,
    "ADMIN_URL": "admin/",
    "CACHES": {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    "CELERY_TASK_ALWAYS_EAGER": True,
    "CELERY_TASK_EAGER_PROPAGATES": True,
    "CELERY_BROKER_URL": "memory://",
    "CELERY_BROKER_TRANSPORT": "memory",
    "STORAGES": {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
        # Profile pictures in memory (#169): no Space, credential, or disk.
        "profile_pictures": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    },
    # Off whatever .env says: tests turn them on where they need them.
    "PROFILE_PICTURES_ENABLED": False,
    "CLUB_PICTURES_ENABLED": False,
    "CLUB_MEMBERS_ENABLED": False,
    "RATING_CHANGE_EMAILS_ENABLED": False,
    "MATCH_PREDICTIONS_ENABLED": False,
    "RATING_SIMULATIONS_ENABLED": False,
    "RATING_CARDS_ENABLED": False,
    "STATUS_CHECKS_ALERT_ENABLED": False,
    "ADMIN_WEBAUTHN_ORIGIN": "",
    "PASSWORD_HASHERS": [
        "django.contrib.auth.hashers.MD5PasswordHasher",
        *global_settings.PASSWORD_HASHERS,
    ],
    "FIELD_ENCRYPTION_KEYS": [Fernet.generate_key().decode()],
    "PASSWORD_BREACH_API_URL": _UNREACHABLE_BREACH_API_URL,
    "VAPID_PRIVATE_KEY": generate_vapid_private_key(),
    "VAPID_SUBJECT": "mailto:push@example.org",
    "INSTALLED_APPS": _with_test_providers(_base_settings.INSTALLED_APPS),
    "SOCIALACCOUNT_PROVIDERS": {"dummy": {}},
}


class HttpParallelTestSuite(ParallelTestSuite):
    """Apply the test overrides in parallel workers too.

    Workers started with spawn (the default on macOS and Windows) import
    settings afresh, so the parent's override does not reach them. Django
    calls process_setup in each such worker before django.setup().
    """

    # Django calls this as a plain function with process_setup_args, so it
    # takes no self.
    def process_setup(*args: Any) -> None:
        # Load settings first. It runs before django.setup(), and enabling an
        # override on settings not yet loaded would hide all of them.
        settings.SECURE_SSL_REDIRECT  # noqa: B018
        overrides = dict(_TEST_OVERRIDES)
        installed_apps = overrides.pop("INSTALLED_APPS")
        override_settings(**overrides).enable()
        # override_settings swaps INSTALLED_APPS only in a ready app
        # registry. This runs before django.setup(), which then reads the
        # value set here.
        settings.INSTALLED_APPS = installed_apps


class HttpTestRunner(DiscoverRunner):
    """Run the suite over plain http, an in-memory cache, and eager tasks.

    This turns the redirect off, swaps the cache, runs Celery tasks
    eagerly, and swaps the static files storage for the test run only,
    in the parent and in parallel workers. Production settings are
    unchanged.
    """

    parallel_test_suite = HttpParallelTestSuite

    def setup_test_environment(self, **kwargs: Any) -> None:
        super().setup_test_environment(**kwargs)
        self._test_override = override_settings(**_TEST_OVERRIDES)
        self._test_override.enable()

    def teardown_test_environment(self, **kwargs: Any) -> None:
        self._test_override.disable()
        super().teardown_test_environment(**kwargs)
