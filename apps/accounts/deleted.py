"""What a deletion leaves on a kept Account and Player, and how to tell
(#116, #659, ADR 0048, ADR 0139).

This module imports nothing first-party. ``apps.accounts.deletion`` uses
it and re-exports its names, and reaches ``apps.matches.schemas`` through
the data export, so the schemas read the names from here instead.
"""

from django.db.models import Q

# A Player kept in the Ledger stores this name, and match responses show a
# deleted player as it (ADR 0139). They choose it from the Account, never
# from the stored name.
DELETED_PLAYER_NAME = "Deleted player"
# A kept Account's email: RFC 2606's reserved .invalid domain, so no mail
# is ever sent to it and nobody can verify it at sign-up.
DELETED_EMAIL_DOMAIN = "deleted.invalid"
DELETED_EMAIL_PREFIX = "deleted-"


def is_deleted_email(email: str) -> bool:
    """Whether ``email`` is a placeholder a deletion left on a kept row."""
    return email.startswith(DELETED_EMAIL_PREFIX) and email.endswith(
        f"@{DELETED_EMAIL_DOMAIN}"
    )


def is_deleted_account() -> Q:
    """The kept rows of deleted Accounts, for a query on Accounts: inactive,
    with an address for which ``is_deleted_email`` is true."""
    return Q(
        is_active=False,
        email__startswith=DELETED_EMAIL_PREFIX,
        email__endswith=f"@{DELETED_EMAIL_DOMAIN}",
    )
