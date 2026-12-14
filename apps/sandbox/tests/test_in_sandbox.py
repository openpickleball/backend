"""Whether this deployment is a sandbox (#74, ADR 0114; #88, ADR 0138)."""

import pytest
from django.test import override_settings

from apps.sandbox.checks import in_sandbox


@pytest.mark.parametrize("sandbox", [True, False])
@pytest.mark.parametrize("debug", [True, False])
def test_it_needs_both_settings_and_reads_them_at_each_call(
    sandbox: bool, debug: bool
) -> None:
    with override_settings(OPEN_SANDBOX=sandbox, DEBUG=debug):
        assert in_sandbox() is (sandbox and debug)
    with override_settings(OPEN_SANDBOX=False, DEBUG=False):
        assert in_sandbox() is False
