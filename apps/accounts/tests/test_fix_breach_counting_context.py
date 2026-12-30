"""An error raised while a breached password check is counted never carries
the check's own error, whose text can hold a part of the hash (#820)."""

from typing import Any
from urllib.error import URLError

import pytest

from apps.accounts.breached import is_breached
from apps.accounts.tests.breach import FakeBreachService
from config import counters


def test_an_error_while_counting_does_not_carry_the_checks_error(
    breach_service: FakeBreachService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write(*args: Any, **kwargs: Any) -> None:
        # What gunicorn raises in a request that takes too long.
        raise SystemExit

    monkeypatch.setattr(counters, "write", write)
    breach_service.error = URLError("https://made-up.example.org/ABCDE")

    with pytest.raises(SystemExit) as raised:
        is_breached("made-up-Quillfeather-Passw0rd")

    assert raised.value.__context__ is None
