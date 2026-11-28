"""URL defects: huge ports, bad percent escapes, and the target in repr."""

import pytest

from apps.outbound_http.client import (
    DestinationRefused,
    RefusalReason,
    validate_url,
)


@pytest.mark.parametrize(
    "port", ["1" * 5000, "1" * 4301, "123456", "000443", "0000000000443"]
)
def test_a_port_longer_than_five_digits_is_refused(port: str) -> None:
    with pytest.raises(DestinationRefused) as caught:
        validate_url(f"https://example.com:{port}/hook")
    assert caught.value.reason is RefusalReason.PORT


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/%7euser/%zz",
        "https://example.com/a%",
        "https://example.com/a%7",
        "https://example.com/a%g0",
        "https://example.com/a?x=%",
        "https://example.com/a?x=%2",
        "https://example.com/a?x=%zz",
    ],
)
def test_a_bad_percent_escape_is_refused(url: str) -> None:
    with pytest.raises(DestinationRefused) as caught:
        validate_url(url)
    assert caught.value.reason is RefusalReason.SYNTAX


def test_good_percent_escapes_pass() -> None:
    destination = validate_url("https://example.com/%7Euser/%2f?q=%41%62")
    assert destination.target == "/%7Euser/%2f?q=%41%62"


def test_the_repr_leaves_out_the_target() -> None:
    destination = validate_url(
        "https://hooks.example.com/deliver/s3cr3t-path?token=t0ken-value"
    )
    text = repr(destination)
    assert "s3cr3t-path" not in text
    assert "t0ken-value" not in text
    assert "hooks.example.com" in text
