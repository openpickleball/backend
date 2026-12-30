"""The fixed names that the request counters may store (#808, ADR 0165, OD2).

They are listed in code, because every process loads the metrics and most of
them must not load the API for it.
"""

import re
import subprocess
import sys

from config import request_labels
from config.api import api
from config.error_codes import API_ERROR_CODES, FIELD_ERROR_CODES, TOKEN_ERROR_CODES
from config.security_counts import OTHER, REASONS, Kind

# apps.operations.registry's LABEL_PATTERN and LABEL_MAX_LENGTH.
LABEL = re.compile(r"[A-Za-z0-9_.-]{1,100}")
HEALTH_CHECKS = {"health_live", "health_ready"}


def _operation_ids() -> set[str]:
    return {
        str(operation.operation_id)
        for router in api._get_bound_routers()
        for view in router.path_operations.values()
        for operation in view.operations
        if operation.include_in_schema
    }


def _check(listed: tuple[str, ...], real: set[str], name: str) -> None:
    missing = sorted(real - set(listed))
    gone = sorted(set(listed) - real)
    assert not missing, f"Add to {name} in config/request_labels.py: {missing}"
    assert not gone, f"Remove from {name} in config/request_labels.py: {gone}"
    assert list(listed) == sorted(set(listed)), f"Sort {name}, with no name twice."
    assert all(LABEL.fullmatch(one) for one in listed)
    assert request_labels.OTHER not in listed


def test_od2_every_operation_id_is_listed() -> None:
    _check(
        request_labels.OPERATION_IDS,
        _operation_ids() - HEALTH_CHECKS,
        "OPERATION_IDS",
    )


def test_od2_every_error_code_a_partner_can_get_is_listed() -> None:
    codes = {entry.code for entry in API_ERROR_CODES}
    refusals = request_labels.TOKEN_REFUSALS
    _check(tuple(sorted(refusals)), codes & refusals, "TOKEN_REFUSALS")
    _check(request_labels.PARTNER_CODES, codes - refusals, "PARTNER_CODES")
    _check(
        request_labels.PARTNER_FIELD_CODES,
        {entry.code for entry in FIELD_ERROR_CODES},
        "PARTNER_FIELD_CODES",
    )


def test_od26_a_token_error_is_a_label_or_on_the_security_tab() -> None:
    """Never both: superusers alone see how often OPEN refused a token (#816).
    An error of OAuth is left out on purpose, and goes in ``REASONS``."""
    labels = set(request_labels.PARTNER_CODES)
    refused = set(REASONS[Kind.PARTNER_TOKENS]) - {OTHER}

    assert not labels & refused
    assert {entry.code for entry in TOKEN_ERROR_CODES} <= labels | refused
    # The two codes of the API that refuse a token.
    assert {"insufficient_scope", "unauthorized"} == request_labels.TOKEN_REFUSALS


def test_the_names_load_nothing_else() -> None:
    code = (
        "import sys, config; before = set(sys.modules); import config.request_labels;"
        "print(sorted(set(sys.modules) - before))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "['config.request_labels']"
