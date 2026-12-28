"""The Club picture settings (#885, ADR 0172).

``CLUB_PICTURES_ENABLED`` is its own switch, unset on with DEBUG on and off
otherwise. The pictures share the ``profile_pictures`` storage, so either
switch needs the bucket with DEBUG off, and the error names the one that is
on.
"""

import json

import pytest

from config.tests.test_profile_picture_settings import SPACE
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

PRINT = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps({
    'CLUB': settings.CLUB_PICTURES_ENABLED,
    'PLAYER': settings.PROFILE_PICTURES_ENABLED,
    'BACKEND': settings.STORAGES['profile_pictures']['BACKEND'],
    'UPLOAD_RATE': settings.API_CLUB_PICTURE_THROTTLE_PER_DAY,
    'REPORT_RATE': settings.API_CLUB_PICTURE_REPORT_THROTTLE_PER_DAY,
}))
"""
S3 = "storages.backends.s3.S3Storage"


def _load(values: dict[str, str]) -> dict[str, object]:
    result = _run(["-c", PRINT], values)
    assert result.returncode == 0, result.stderr
    loaded: dict[str, object] = json.loads(result.stdout)
    return loaded


def test_the_defaults_with_debug_on() -> None:
    assert _load(LOCAL_DEBUG) == {
        "CLUB": True,
        "PLAYER": True,
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "UPLOAD_RATE": 10,
        "REPORT_RATE": 5,
    }


def test_off_by_default_with_debug_off() -> None:
    assert _load(PRODUCTION_LIKE)["CLUB"] is False


def test_profile_pictures_on_leave_club_pictures_off() -> None:
    # Production has the first on when this ships.
    loaded = _load({**PRODUCTION_LIKE, **SPACE, "PROFILE_PICTURES_ENABLED": "true"})

    assert (loaded["PLAYER"], loaded["CLUB"]) == (True, False)


def test_club_pictures_can_be_on_alone() -> None:
    loaded = _load({**PRODUCTION_LIKE, **SPACE, "CLUB_PICTURES_ENABLED": "true"})

    assert (loaded["PLAYER"], loaded["CLUB"]) == (False, True)
    assert loaded["BACKEND"] == S3


@pytest.mark.parametrize(
    ("on", "named"),
    [
        (("CLUB_PICTURES_ENABLED",), "CLUB_PICTURES_ENABLED"),
        (("PROFILE_PICTURES_ENABLED",), "PROFILE_PICTURES_ENABLED"),
        (
            ("PROFILE_PICTURES_ENABLED", "CLUB_PICTURES_ENABLED"),
            "PROFILE_PICTURES_ENABLED",
        ),
    ],
)
def test_a_switch_that_is_on_with_debug_off_needs_the_bucket(
    on: tuple[str, ...], named: str
) -> None:
    result = _run(["-c", PRINT], {**PRODUCTION_LIKE, **dict.fromkeys(on, "true")})

    assert result.returncode != 0
    assert f"Set PROFILE_PICTURES_BUCKET when {named} is on" in result.stderr


def test_a_bad_flag_stops_startup() -> None:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, "CLUB_PICTURES_ENABLED": "maybe"})

    assert result.returncode != 0
    assert "CLUB_PICTURES_ENABLED" in result.stderr
