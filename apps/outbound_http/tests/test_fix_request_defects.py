"""Request defects: bodiless responses, client-owned and unsafe headers,
and response header case."""

import pytest
from django.test import override_settings
from urllib3 import HTTPHeaderDict

from apps.outbound_http.client import request

from .conftest import FakeDNS, FakePoolFactory, FakeResponse, addrinfo

HOOK = "https://hooks.example.com/deliver/s3cr3t-path?token=t0ken-value"


@pytest.fixture(autouse=True)
def public_answer(dns: FakeDNS) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")


@override_settings(OUTBOUND_HTTP_MAX_RESPONSE_BYTES=10)
@pytest.mark.parametrize(
    ("method", "status"),
    [("HEAD", 200), ("GET", 204), ("GET", 304), ("GET", 103), ("POST", 100)],
)
def test_a_bodiless_response_is_not_measured_or_read(
    method: str, status: int, pool: FakePoolFactory
) -> None:
    pool.response = FakeResponse(
        status=status, headers={"content-length": "999999"}, body=b"never read"
    )
    response = request(method, HOOK)
    assert response.status == status
    assert response.body == b""
    assert pool.response._offset == 0
    assert pool.closed == 1


@pytest.mark.parametrize(
    "name",
    [
        "Accept-Encoding",
        "accept-encoding",
        "Content-Length",
        "content-length",
        "Transfer-Encoding",
        "TRANSFER-ENCODING",
        "Connection",
        "connection",
        "Host",
        "hOsT",
    ],
)
def test_client_owned_headers_are_refused_in_any_case(
    name: str, pool: FakePoolFactory
) -> None:
    with pytest.raises(ValueError, match="set by the outbound client") as caught:
        request("GET", HOOK, headers={name: "gzip"})
    assert "gzip" not in str(caught.value)
    assert pool.created == []


SIGNING_SECRET = "whsec-made-up-0123"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("X-Sig", f"{SIGNING_SECRET}\r\nX-Injected: 1"),
        ("X-Sig", f"{SIGNING_SECRET}\nX"),
        ("X-Sig", f"{SIGNING_SECRET}\rX"),
        ("X-Sig", f"{SIGNING_SECRET}\x00"),
        ("X-Sig", f"{SIGNING_SECRET}€"),
        ("X-Sig", f"{SIGNING_SECRET}\x7f"),
        ("X-Sig", f"{SIGNING_SECRET}\x01"),
        (f"X-{SIGNING_SECRET}\r\n", "v"),
        (f"X {SIGNING_SECRET}", "v"),
        (f"X:{SIGNING_SECRET}", "v"),
        (f"X-{SIGNING_SECRET}€", "v"),
        ("", "v"),
    ],
)
def test_unsafe_header_names_and_values_are_refused_without_echoing(
    name: str, value: str, pool: FakePoolFactory
) -> None:
    with pytest.raises(ValueError, match="header name or value") as caught:
        request("POST", HOOK, headers={name: value}, body=b"{}")
    error = caught.value
    assert type(error) is ValueError
    assert SIGNING_SECRET not in str(error)
    assert SIGNING_SECRET not in repr(error.args)
    assert error.__cause__ is None
    assert error.__context__ is None
    assert pool.created == []


def test_safe_header_values_pass(pool: FakePoolFactory) -> None:
    request(
        "POST",
        HOOK,
        headers={"X-Sig": "t=1, v1=abc\tdef ~!#$%&'*+-.^_`|", "X_Under.Score": ""},
        body=b"{}",
    )
    sent = pool.calls[0].headers
    assert sent["X-Sig"] == "t=1, v1=abc\tdef ~!#$%&'*+-.^_`|"
    assert sent["X_Under.Score"] == ""


def test_response_headers_are_looked_up_without_regard_to_case(
    pool: FakePoolFactory,
) -> None:
    raw = HTTPHeaderDict()
    raw.add("Location", "https://example.org/next")
    raw.add("X-Multi", "a")
    raw.add("x-multi", "b")
    pool.response = FakeResponse(status=302, headers=raw)

    headers = request("GET", HOOK).headers

    assert headers["location"] == "https://example.org/next"
    assert headers["Location"] == "https://example.org/next"
    assert headers.get("LOCATION") == "https://example.org/next"
    assert "LoCaTiOn" in headers
    assert headers["x-multi"] == "a, b"
    assert sorted(headers) == ["location", "x-multi"]
    assert len(headers) == 2
    with pytest.raises(TypeError):
        headers["location"] = "changed"  # type: ignore[index]  # read-only on purpose
