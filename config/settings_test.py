"""Settings for the pytest run.

pytest loads this module (see [tool.pytest.ini_options] in pyproject.toml).
It applies the same overrides as config/test_runner.py, the `manage.py test`
counterpart, and nothing else: tests run over plain http, with an
in-memory cache, with Celery tasks run eagerly in the caller and an
in-memory broker, with plain static file storage, with a fast password hasher, with the
admin at admin/, with a field encryption key and a VAPID key generated at import, and
with the breached password check pointed at a local port nothing listens
on, and with allauth's dummy social login provider and Google's and
Facebook's apps installed, those two with no credentials. The overrides live in the settings module, so
every process that loads it, parallel workers included, gets them. A test
fails if the two sets of overrides drift apart.
"""

from django.conf import global_settings

from config import test_runner as _test_runner
from config.settings import *  # noqa: F403

# A developer's .env may give the admin a private path, as production
# does. Tests use the local default (#101).
ADMIN_URL = "admin/"

# With DEBUG off, settings turn on the https redirect. Tests use plain http.
SECURE_SSL_REDIRECT = False

# Settings point the cache at Valkey. Tests use an in-memory cache instead.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Settings point Celery at a Valkey broker. Tests run each task eagerly in
# the caller, raising its errors, so no broker is needed.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
# And the broker is in memory, so even a test that turns eager mode off
# never reaches the Valkey in a developer's .env (#373).
CELERY_BROKER_URL = _test_runner._TEST_OVERRIDES["CELERY_BROKER_URL"]
# Settings name OPEN's Valkey transport, which kombu would take over the
# URL's scheme, so the test run names the in-memory one too.
CELERY_BROKER_TRANSPORT = _test_runner._TEST_OVERRIDES["CELERY_BROKER_TRANSPORT"]

# Settings store static files with hashed names from a manifest that
# collectstatic writes. Tests use the plain storage, so no collectstatic.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    # Profile pictures in memory (#169): no Space, credential, or disk.
    "profile_pictures": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
}
# Off whatever .env says: tests turn them on where they need them.
PROFILE_PICTURES_ENABLED = False
CLUB_PICTURES_ENABLED = False
CLUB_MEMBERS_ENABLED = False
RATING_CHANGE_EMAILS_ENABLED = False
MATCH_PREDICTIONS_ENABLED = False
RATING_SIMULATIONS_ENABLED = False
RATING_CARDS_ENABLED = False
STATUS_CHECKS_ALERT_ENABLED = False
ADMIN_WEBAUTHN_ORIGIN = ""

# Settings hash passwords with Django's default, PBKDF2, at production
# strength: about 80 ms per hash, which made hashing most of the run time.
# Tests hash with fast MD5 first. The defaults stay listed after it, so
# identify_hasher still recognizes their hashes (partner client secrets).
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
    *global_settings.PASSWORD_HASHERS,
]

# Personal data fields need an encryption key (ADR 0046). The test
# runner module generates one per process at import, so no key is ever
# stored and both sets of overrides hold the same one.
FIELD_ENCRYPTION_KEYS = _test_runner._TEST_OVERRIDES["FIELD_ENCRYPTION_KEYS"]

# Web push signs with a VAPID key (ADR 0075). The test runner module
# generates one per process at import, so no key is ever stored.
VAPID_PRIVATE_KEY = _test_runner._TEST_OVERRIDES["VAPID_PRIVATE_KEY"]
VAPID_SUBJECT = _test_runner._TEST_OVERRIDES["VAPID_SUBJECT"]

# The breached password check (#100) asks a public service. Tests point
# it at a local port nothing listens on; conftest.py also replaces its
# transport for every test.
PASSWORD_BREACH_API_URL = _test_runner._TEST_OVERRIDES["PASSWORD_BREACH_API_URL"]

# Social login (#176, ADR 0151): allauth's dummy provider, for tests only,
# and Google's and Facebook's apps with no credentials, even when .env turns
# one on (#177, #178). A half-set .env still stops the tests: config.settings refuses it.
INSTALLED_APPS = _test_runner._TEST_OVERRIDES["INSTALLED_APPS"]
SOCIALACCOUNT_PROVIDERS = _test_runner._TEST_OVERRIDES["SOCIALACCOUNT_PROVIDERS"]
