"""Which IP addresses OPEN may send an outbound request to (#120).

Only globally routable unicast addresses are allowed. An IPv4 address
must be ``is_global``, not multicast, and outside the listed private and
reserved ranges. IPv6 is an allowlist: an address is allowed only when
it is in 2000::/3 (global unicast) and passes the same checks, or when it
is in the NAT64 well-known prefix 64:ff9b::/96 and the IPv4 address
inside it is allowed. Every other IPv6 form, IPv4-mapped,
IPv4-compatible, and IPv4-translated addresses included, is refused.

``is_sandbox_receiver_address`` is another rule, for the partner's own
machine in a sandbox only (#88, ADR 0138).
"""

from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network

type IPAddress = IPv4Address | IPv6Address

# IPv6 global unicast (RFC 4291). Nothing outside it is allowed, except
# the NAT64 prefix below.
_GLOBAL_UNICAST_V6 = IPv6Network("2000::/3")

# NAT64 well-known prefix (RFC 6052): the low 32 bits are the IPv4
# address the translator reaches.
_NAT64_V6 = IPv6Network("64:ff9b::/96")

# Inside 2000::/3 but refused whatever is_global says.
_REFUSED_V6: tuple[IPv6Network, ...] = (
    # Teredo tunnels: the embedded server and client are obfuscated.
    IPv6Network("2001::/32"),
    # 6to4: tunnels to the embedded IPv4 address.
    IPv6Network("2002::/16"),
)

# Ranges is_global already refuses (except the 6to4 relay range, which
# Python counts as global); listed so a change in Python's tables cannot
# quietly allow them.
_REFUSED_V4: tuple[IPv4Network, ...] = (
    IPv4Network("0.0.0.0/8"),
    IPv4Network("10.0.0.0/8"),
    IPv4Network("100.64.0.0/10"),
    IPv4Network("127.0.0.0/8"),
    IPv4Network("169.254.0.0/16"),
    IPv4Network("172.16.0.0/12"),
    # Deprecated 6to4 relay anycast (RFC 7526), refused like 6to4 itself.
    IPv4Network("192.88.99.0/24"),
    IPv4Network("192.168.0.0/16"),
    IPv4Network("198.18.0.0/15"),
    IPv4Network("240.0.0.0/4"),
)


def _is_allowed_ipv4(address: IPv4Address) -> bool:
    if address.is_multicast or not address.is_global:
        return False
    return not any(address in network for network in _REFUSED_V4)


def is_allowed_address(address: IPAddress) -> bool:
    """Return True only for a globally routable unicast address."""
    if isinstance(address, IPv4Address):
        return _is_allowed_ipv4(address)
    if address.scope_id is not None:
        return False
    if address in _NAT64_V6:
        return _is_allowed_ipv4(IPv4Address(int(address) & 0xFFFFFFFF))
    if address not in _GLOBAL_UNICAST_V6:
        return False
    if address.is_multicast or not address.is_global:
        return False
    return not any(address in network for network in _REFUSED_V6)


# Where Docker puts the machine it runs on. An allowlist (RFC 1918): never
# loopback, link-local, a metadata service, or IPv6, whose private range
# (fd00::/8) also holds a cloud metadata address.
_SANDBOX_RECEIVER_V4: tuple[IPv4Network, ...] = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)


def is_sandbox_receiver_address(address: IPAddress) -> bool:
    """Return True only for a private (RFC 1918) IPv4 address. Use it for
    the sandbox receiver's host alone, never for another destination."""
    return isinstance(address, IPv4Address) and any(
        address in network for network in _SANDBOX_RECEIVER_V4
    )
