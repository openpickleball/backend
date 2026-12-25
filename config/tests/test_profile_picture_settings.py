"""Profile picture settings (#169, ADR 0107).

Unset, ``PROFILE_PICTURES_ENABLED`` is on with DEBUG on and off otherwise. The ``profile_pictures``
storage is a private S3 bucket (a DigitalOcean Space) when
``PROFILE_PICTURES_BUCKET`` is set, and local files otherwise. With DEBUG
off and the setting on, a missing bucket or credential stops startup,
naming the variable and never a value.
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
    'ENABLED': settings.PROFILE_PICTURES_ENABLED,
    'STORAGE': settings.STORAGES['profile_pictures'],
    'UPLOAD_RATE': settings.API_PROFILE_PICTURE_THROTTLE_PER_DAY,
    'REPORT_RATE': settings.API_PICTURE_REPORT_THROTTLE_PER_DAY,
    'BOTO': {
        name: settings.LOGGING['loggers'].get(name, {}).get('level')
        for name in ('boto3', 'botocore', 's3transfer')
    },
}, default=str))
"""

# Made up for tests only. Not a real credential.
SECRET_MARKER = "made-up-space-secret-x9"
SPACE = {
    "PROFILE_PICTURES_BUCKET": "open-pictures-test",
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


def test_on_by_default_with_debug_on_and_local_files() -> None:
    # Developers see finished features (#840).
    loaded = _load(LOCAL_DEBUG)
    assert loaded["ENABLED"] is True
    storage = loaded["STORAGE"]
    assert isinstance(storage, dict)
    assert storage["BACKEND"] == "django.core.files.storage.FileSystemStorage"
    assert str(storage["OPTIONS"]["location"]).endswith("var/profile-pictures")


def test_debug_can_turn_it_off() -> None:
    values = {**LOCAL_DEBUG, "PROFILE_PICTURES_ENABLED": "false"}
    assert _load(values)["ENABLED"] is False


def test_off_by_default_with_debug_off() -> None:
    assert _load(PRODUCTION_LIKE)["ENABLED"] is False


def test_throttle_defaults() -> None:
    loaded = _load(LOCAL_DEBUG)
    assert loaded["UPLOAD_RATE"] == 10
    assert loaded["REPORT_RATE"] == 5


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


def test_enabled_with_debug_off_and_a_space_starts() -> None:
    loaded = _load({**PRODUCTION_LIKE, **SPACE, "PROFILE_PICTURES_ENABLED": "true"})
    assert loaded["ENABLED"] is True


@pytest.mark.parametrize(
    "missing",
    [
        "PROFILE_PICTURES_BUCKET",
        "PROFILE_PICTURES_ENDPOINT_URL",
        "PROFILE_PICTURES_ACCESS_KEY_ID",
        "PROFILE_PICTURES_SECRET_ACCESS_KEY",
    ],
)
def test_enabled_with_debug_off_refuses_a_missing_value(missing: str) -> None:
    values = {**PRODUCTION_LIKE, **SPACE, "PROFILE_PICTURES_ENABLED": "true"}
    values[missing] = ""
    stderr = _failure(values)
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


def test_a_bad_flag_stops_startup() -> None:
    stderr = _failure({**LOCAL_DEBUG, "PROFILE_PICTURES_ENABLED": "maybe"})
    assert "PROFILE_PICTURES_ENABLED" in stderr
