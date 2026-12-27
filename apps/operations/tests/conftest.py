from collections.abc import Iterator

import pytest

from apps.operations.tests.registering import restored_registry


@pytest.fixture
def empty_registry() -> Iterator[None]:
    """No metric is registered but the test's own."""
    with restored_registry(empty=True):
        yield
