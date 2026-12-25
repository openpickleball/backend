"""The operations that skip the agreements hold (#237, ADR 0082).

One list for every test that checks them, so they cannot drift. A new
one is a visible change here and needs a decision in an ADR.
"""

UNHELD_OPERATIONS = frozenset(
    {
        "get_current_account",
        "delete_current_account",
        "request_data_export",
        "download_data_export",
        "get_agreements",
        "accept_agreements",
    }
)
