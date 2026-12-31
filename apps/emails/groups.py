"""Which group an email counts in (#811, ADR 0165, OD32).

The Operations dashboard shows how many emails of each group went out each day.
A group comes from the first part of the template prefix, so it says what the
email is about and nothing about who got it. A test lists every template, so a
new one needs a decision.
"""

from collections.abc import Mapping
from typing import Final

from config.delivery_counts import EmailGroup

_GROUPS: Final[Mapping[str, EmailGroup]] = {
    "account": EmailGroup.ACCOUNT,
    "accounts": EmailGroup.ACCOUNT,
    "exports": EmailGroup.ACCOUNT,
    "matches": EmailGroup.MATCH,
    "ratings": EmailGroup.MATCH,
    # Organizers and Clubs.
    "clubs": EmailGroup.ORGANIZER,
}


def group_of(template: str) -> EmailGroup:
    """The group of a template prefix such as ``matches/email/hold_notice``."""
    return _GROUPS.get(template.partition("/")[0], EmailGroup.OTHER)
