"""The Audit Event actions the approval service records (issue #29)."""

from apps.audit.models import AuditAction


def test_the_review_actions_exist() -> None:
    assert AuditAction("oauth_app.approve").name == "OAUTH_APP_APPROVE"
    assert AuditAction("oauth_app.reject").name == "OAUTH_APP_REJECT"
    assert AuditAction("oauth_app.revoke").name == "OAUTH_APP_REVOKE"
    assert AuditAction("oauth_app.suspend").name == "OAUTH_APP_SUSPEND"
    assert AuditAction("oauth_app.unsuspend").name == "OAUTH_APP_UNSUSPEND"
    assert AuditAction("oauth_app.scope_set").name == "OAUTH_APP_SCOPE_SET"
