"""The Audit Event actions the match confirmation workflow records (#26)."""

import pytest

from apps.audit.models import AuditAction


@pytest.mark.parametrize(
    ("member", "value"),
    [
        ("MATCH_CONFIRM", "match.confirm"),
        ("MATCH_DISPUTE", "match.dispute"),
        ("MATCH_DISPUTE_WITHDRAW", "match.dispute_withdraw"),
        ("MATCH_VOID", "match.void"),
        ("MATCH_EXPIRE", "match.expire"),
        ("MATCH_EDIT", "match.edit"),
        ("DISPUTE_OUTCOME", "dispute.outcome"),
        ("MATCH_VOID_DISPUTE", "match.void_dispute"),
        ("MATCH_VOID_DISPUTE_WITHDRAW", "match.void_dispute_withdraw"),
        ("MATCH_VOID_DISPUTE_OUTCOME", "match.void_dispute_outcome"),
        ("MATCH_VOID_DISPUTE_EXPIRE", "match.void_dispute_expire"),
    ],
)
def test_match_workflow_action_exists(member: str, value: str) -> None:
    assert AuditAction[member].value == value
