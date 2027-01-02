"""An in-memory stand-in for the counters' Valkey (#807).

It knows only the commands that ``config.counters`` sends, and answers them
as redis-py does with ``decode_responses``. ``written`` lists each write as
text, for the privacy test of the Operations dashboard.
"""

from typing import Any, Self

from config import counters

_WRITES = ("HINCRBY", "HSET", "HSETNX", "HDEL", "EXPIRE", "EXPIREAT")


def wait_for_the_helper() -> None:
    """Wait until the helper thread of the counters has ended, if there is one.

    The made-up clock moves on at once, but a thread needs time to end. The
    thread comes from the writer: ``threading.enumerate()`` stops listing a
    thread a moment before it ends (#936).
    """
    writer = counters._writer
    if writer is None or writer.thread is None:
        return
    writer.thread.join(5)
    assert not writer.thread.is_alive(), "The helper thread has not ended."


class CounterStore:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.expires: dict[str, int] = {}
        self.written: list[str] = []
        self.calls = 0
        # Raised by the next calls, when set.
        self.error: Exception | None = None
        # How many of the next calls are done, but lose their reply.
        self.lost_replies = 0

    def pipeline(self, transaction: bool = True) -> "_Pipeline":
        return _Pipeline(self)

    def close(self) -> None:
        pass

    def refusals(self) -> dict[str, int]:
        """What ``config.security_counts`` wrote, over every hour (#816)."""
        found: dict[str, int] = {}
        for key, fields in self.hashes.items():
            if key.startswith("open-counters:security:"):
                for name, count in fields.items():
                    found[name] = found.get(name, 0) + int(count)
        return found

    def run(self, command: tuple[Any, ...]) -> Any:
        name, key, *rest = command
        if name in _WRITES:
            self.written.append(" ".join(str(part) for part in (key, *rest)))
        found = self.hashes.get(key, {})
        match name:
            case "HGETALL":
                return dict(found)
            case "HGET":
                return found.get(rest[0])
            case "HSET":
                new = rest[0] not in found
                self.hashes.setdefault(key, {})[rest[0]] = str(rest[1])
                return int(new)
            case "HSETNX":
                if rest[0] in found:
                    return 0
                self.hashes.setdefault(key, {})[rest[0]] = str(rest[1])
                return 1
            case "HINCRBY":
                value = int(found.get(rest[0], 0)) + int(rest[1])
                self.hashes.setdefault(key, {})[rest[0]] = str(value)
                return value
            case "HDEL":
                removed = found.pop(rest[0], None) is not None
                if not found:
                    self.hashes.pop(key, None)
                return int(removed)
            # Seconds from now, or a time.
            case "EXPIRE" | "EXPIREAT":
                if key in self.hashes:
                    self.expires[key] = int(rest[0])
                return int(key in self.hashes)
        raise AssertionError(f"The counter store does not know {name}.")


class _Pipeline:
    def __init__(self, store: CounterStore) -> None:
        self._store = store
        self._commands: list[tuple[Any, ...]] = []

    def execute_command(self, *command: Any) -> Self:
        self._commands.append(command)
        return self

    def execute(self) -> list[Any]:
        self._store.calls += 1
        if self._store.error is not None:
            raise self._store.error
        replies = [self._store.run(command) for command in self._commands]
        if self._store.lost_replies:
            self._store.lost_replies -= 1
            raise TimeoutError
        return replies
