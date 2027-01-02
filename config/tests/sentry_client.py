"""A real Sentry client with OPEN's options, and a transport that keeps every
envelope in memory (#65), so nothing leaves the process.

Tests use it through the ``sentry_on`` fixture of the root ``conftest.py``.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, ClassVar

import pytest
import sentry_sdk
from sentry_sdk.envelope import Envelope
from sentry_sdk.scope import Scope, ScopeType, use_isolation_scope, use_scope
from sentry_sdk.transport import Transport

from config import sentry as open_sentry

DSN = "https://publickey7q@sentry.example.invalid/42"


class Captured(Transport):
    envelopes: ClassVar[list[Envelope]] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        # As the real transport does.
        open_sentry.scrub_envelope_headers(envelope)
        self.envelopes.append(envelope)


def items(kind: str) -> list[dict[str, Any]]:
    """The payload of every item of one ``kind``, such as ``event``."""
    found = []
    for envelope in Captured.envelopes:
        for item in envelope.items:
            if item.type == kind and item.payload.json is not None:
                found.append(item.payload.json)
    return found


def everything_sent() -> str:
    return "\n".join(
        envelope.serialize().decode("utf-8", "replace")
        for envelope in Captured.envelopes
    )


@contextmanager
def captured_sentry(
    monkeypatch: pytest.MonkeyPatch, *, enable_logs: bool = True
) -> Iterator[None]:
    """Start Sentry with OPEN's init_sentry() and an in-memory transport.

    It has scopes of its own. The worker's scopes can hold what an earlier test
    left, and sentry_sdk.isolation_scope() copies it: a breadcrumb, or a
    request that is gone once Python frees it.
    """
    real_init = sentry_sdk.init
    Captured.envelopes = []

    def init(**options: Any) -> None:
        real_init(**{**options, "transport": Captured})

    monkeypatch.setattr(sentry_sdk, "init", init)
    with (
        use_isolation_scope(Scope(ty=ScopeType.ISOLATION)),
        use_scope(Scope(ty=ScopeType.CURRENT)),
    ):
        open_sentry.init_sentry(
            dsn=DSN,
            environment="test",
            release=None,
            traces_sample_rate=1.0,
            enable_logs=enable_logs,
        )
        yield
        client = sentry_sdk.get_client()
        client.flush()
        client.close()
        sentry_sdk.get_global_scope().set_client(None)
