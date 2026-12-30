"""A made-up answer of Valkey to ``INFO``, for every test (#809)."""

from typing import Final

# Not in the answer that OPEN keeps.
HIDDEN: Final = "made-up-host-and-path"
VALKEY_INFO: Final[dict[str, object]] = {
    "redis_version": "7.2.4",
    "executable": f"/data/{HIDDEN}",
    "config_file": f"/etc/{HIDDEN}.conf",
    "tcp_port": 6379,
    "maxmemory_human": HIDDEN,
    "used_memory": 5_000_000,
    "maxmemory": 100_000_000,
    "connected_clients": 9,
    "maxclients": 10_000,
    "uptime_in_seconds": 86_400,
    "instantaneous_ops_per_sec": 12,
    "total_commands_processed": 900_000,
    "keyspace_hits": 80,
    "keyspace_misses": 20,
    "evicted_keys": 1,
    "expired_keys": 700,
}
