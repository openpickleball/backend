"""The VAPID settings for web push (issue #369, ADR 0075 item 10).

VAPID_PRIVATE_KEY is urlsafe base64 (padding optional) of a raw 32-byte
P-256 private key. VAPID_SUBJECT is a mailto: address or an https URL.
With DEBUG off both are required; with DEBUG on both may be empty, and
then push is off. A bad value stops startup, naming the variable and
never echoing the value. Keys are generated at test time: none is
committed.
"""

import base64
import json

import pytest

from config.test_runner import generate_vapid_private_key
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

PRINT_VAPID = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps([settings.VAPID_PRIVATE_KEY, settings.VAPID_SUBJECT]))
"""
MARKER = "MARKERx9"


def _values(env: dict[str, str]) -> list[str]:
    result = _run(["-c", PRINT_VAPID], env)
    assert result.returncode == 0, result.stderr
    loaded: list[str] = json.loads(result.stdout)
    return loaded


def _refused(env: dict[str, str], name: str) -> str:
    result = _run(["manage.py", "check"], env)
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    return result.stderr + result.stdout


def test_production_like_values_load() -> None:
    key = PRODUCTION_LIKE["VAPID_PRIVATE_KEY"]
    assert _values(PRODUCTION_LIKE) == [key, PRODUCTION_LIKE["VAPID_SUBJECT"]]


def test_padding_is_optional() -> None:
    key = generate_vapid_private_key()
    assert "=" not in key
    padded = key + "="
    env = {**PRODUCTION_LIKE, "VAPID_PRIVATE_KEY": padded}
    assert _values(env)[0] == padded


@pytest.mark.parametrize("name", ["VAPID_PRIVATE_KEY", "VAPID_SUBJECT"])
@pytest.mark.parametrize("value", ["", " "])
def test_debug_off_requires_both(name: str, value: str) -> None:
    output = _refused({**PRODUCTION_LIKE, name: value}, name)
    assert "DJANGO_DEBUG" in output


def test_debug_on_may_leave_both_empty() -> None:
    assert _values({**LOCAL_DEBUG, "VAPID_PRIVATE_KEY": "", "VAPID_SUBJECT": ""}) == [
        "",
        "",
    ]


def test_debug_on_with_a_key_needs_a_subject() -> None:
    env = {
        **LOCAL_DEBUG,
        "VAPID_PRIVATE_KEY": generate_vapid_private_key(),
        "VAPID_SUBJECT": "",
    }
    _refused(env, "VAPID_SUBJECT")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


@pytest.mark.parametrize(
    "bad",
    [
        MARKER,
        # 42 characters, one short.
        MARKER + "A" * 34,
        # 31 bytes.
        "M" + _b64(b"\x01" * 31)[1:],
        # 33 bytes.
        "M" + _b64(b"\x01" * 33)[1:],
        # Zero is not a private key.
        _b64(b"\x00" * 32),
        # At or above the curve order is not a private key.
        _b64(b"\xff" * 32),
        # Standard base64 characters outside the urlsafe alphabet.
        "+/" * 21 + "A",
        # A PEM header line, built here so no file holds one.
        "-----BEGIN " + "EC PRIVATE " + "KEY-----",
    ],
)
def test_a_malformed_key_is_refused_in_any_mode(bad: str) -> None:
    for env in (LOCAL_DEBUG, PRODUCTION_LIKE):
        output = _refused(
            {
                **env,
                "VAPID_PRIVATE_KEY": bad,
                "VAPID_SUBJECT": "mailto:push@example.org",
            },
            "VAPID_PRIVATE_KEY",
        )
        assert bad not in output
        assert MARKER not in output


@pytest.mark.parametrize(
    "subject",
    [
        "mailto:push@example.org",
        "https://example.org",
        "https://example.org/contact",
    ],
)
def test_a_good_subject_loads(subject: str) -> None:
    env = {**PRODUCTION_LIKE, "VAPID_SUBJECT": subject}
    assert _values(env)[1] == subject


@pytest.mark.parametrize(
    "bad",
    [
        MARKER,
        f"mailto:{MARKER}",
        f"mailto:{MARKER}@",
        f"mailto:{MARKER}@localhost",
        f"mailto:{MARKER}@example.org?subject=x",
        f"http://{MARKER}.example.org",
        f"https://user@{MARKER}.example.org",
        f"https://{MARKER} .example.org",
        "https://",
        f"ftp://{MARKER}.example.org",
    ],
)
def test_a_malformed_subject_is_refused_in_any_mode(bad: str) -> None:
    for env in (LOCAL_DEBUG, PRODUCTION_LIKE):
        output = _refused(
            {
                **env,
                "VAPID_PRIVATE_KEY": generate_vapid_private_key(),
                "VAPID_SUBJECT": bad,
            },
            "VAPID_SUBJECT",
        )
        assert MARKER not in output


def test_the_push_host_allowlist_is_fixed_in_settings() -> None:
    from django.conf import settings

    assert settings.PUSH_SERVICE_HOST_SUFFIXES == (
        "fcm.googleapis.com",
        "updates.push.services.mozilla.com",
        "web.push.apple.com",
        "notify.windows.com",
    )


def test_the_test_run_has_a_generated_key() -> None:
    from django.conf import settings

    from config.test_runner import _TEST_OVERRIDES

    assert _TEST_OVERRIDES["VAPID_PRIVATE_KEY"] == settings.VAPID_PRIVATE_KEY
    assert _TEST_OVERRIDES["VAPID_SUBJECT"] == settings.VAPID_SUBJECT
    assert len(base64.urlsafe_b64decode(settings.VAPID_PRIVATE_KEY + "=")) == 32
