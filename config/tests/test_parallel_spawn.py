"""The test runner's overrides hold in parallel workers started with spawn.

The test runner applies the test overrides in `config/test_runner.py` for
the test run. They must also hold in parallel workers that re-import
settings (spawn start method, the default on macOS and Windows). The probe
checks two of them, the https redirect and the cache: REDIS_URL points at
a closed port, so a pass proves no cache server is used.

This runs a small probe suite with --parallel 2 under spawn in a fresh
process. Nothing is written outside a temporary directory.
"""

import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet
from django.test import SimpleTestCase

from config.test_runner import generate_vapid_private_key

BASE_DIR = Path(__file__).resolve().parent.parent.parent

PROBE_TESTS = """
import multiprocessing

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache
from django.test import SimpleTestCase


class _Probe:
    def test_worker_serves_plain_http(self):
        # Proves the test runs in a parallel worker, not the parent.
        self.assertIsNotNone(multiprocessing.parent_process())
        self.assertIs(settings.DEBUG, False)
        self.assertIs(settings.SECURE_SSL_REDIRECT, False)
        response = self.client.get('/no-such-page/')
        self.assertEqual(response.status_code, 404)

    def test_worker_uses_in_memory_cache(self):
        self.assertIsNotNone(multiprocessing.parent_process())
        cache = caches['default']
        self.assertIsInstance(cache, LocMemCache)
        cache.set('probe-key', 'ok')
        self.assertEqual(cache.get('probe-key'), 'ok')


class FirstProbeTests(_Probe, SimpleTestCase):
    pass


class SecondProbeTests(_Probe, SimpleTestCase):
    pass
"""

RUN_SPAWN = f"""
import multiprocessing
import sys

if __name__ == '__main__':
    multiprocessing.set_start_method('spawn', force=True)
    sys.path.insert(0, {str(BASE_DIR)!r})
    from django.core.management import execute_from_command_line

    execute_from_command_line(
        ['manage.py', 'test', 'spawn_probe_tests', '--parallel', '2']
    )
"""


class ParallelSpawnTests(SimpleTestCase):
    def test_spawned_workers_keep_test_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "spawn_probe_tests.py").write_text(PROBE_TESTS)
            (tmp_path / "run_spawn.py").write_text(RUN_SPAWN)
            env = {
                "PATH": os.environ.get("PATH", ""),
                "DJANGO_SETTINGS_MODULE": "config.settings",
                # Every settings variable is set, so no .env value is used.
                "DJANGO_DEBUG": "False",
                # Generated at runtime for this test only.
                "DJANGO_SECRET_KEY": secrets.token_urlsafe(50),
                "DJANGO_ALLOWED_HOSTS": "",
                "DATABASE_URL": "postgres://open@localhost:5432/open",
                "DIRECT_DATABASE_URL": "",
                "DATABASE_POOLED": "",
                "SIGNUP_OPEN": "",
                # Nothing listens here. The cache must not be used.
                "REDIS_URL": "redis://127.0.0.1:1/0",
                "CSRF_TRUSTED_ORIGINS": "",
                "CORS_ALLOWED_ORIGINS": "",
                # https, since DEBUG is off.
                "FRONTEND_URL": "https://app.example.org",
                # DEBUG off needs a real email backend. Made-up key, never used.
                "EMAIL_BACKEND": "anymail.backends.resend.EmailBackend",
                "RESEND_API_KEY": "re_made_up_test_only_" + "x" * 16,
                "DEFAULT_FROM_EMAIL": "OPEN <noreply@example.org>",
                # DEBUG off needs a private admin path. Made up.
                "ADMIN_URL": "staff-test-x7/",
                # DEBUG off needs a field encryption key. Generated here.
                "FIELD_ENCRYPTION_KEYS": Fernet.generate_key().decode(),
                # And a VAPID key (ADR 0075). Generated here, and a made-up subject.
                "VAPID_PRIVATE_KEY": generate_vapid_private_key(),
                "VAPID_SUBJECT": "mailto:push@example.org",
            }
            if "HOME" in os.environ:
                env["HOME"] = os.environ["HOME"]
            result = subprocess.run(
                [sys.executable, "run_spawn.py"],
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("Ran 4 tests", output)
        self.assertIn("OK", output)
