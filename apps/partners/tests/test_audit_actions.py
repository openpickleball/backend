"""The Audit Event actions the approval service records (issue #29)."""

from apps.audit.models import AuditAction


def test_the_review_actions_exist() -> None:
    assert AuditAction("oauth_app.approve").name == "OAUTH_APP_APPROVE"
    assert AuditAction("oauth_app.reject").name == "OAUTH_APP_REJECT"
    assert AuditAction("oauth_app.revoke").name == "OAUTH_APP_REVOKE"
    assert AuditAction("oauth_app.suspend").name == "OAUTH_APP_SUSPEND"
    assert AuditAction("oauth_app.unsuspend").name == "OAUTH_APP_UNSUSPEND"
    assert AuditAction("oauth_app.scope_set").name == "OAUTH_APP_SCOPE_SET"


def test_the_secret_rotation_actions_exist() -> None:
    assert AuditAction("oauth_app.secret_rotate").name == "OAUTH_APP_SECRET_ROTATE"
    assert AuditAction("oauth_app.secret_revoke").name == "OAUTH_APP_SECRET_REVOKE"


def test_the_linked_app_removal_action_exists() -> None:
    assert AuditAction("oauth_link.revoke").name == "OAUTH_LINK_REVOKE"


def test_the_direct_approval_actions_exist() -> None:
    assert AuditAction("oauth_app.direct_approve").name == "OAUTH_APP_DIRECT_APPROVE"
    assert AuditAction("oauth_app.direct_withdraw").name == "OAUTH_APP_DIRECT_WITHDRAW"


def test_the_direct_trial_end_action_exists() -> None:
    action = AuditAction("oauth_app.direct_trial_end")
    assert action.name == "OAUTH_APP_DIRECT_TRIAL_END"
