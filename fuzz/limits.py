"""What one input may cost, and running a target on one input."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from fuzz.targets import Reader

INPUT_SECONDS: Final = 10
INPUT_MEGABYTES: Final = 2048


def run_input[T](
    build: Callable[["Reader"], T],
    check: Callable[[T], None],
    reader: "Reader",
    seconds: float = INPUT_SECONDS,
) -> None:
    """Build a value from ``reader`` and check it."""
    check(build(reader))
