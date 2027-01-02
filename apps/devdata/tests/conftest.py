"""The seed command also makes an operations history. Here it is a short one."""

from collections.abc import Iterator

import pytest

from apps.operations.tests.history import few_metrics


@pytest.fixture(autouse=True)
def _short_operations_history(request: pytest.FixtureRequest) -> Iterator[None]:
    """One metric of each kind, unless the test asks for the whole registry
    with ``operations_history``. The tables are emptied after both."""
    if request.node.get_closest_marker("operations_history"):
        yield
        return
    request.node.add_marker("operations_history")
    with few_metrics():
        yield
