"""The group of each Audit Event action (#814, ADR 0165: OD7)."""

from apps.audit.models import AuditAction
from apps.operations.audit_groups import GROUP_TITLES, GROUPS, LEFT_OUT, AuditGroup


def test_od7_every_action_has_a_group_or_is_left_out() -> None:
    """A new ``AuditAction`` fails here. Read OD7 and OD10, then give it a group
    in ``audit_groups.py``, or leave it out with the reason."""
    assert set(GROUPS) | set(LEFT_OUT) == set(AuditAction)
    assert not set(GROUPS) & set(LEFT_OUT)


def test_od7_these_five_are_left_out() -> None:
    assert set(LEFT_OUT) == {
        AuditAction.PLAYER_UNDERAGE_REMOVE,
        AuditAction.SESSION_END,
        AuditAction.ACCOUNT_DELETE,
        AuditAction.SOCIAL_SIGNUP,
        AuditAction.ORGANIZER_NAME_REMOVE,
    }
    assert all(reason.strip() for reason in LEFT_OUT.values())


def test_each_group_has_a_title_and_an_action() -> None:
    assert set(GROUP_TITLES) == set(AuditGroup) == set(GROUPS.values())
    assert len(set(GROUP_TITLES.values())) == len(AuditGroup) == 7
