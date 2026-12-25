"""Sentry never receives the VAPID key or a push subscription's keys (ADR 0075).

The key is generated here, never committed.
"""

import json
from typing import Any, cast

from sentry_sdk.types import Event

from config import sentry as open_sentry
from config.test_runner import generate_vapid_private_key

# Made-up stand-ins: a JWT-shaped token and push subscription key text.
JWT = "eyJ0eXAiOiJKV1QifQ.eyJhdWQiOiJodHRwcyJ9.c2lnbmF0dXJlLW1hZGUtdXA"
P256DH = "BMadeUpReceiverKeyForTestsOnlyNotARealPointAAAAAAAAAAAAAAAAAAAA"
AUTH = "MadeUpAuthSecret16"
ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-device-token"


def test_the_vapid_key_setting_is_filtered_by_name() -> None:
    key = generate_vapid_private_key()
    event = {
        "extra": {
            "VAPID_PRIVATE_KEY": key,
            "vapid_private_key": key,
            "settings": {"VAPID_PRIVATE_KEY": key},
        },
        "message": f"VAPID_PRIVATE_KEY={key}",
    }

    scrubbed = cast(dict[str, Any], open_sentry.before_send(cast(Event, event), {}))

    assert key not in json.dumps(scrubbed)


def test_a_subscriptions_keys_and_endpoint_are_filtered_by_name() -> None:
    event = {
        "extra": {
            "p256dh": P256DH,
            "auth": AUTH,
            "keys": {"p256dh": P256DH},
            "endpoint": ENDPOINT,
        },
    }

    scrubbed = cast(dict[str, Any], open_sentry.before_send(cast(Event, event), {}))

    dumped = json.dumps(scrubbed)
    assert P256DH not in dumped
    assert AUTH not in dumped
    assert ENDPOINT not in dumped


def test_a_vapid_authorization_value_is_filtered_in_text() -> None:
    text = f"Authorization: vapid t={JWT}, k=BPublicKey"

    scrubbed = open_sentry.scrub_text(text)

    assert JWT not in scrubbed
