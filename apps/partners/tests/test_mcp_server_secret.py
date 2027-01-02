"""The MCP server's secret: made, replaced with an overlap, and revoked
(issue #945, ADR 0189). Made-up data only.
"""

import hashlib
from datetime import datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.partners.models import McpServerSecret
from apps.partners.tests.exchange_flow import player_token
from apps.partners.token_exchange import (
    exchange,
    find_api_token,
    live_secret,
    revoke_secrets,
    rotate_secret,
)

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, datetime]:
    at = {"now": timezone.now()}
    monkeypatch.setattr(timezone, "now", lambda: at["now"])
    return at


def _api_token(raw_secret: str) -> str:
    secret = live_secret(raw_secret)
    assert secret is not None
    return exchange(player_token()[0], secret, lambda account_id: None).access_token


def test_only_the_hash_is_stored() -> None:
    raw = rotate_secret().raw

    row = McpServerSecret.objects.get()
    assert row.secret_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert len(raw) == 43
    assert live_secret(raw) == row


@pytest.mark.parametrize("raw", ["", "made-up", "\x00", "\udce9"])
def test_an_unknown_secret_is_not_live(raw: str) -> None:
    rotate_secret()
    assert live_secret(raw) is None


def test_the_secret_before_works_for_one_more_hour(
    clock: dict[str, datetime],
) -> None:
    old = rotate_secret().raw
    new = rotate_secret().raw

    api_token = _api_token(old)
    clock["now"] += HOUR - timedelta(seconds=1)
    assert live_secret(old) is not None
    clock["now"] += timedelta(seconds=1)
    assert live_secret(old) is None
    assert live_secret(new) is not None
    assert find_api_token(api_token) is None


def test_an_api_token_ends_with_the_overlap(clock: dict[str, datetime]) -> None:
    old = rotate_secret().raw
    rotate_secret()
    clock["now"] += HOUR - timedelta(seconds=10)
    api_token = _api_token(old)
    assert find_api_token(api_token) is not None

    clock["now"] += timedelta(seconds=10)

    assert find_api_token(api_token) is None


def test_no_overlap_ends_the_secret_before_at_once() -> None:
    old = rotate_secret().raw
    api_token = _api_token(old)

    new = rotate_secret(overlap=False).raw

    assert live_secret(old) is None
    assert find_api_token(api_token) is None
    assert live_secret(new) is not None


def test_a_second_rotation_ends_the_oldest_at_once() -> None:
    first, second, third = rotate_secret().raw, rotate_secret().raw, rotate_secret().raw

    assert live_secret(first) is None
    assert live_secret(second) is not None
    assert live_secret(third) is not None


def test_a_secret_that_ended_keeps_its_time(clock: dict[str, datetime]) -> None:
    rotate_secret()
    rotate_secret()
    clock["now"] += 2 * HOUR
    ended = McpServerSecret.objects.order_by("pk")[0].ends_at

    rotate_secret()
    revoke_secrets()

    assert McpServerSecret.objects.order_by("pk")[0].ends_at == ended


def test_a_revocation_ends_every_secret_and_api_token() -> None:
    old, new = rotate_secret().raw, rotate_secret().raw
    api_tokens = [_api_token(old), _api_token(new)]

    assert revoke_secrets() == 2

    assert live_secret(old) is None
    assert live_secret(new) is None
    assert [find_api_token(token) for token in api_tokens] == [None, None]
    assert revoke_secrets() == 0


def test_a_new_secret_after_a_revocation_brings_nothing_back() -> None:
    api_token = _api_token(rotate_secret().raw)
    revoke_secrets()

    assert live_secret(rotate_secret().raw) is not None

    assert find_api_token(api_token) is None


def test_each_change_records_one_audit_event(clock: dict[str, datetime]) -> None:
    raw = [rotate_secret().raw, rotate_secret().raw]
    revoke_secrets()
    revoke_secrets()

    events = list(AuditEvent.objects.order_by("pk"))
    assert [(event.action, event.after) for event in events] == [
        ("mcp_secret.rotate", {"older_ends_at": None}),
        (
            "mcp_secret.rotate",
            {
                "older_ends_at": (clock["now"] + HOUR)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            },
        ),
        ("mcp_secret.revoke", {"ended": 2}),
    ]
    stored = str(list(AuditEvent.objects.values("action", "before", "after", "reason")))
    for one in raw:
        assert one not in stored
        assert hashlib.sha256(one.encode()).hexdigest() not in stored


# The command


def _run(*args: str) -> str:
    out = StringIO()
    call_command("mcp_server_secret", *args, stdout=out)
    return out.getvalue()


def test_the_command_prints_the_new_secret_once() -> None:
    lines = _run("rotate").splitlines()

    [raw] = [line for line in lines if len(line) == 43 and " " not in line]
    assert live_secret(raw) is not None
    assert raw not in _run("status")
    assert McpServerSecret.objects.get().secret_hash not in _run("status")


def test_the_command_rotates_with_and_without_an_overlap() -> None:
    first = rotate_secret().raw
    _run("rotate")
    assert live_secret(first) is not None
    _run("rotate", "--no-overlap")
    assert live_secret(first) is None
    assert McpServerSecret.objects.filter(ends_at__isnull=True).count() == 1


def test_a_second_rotation_says_that_an_older_secret_ended(
    clock: dict[str, datetime],
) -> None:
    """The MCP server may still be using it."""
    ended = "An older secret that still worked has ended now"
    assert ended not in _run("rotate")
    assert ended not in _run("rotate")
    assert ended in _run("rotate")

    clock["now"] += HOUR
    assert ended not in _run("rotate")
    # Every other one ends then, and the command says so already.
    assert "No other secret works." in _run("rotate", "--no-overlap")


def test_the_result_of_a_rotation_hides_the_secret() -> None:
    rotated = rotate_secret()

    assert rotated.raw not in repr(rotated)


def test_the_command_revokes() -> None:
    raw = rotate_secret().raw

    assert "1" in _run("revoke")

    assert live_secret(raw) is None
    assert "No secret works" in _run("status")
    assert "No secret works" in _run("revoke")


def test_status_tells_times_only(clock: dict[str, datetime]) -> None:
    rotate_secret()
    rotate_secret()

    text = _run("status")

    assert "Current" in text
    assert "ends" in text


@pytest.mark.parametrize("args", [(), ("made-up",), ("revoke", "--no-overlap")])
def test_the_command_refuses_anything_else(args: Any) -> None:
    with pytest.raises(CommandError):
        _run(*args)
    assert not McpServerSecret.objects.exists()
