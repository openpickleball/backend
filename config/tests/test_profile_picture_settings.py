"""Profile picture settings (#169, ADR 0107).

The ``profile_pictures`` storage, which Club pictures share (#885, ADR 0172),
is a private S3 bucket (a DigitalOcean Space) when ``PROFILE_PICTURES_BUCKET``
is set. Without one it is local files with DEBUG on, and with DEBUG off a
storage that refuses every call (ADR 0174). A half-done configuration stops
startup, naming the variables and never a value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

PRINT = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps({
    'STORAGE': settings.STORAGES['profile_pictures'],
    'UPLOAD_RATE': settings.API_PROFILE_PICTURE_THROTTLE_PER_DAY,
    'REPORT_RATE': settings.API_PICTURE_REPORT_THROTTLE_PER_DAY,
    'CLUB_UPLOAD_RATE': settings.API_CLUB_PICTURE_THROTTLE_PER_DAY,
    'CLUB_REPORT_RATE': settings.API_CLUB_PICTURE_REPORT_THROTTLE_PER_DAY,
    'BOTO': {
        name: settings.LOGGING['loggers'].get(name, {}).get('level')
        for name in ('boto3', 'botocore', 's3transfer')
    },
}, default=str))
"""
PRINT_LIMITS = """
import json
from django.conf import settings
options = settings.STORAGES['profile_pictures']['OPTIONS']
client, transfer = options['client_config'], options['transfer_config']
print(json.dumps({
    'connect_timeout': client.connect_timeout,
    'read_timeout': client.read_timeout,
    'retries': client.retries,
    'num_download_attempts': transfer.num_download_attempts,
    'use_threads': transfer.use_threads,
}))
"""

# Made up for tests only. Not a real credential.
SECRET_MARKER = "made-up-space-secret-x9"
BUCKET = "PROFILE_PICTURES_BUCKET"
LIMITS = ("client", "transfer")
SPACE = {
    BUCKET: "open-pictures-test",
    "PROFILE_PICTURES_REGION": "nyc3",
    "PROFILE_PICTURES_ENDPOINT_URL": "https://nyc3.digitaloceanspaces.example.org",
    "PROFILE_PICTURES_ACCESS_KEY_ID": "MADEUPKEYID",
    "PROFILE_PICTURES_SECRET_ACCESS_KEY": SECRET_MARKER,
}


def _load(values: dict[str, str]) -> dict[str, object]:
    result = _run(["-c", PRINT], values)
    assert result.returncode == 0, result.stderr
    loaded: dict[str, object] = json.loads(result.stdout)
    return loaded


def _failure(values: dict[str, str]) -> str:
    result = _run(["-c", PRINT], values)
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    return result.stderr


@pytest.mark.parametrize("values", [{}, {"PROFILE_PICTURES_REGION": "nyc3"}])
def test_debug_on_without_a_bucket_uses_local_files(values: dict[str, str]) -> None:
    storage = _load({**LOCAL_DEBUG, **values})["STORAGE"]
    assert isinstance(storage, dict)
    assert storage["BACKEND"] == "django.core.files.storage.FileSystemStorage"
    assert str(storage["OPTIONS"]["location"]).endswith("var/profile-pictures")


@pytest.mark.parametrize("empty", ["", "  "])
def test_debug_off_starts_without_a_bucket_and_refuses_every_call(empty: str) -> None:
    assert _load({**PRODUCTION_LIKE, **dict.fromkeys(SPACE, empty)})["STORAGE"] == {
        "BACKEND": "apps.players.storage.UnavailableStorage"
    }


@pytest.mark.parametrize("name", [name for name in SPACE if name != BUCKET])
def test_debug_off_refuses_a_space_without_its_bucket(name: str) -> None:
    """One lost variable must not quietly turn every picture off."""
    stderr = _failure({**PRODUCTION_LIKE, name: SPACE[name]})
    assert BUCKET in stderr
    assert name in stderr
    assert SPACE[name] not in stderr


def test_throttle_defaults() -> None:
    loaded = _load(LOCAL_DEBUG)
    assert loaded["UPLOAD_RATE"] == 10
    assert loaded["REPORT_RATE"] == 5
    assert loaded["CLUB_UPLOAD_RATE"] == 10
    assert loaded["CLUB_REPORT_RATE"] == 5


def test_boto_loggers_stay_at_warning() -> None:
    assert _load(LOCAL_DEBUG)["BOTO"] == {
        "boto3": "WARNING",
        "botocore": "WARNING",
        "s3transfer": "WARNING",
    }


def test_a_bucket_makes_a_private_s3_storage() -> None:
    storage = _load({**LOCAL_DEBUG, **SPACE})["STORAGE"]
    assert isinstance(storage, dict)
    assert storage["BACKEND"] == "storages.backends.s3.S3Storage"
    # Compared by their values below: neither has an equality of its own.
    limits = [storage["OPTIONS"].pop(f"{name}_config") for name in LIMITS]
    assert all(limits)
    assert storage["OPTIONS"] == {
        "bucket_name": "open-pictures-test",
        "region_name": "nyc3",
        "endpoint_url": "https://nyc3.digitaloceanspaces.example.org",
        "access_key": "MADEUPKEYID",
        "secret_key": SECRET_MARKER,
        "default_acl": "private",
        "querystring_auth": True,
        "file_overwrite": False,
        "location": "",
    }


def test_a_call_to_the_space_ends_well_inside_gunicorns_30_seconds() -> None:
    result = _run(["-c", PRINT_LIMITS], {**LOCAL_DEBUG, **SPACE})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "connect_timeout": 3,
        "read_timeout": 5,
        "retries": {"total_max_attempts": 2, "mode": "standard"},
        "num_download_attempts": 1,
        "use_threads": True,
    }


def test_debug_off_with_a_space_uses_it() -> None:
    storage = _load({**PRODUCTION_LIKE, **SPACE})["STORAGE"]
    assert isinstance(storage, dict)
    assert storage["BACKEND"] == "storages.backends.s3.S3Storage"


@pytest.mark.parametrize(
    "missing",
    [
        "PROFILE_PICTURES_BUCKET",
        "PROFILE_PICTURES_ENDPOINT_URL",
        "PROFILE_PICTURES_ACCESS_KEY_ID",
        "PROFILE_PICTURES_SECRET_ACCESS_KEY",
    ],
)
def test_debug_off_refuses_a_missing_value(missing: str) -> None:
    stderr = _failure({**PRODUCTION_LIKE, **SPACE, missing: ""})
    assert missing in stderr
    assert SECRET_MARKER not in stderr


@pytest.mark.parametrize(
    "missing",
    [
        "PROFILE_PICTURES_ENDPOINT_URL",
        "PROFILE_PICTURES_ACCESS_KEY_ID",
        "PROFILE_PICTURES_SECRET_ACCESS_KEY",
    ],
)
def test_a_bucket_without_its_credentials_is_refused(missing: str) -> None:
    # Without its own keys, boto3 would fall back to AWS variables or
    # files on the host.
    stderr = _failure({**LOCAL_DEBUG, **SPACE, missing: ""})
    assert missing in stderr
    assert SECRET_MARKER not in stderr


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://nyc3.digitaloceanspaces.example.org",
        "https://nyc3.digitaloceanspaces.example.org/path",
        "https://user@nyc3.digitaloceanspaces.example.org",
        "https://nyc3.digitaloceanspaces.example.org?x=1",
        "nyc3.digitaloceanspaces.example.org",
    ],
)
def test_debug_off_refuses_an_endpoint_that_is_not_an_https_origin(
    endpoint: str,
) -> None:
    values = {**PRODUCTION_LIKE, **SPACE, "PROFILE_PICTURES_ENDPOINT_URL": endpoint}
    stderr = _failure(values)
    assert "PROFILE_PICTURES_ENDPOINT_URL" in stderr
    assert endpoint not in stderr
