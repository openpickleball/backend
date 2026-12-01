"""The approval email offers a wider Scope Set only below submitter (#430).

Submitter is the widest Scope Set, so its approval email must not tell
the owner to ask for a wider one. Made-up data only.
"""

from datetime import UTC, datetime

import pytest

from apps.partners.emails import render_approval_email
from apps.partners.scopes import ScopeSet

WIDER = "To ask for a wider Scope Set"


def _parts(scope_set: ScopeSet) -> list[str]:
    message = render_approval_email(
        "owner@example.org",
        client_id="made-up-client-id",
        scope_set=scope_set,
        at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )
    return [str(message.body), *(str(c) for c, _ in message.alternatives)]


@pytest.mark.parametrize(
    ("scope_set", "offered"),
    [(ScopeSet.READ_ONLY, True), (ScopeSet.SUBMITTER, False)],
)
def test_the_wider_set_sentence_follows_the_granted_set(
    scope_set: ScopeSet, offered: bool
) -> None:
    for part in _parts(scope_set):
        assert (WIDER in part) is offered
