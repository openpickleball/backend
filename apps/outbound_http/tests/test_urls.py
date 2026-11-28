"""URL validation: syntax rules checked before any name is resolved."""

import ipaddress

import pytest
from django.test import override_settings

from apps.outbound_http.client import (
    DestinationRefused,
    RefusalReason,
    validate_url,
)

from .conftest import FakeDNS


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://example.com/hook", RefusalReason.SCHEME),
        ("ftp://example.com/hook", RefusalReason.SCHEME),
        ("//example.com/hook", RefusalReason.SCHEME),
        ("example.com/hook", RefusalReason.SCHEME),
        ("https://user:secret@example.com/hook", RefusalReason.CREDENTIALS),
        ("https://user@example.com/hook", RefusalReason.CREDENTIALS),
        ("https://:secret@example.com/hook", RefusalReason.CREDENTIALS),
        ("https://@example.com/hook", RefusalReason.CREDENTIALS),
        ("https://example.com:8443/hook", RefusalReason.PORT),
        ("https://example.com:80/hook", RefusalReason.PORT),
        ("https://example.com:0/hook", RefusalReason.PORT),
        ("https://example.com:99999/hook", RefusalReason.PORT),
        ("https://example.com:abc/hook", RefusalReason.PORT),
        ("https:///hook", RefusalReason.HOST),
        ("https://", RefusalReason.HOST),
        ("https://exa_mple.com/", RefusalReason.HOST),
        ("https://example..com/", RefusalReason.HOST),
        ("https://example.com./", RefusalReason.HOST),
        ("https://-example.com/", RefusalReason.HOST),
        ("https://%31%32%37.0.0.1/", RefusalReason.IP_LITERAL_FORM),
        ("https://" + "a" * 64 + ".com/", RefusalReason.HOST),
        ("https://" + "a." * 127 + "com/", RefusalReason.HOST),
        ("https://\u00e9x_ample.com/", RefusalReason.HOST),
        ("https://" + "\u00e9" * 70 + ".com/", RefusalReason.HOST),
        ("https://exa\tmple.com/", RefusalReason.SYNTAX),
        ("https://example.com/a b", RefusalReason.SYNTAX),
        ("https://example.com/\nx", RefusalReason.SYNTAX),
        ("https://example.com\\@evil.com/", RefusalReason.SYNTAX),
        # IP literals in unusual forms.
        ("https://2130706433/", RefusalReason.IP_LITERAL_FORM),
        ("https://0177.0.0.1/", RefusalReason.IP_LITERAL_FORM),
        ("https://0x7f.0.0.1/", RefusalReason.IP_LITERAL_FORM),
        ("https://0x7f000001/", RefusalReason.IP_LITERAL_FORM),
        ("https://127.1/", RefusalReason.IP_LITERAL_FORM),
        ("https://127.0.0.1./", RefusalReason.IP_LITERAL_FORM),
        ("https://010.0.0.1/", RefusalReason.IP_LITERAL_FORM),
        ("https://example.0x10/", RefusalReason.IP_LITERAL_FORM),
        ("https://example.123/", RefusalReason.IP_LITERAL_FORM),
        (
            "https://\uff11\uff12\uff17\uff0e\uff10\uff0e\uff10\uff0e\uff11/",
            RefusalReason.IP_LITERAL_FORM,
        ),
        ("https://127\u30020\u30020\u30021/", RefusalReason.IP_LITERAL_FORM),
        ("https://example.com/caf\u00e9", RefusalReason.SYNTAX),
        ("https://example.com:/", RefusalReason.PORT),
        ("https://[fe80::1%25eth0]/", RefusalReason.IP_LITERAL_FORM),
        ("https://[v1.fe]/", RefusalReason.IP_LITERAL_FORM),
        ("https://[8.8.8.8]/", RefusalReason.SYNTAX),
        ("https://[2606:4700::1/", RefusalReason.SYNTAX),
        # Canonical IP literals that the address rule refuses.
        ("https://127.0.0.1/", RefusalReason.ADDRESS),
        ("https://10.0.0.1/", RefusalReason.ADDRESS),
        ("https://169.254.169.254/latest/meta-data/", RefusalReason.ADDRESS),
        ("https://[::1]/", RefusalReason.ADDRESS),
        ("https://[::ffff:10.0.0.1]/", RefusalReason.ADDRESS),
        ("https://[::ffff:127.0.0.1]/", RefusalReason.ADDRESS),
        ("https://[fe80::1]/", RefusalReason.ADDRESS),
        ("https://[fd00::1]/", RefusalReason.ADDRESS),
    ],
)
def test_refused_urls(url: str, reason: RefusalReason, dns: FakeDNS) -> None:
    with pytest.raises(DestinationRefused) as caught:
        validate_url(url)
    assert caught.value.reason is reason
    assert dns.calls == []


def test_a_non_string_is_refused() -> None:
    with pytest.raises(DestinationRefused) as caught:
        validate_url(b"https://example.com/")  # type: ignore[arg-type]  # a caller's wrong type
    assert caught.value.reason is RefusalReason.SYNTAX


def test_valid_url_parts(dns: FakeDNS) -> None:
    destination = validate_url("HTTPS://Hooks.Example.COM/path/to?x=1&y=2#frag")
    assert destination.host == "hooks.example.com"
    assert destination.port == 443
    assert destination.target == "/path/to?x=1&y=2"
    assert destination.host_header == "hooks.example.com"
    assert destination.ip_literal is None
    assert dns.calls == []


def test_port_443_given_explicitly() -> None:
    destination = validate_url("https://example.com:443/")
    assert destination.port == 443
    assert destination.host_header == "example.com"


def test_empty_path_becomes_root() -> None:
    assert validate_url("https://example.com").target == "/"
    assert validate_url("https://example.com?a=b").target == "/?a=b"


def test_fragment_is_never_part_of_the_target() -> None:
    assert validate_url("https://example.com/a#secret").target == "/a"


@override_settings(OUTBOUND_HTTP_ALLOWED_PORTS=(8443,))
def test_allowed_port_from_settings() -> None:
    destination = validate_url("https://example.com:8443/hook")
    assert destination.port == 8443
    assert destination.host_header == "example.com:8443"


@override_settings(OUTBOUND_HTTP_ALLOWED_PORTS=(8443,))
def test_other_ports_stay_refused_when_one_is_allowed() -> None:
    with pytest.raises(DestinationRefused) as caught:
        validate_url("https://example.com:9443/hook")
    assert caught.value.reason is RefusalReason.PORT


def test_internationalized_host_is_idna_encoded() -> None:
    assert validate_url("https://bücher.example/").host == "xn--bcher-kva.example"


def test_full_width_letters_map_to_ascii() -> None:
    assert validate_url("https://\uff45xample.com/").host == "example.com"


def test_public_ipv4_literal() -> None:
    destination = validate_url("https://8.8.8.8/")
    assert destination.ip_literal == ipaddress.IPv4Address("8.8.8.8")
    assert destination.host == "8.8.8.8"
    assert destination.host_header == "8.8.8.8"


def test_public_ipv6_literal() -> None:
    destination = validate_url("https://[2606:4700:4700::1111]:443/")
    assert destination.ip_literal == ipaddress.IPv6Address("2606:4700:4700::1111")
    assert destination.host == "2606:4700:4700::1111"
    assert destination.host_header == "[2606:4700:4700::1111]"


def test_refusal_message_holds_only_the_reason() -> None:
    url = "http://user:hunter2@example.com/secret-path?token=abc"
    with pytest.raises(DestinationRefused) as caught:
        validate_url(url)
    message = str(caught.value)
    assert message == "Outbound request refused: scheme."
    for part in ("hunter2", "example.com", "secret-path", "token", "abc"):
        assert part not in message
