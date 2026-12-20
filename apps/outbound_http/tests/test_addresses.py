"""The address rule: only globally routable unicast addresses are allowed."""

import ipaddress

import pytest

from apps.outbound_http.addresses import is_allowed_address

REFUSED = [
    # IPv4
    "0.0.0.0",  # noqa: S104 - an address to refuse, nothing binds it
    "0.1.2.3",
    "10.0.0.1",
    "100.64.0.1",
    "100.127.255.254",
    "127.0.0.1",
    "127.1.2.3",
    "169.254.169.254",
    "169.254.0.1",
    "172.16.0.1",
    "172.31.255.255",
    "192.0.0.1",
    "192.0.2.10",
    "192.168.1.1",
    "198.18.0.1",
    "198.51.100.1",
    "203.0.113.1",
    "224.0.0.1",
    "239.255.255.250",
    "240.0.0.1",
    "255.255.255.255",
    # IPv6
    "::",
    "::1",
    "fe80::1",
    "febf::1",
    "fec0::1",
    "fc00::1",
    "fd12:3456::1",
    "ff02::1",
    "ff0e::1",
    "2001:db8::1",
    "100::1",
    # IPv4-mapped forms of refused IPv4 addresses
    "::ffff:10.0.0.1",
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "::ffff:100.64.0.1",
    # IPv4-compatible forms
    "::10.0.0.1",
    "::127.0.0.1",
    # NAT64, well-known prefix, embedding a refused address
    "64:ff9b::a00:1",
    "64:ff9b::7f00:1",
    "64:ff9b::a9fe:a9fe",
    # NAT64 local-use prefix, refused outright
    "64:ff9b:1::808:808",
    # 6to4, embedding a refused and a public address
    "2002:a00:1::1",
    "2002:808:808::1",
    # Teredo, refused outright
    "2001::1",
    "2001:0:4136:e378:8000:63bf:3fff:fdd2",
    # IPv4-translated (::ffff:0:0:0/96), embedding 127.0.0.1, 10.0.0.1,
    # and a public address: refused outright.
    "::ffff:0:7f00:1",
    "::ffff:0:a00:1",
    "::ffff:0:808:808",
    # Every IPv4-mapped and IPv4-compatible form, public or not.
    "::ffff:8.8.8.8",
    "::8.8.8.8",
    # Outside 2000::/3 global unicast.
    "5f00::1",
    "4000::1",
    "8000::1",
    "e000::1",
    "1::1",
]

ALLOWED = [
    "8.8.8.8",
    "1.1.1.1",
    "93.184.215.14",
    "2606:4700:4700::1111",
    "2a00:1450:4001:81c::200e",
    "64:ff9b::808:808",
]


@pytest.mark.parametrize("address", REFUSED)
def test_refused_addresses(address: str) -> None:
    assert is_allowed_address(ipaddress.ip_address(address)) is False


@pytest.mark.parametrize("address", ALLOWED)
def test_allowed_addresses(address: str) -> None:
    assert is_allowed_address(ipaddress.ip_address(address)) is True


def test_an_address_with_a_zone_is_refused() -> None:
    assert is_allowed_address(ipaddress.IPv6Address("2606:4700::1%eth0")) is False
