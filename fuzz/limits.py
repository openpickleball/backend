"""What one input may cost, and running a target on one input.

libFuzzer has a time limit of its own, but it looks at the clock only
every few seconds, so an input a little over the limit can end between two
looks and pass. So each input is timed here. libFuzzer's limit is only for
an input that never ends.
"""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from fuzz.targets import Reader

# CPU time, so that a busy machine does not fail an input for waiting. The
# parsers do nothing but compute.
INPUT_SECONDS: Final = 10
# Wall time, for libFuzzer. Far enough over the limit above that an input
# which ends is judged by it, even while other targets share the processor.
STUCK_SECONDS: Final = 30
INPUT_MEGABYTES: Final = 2048


class SlowInput(AssertionError):
    """An input took more than its time limit."""


def run_input[T](
    build: Callable[["Reader"], T],
    check: Callable[[T], None],
    reader: "Reader",
    seconds: float = INPUT_SECONDS,
) -> None:
    """Build a value from ``reader`` and check it. Raises ``SlowInput``
    when that takes over ``seconds`` of CPU time."""
    started = time.process_time()
    check(build(reader))
    used = time.process_time() - started
    if used > seconds:
        raise SlowInput(
            f"The input took too long: {used:.1f} seconds, over the {seconds} allowed."
        )
