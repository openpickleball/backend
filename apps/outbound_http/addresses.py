"""Which IP addresses OPEN may send an outbound request to (#120).

Only globally routable unicast addresses are allowed. Python's
``is_global`` covers most of the special ranges, but a few need care:
site-local IPv6 (fec0::/10) and multicast count as global there, and an
IPv6 address can carry an IPv4 address inside it (IPv4-mapped,
IPv4-compatible, NAT64), so the embedded address is checked by the same
rule.
"""

from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network

type IPAddress = IPv4Address | IPv6Address

# Refused whatever is_global says.
_REFUSED_V6: tuple[IPv6Network, ...] = (
    # Site-local, deprecated but still routed by some stacks.
    IPv6Network("fec0::/10"),
    # Teredo tunnels: the embedded server and client are obfuscated.
    IPv6Network("2001::/32"),
    # NAT64 local-use prefix (RFC 8215): a private translator.
    IPv6Network("64:ff9b:1::/48"),
    # 6to4: tunnels to the embedded IPv4 address.
    IPv6Network("2002::/16"),
)

# Prefixes whose low 32 bits are an IPv4 address the packet reaches.
_EMBEDDED_V4: tuple[IPv6Network, ...] = (
    # IPv4-compatible, deprecated (includes :: and ::1).
    IPv6Network("::/96"),
    # NAT64 well-known prefix (RFC 6052).
    IPv6Network("64:ff9b::/96"),
)

# Ranges is_global already refuses; listed so a change in Python's tables
# cannot quietly allow them.
_REFUSED_V4: tuple[IPv4Network, ...] = (
    IPv4Network("0.0.0.0/8"),
    IPv4Network("10.0.0.0/8"),
    IPv4Network("100.64.0.0/10"),
    IPv4Network("127.0.0.0/8"),
    IPv4Network("169.254.0.0/16"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
    IPv4Network("198.18.0.0/15"),
    IPv4Network("240.0.0.0/4"),
)


def _embedded_ipv4(address: IPv6Address) -> IPv4Address | None:
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    for network in _EMBEDDED_V4:
        if address in network:
            return IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def is_allowed_address(address: IPAddress) -> bool:
    """Return True only for a globally routable unicast address."""
    if address.is_multicast or not address.is_global:
        return False
    if isinstance(address, IPv4Address):
        return not any(address in network for network in _REFUSED_V4)
    if address.scope_id is not None:
        return False
    if any(address in network for network in _REFUSED_V6):
        return False
    embedded = _embedded_ipv4(address)
    if embedded is not None:
        return is_allowed_address(embedded)
    return True
