"""The Audit Event actions the approval service records (issue #29)."""

from apps.audit.models import AuditAction


def test_the_review_actions_exist() -> None:
    assert AuditAction.OAUTH_APP_APPROVE == "oauth_app.approve"
    assert AuditAction.OAUTH_APP_REJECT == "oauth_app.reject"
    assert AuditAction.OAUTH_APP_REVOKE == "oauth_app.revoke"
    assert AuditAction("oauth_app.suspend").name == "OAUTH_APP_SUSPEND"
    assert AuditAction("oauth_app.unsuspend").name == "OAUTH_APP_UNSUSPEND"
    assert AuditAction("oauth_app.scope_set").name == "OAUTH_APP_SCOPE_SET"
