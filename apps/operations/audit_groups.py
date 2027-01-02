"""Which group each Audit Event action belongs to (#814, ADR 0165, OD7).

The Activity tab counts Audit Events by action, and adds them up by group. A
few actions are in no count and in no group total. An action that is written only
while something left out happens is left out too. A test fails when a new
``AuditAction`` is in neither list.

``collectors.py`` builds labels from this. It loads when every model is
loaded already (``OperationsConfig.ready()``), so this may import one.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from apps.audit.models import AuditAction


class AuditGroup(StrEnum):
    """The value is a stored label, so never change one."""

    MATCHES = "matches"
    ACCOUNTS = "accounts"
    ORGANIZERS = "organizers"
    PARTNER_APPS = "partner_apps"
    WEBHOOKS = "webhooks"
    MODERATION = "moderation"
    STAFF = "staff"


GROUP_TITLES: Final[Mapping[AuditGroup, str]] = {
    AuditGroup.MATCHES: "Matches",
    AuditGroup.ACCOUNTS: "Accounts",
    AuditGroup.ORGANIZERS: "Organizers and Clubs",
    AuditGroup.PARTNER_APPS: "Partner apps",
    AuditGroup.WEBHOOKS: "Webhooks",
    AuditGroup.MODERATION: "Moderation",
    AuditGroup.STAFF: "Staff",
}

# In no count and in no total of the Activity tab. A total would give the number
# away to anyone who subtracts the actions that are shown. The weekly number of
# Account deletions holds two of them as one number (#815, OD7 as amended).
LEFT_OUT: Final[Mapping[AuditAction, str]] = {
    AuditAction.PLAYER_UNDERAGE_REMOVE: "It counts children (OD6).",
    AuditAction.SESSION_END: "It is about sessions (OD4).",
    AuditAction.ACCOUNT_DELETE: "Account deletions are weekly at the finest (OD8).",
    AuditAction.SOCIAL_SIGNUP: "New Accounts are weekly at the finest (OD8).",
    AuditAction.ORGANIZER_NAME_REMOVE: "Only an Account deletion and the removal of "
    "an under-13 player write it, so it would count those (OD6, OD8).",
}

GROUPS: Final[Mapping[AuditAction, AuditGroup]] = {
    AuditAction.RATING_CHANGE: AuditGroup.MATCHES,
    AuditAction.MATCH_CONFIRM: AuditGroup.MATCHES,
    AuditAction.MATCH_TRIAL_RECORD: AuditGroup.MATCHES,
    AuditAction.MATCH_DISPUTE: AuditGroup.MATCHES,
    AuditAction.MATCH_DISPUTE_WITHDRAW: AuditGroup.MATCHES,
    AuditAction.MATCH_VOID: AuditGroup.MATCHES,
    AuditAction.MATCH_EXPIRE: AuditGroup.MATCHES,
    AuditAction.MATCH_VOID_DISPUTE: AuditGroup.MATCHES,
    AuditAction.MATCH_VOID_DISPUTE_WITHDRAW: AuditGroup.MATCHES,
    AuditAction.MATCH_VOID_DISPUTE_OUTCOME: AuditGroup.MATCHES,
    AuditAction.MATCH_VOID_DISPUTE_EXPIRE: AuditGroup.MATCHES,
    AuditAction.DISPUTE_OUTCOME: AuditGroup.MATCHES,
    AuditAction.MATCH_FLAG_RESOLVE: AuditGroup.MATCHES,
    AuditAction.MATCH_VOUCH: AuditGroup.MATCHES,
    AuditAction.MATCH_BULK_VOID: AuditGroup.MATCHES,
    AuditAction.MATCH_BULK_RELEASE: AuditGroup.MATCHES,
    AuditAction.RESULTS_FILE_CREATE: AuditGroup.MATCHES,
    AuditAction.MFA_CHANGE: AuditGroup.ACCOUNTS,
    AuditAction.PASSWORD_CHANGE: AuditGroup.ACCOUNTS,
    AuditAction.SOCIAL_CONNECT: AuditGroup.ACCOUNTS,
    AuditAction.SOCIAL_DISCONNECT: AuditGroup.ACCOUNTS,
    AuditAction.DATA_EXPORT_REQUEST: AuditGroup.ACCOUNTS,
    AuditAction.DATA_EXPORT_DOWNLOAD: AuditGroup.ACCOUNTS,
    AuditAction.PRIVACY_CHANGE: AuditGroup.ACCOUNTS,
    AuditAction.PLAYER_PROFILE_CHANGE: AuditGroup.ACCOUNTS,
    AuditAction.PLAYER_PICTURE_SET: AuditGroup.ACCOUNTS,
    AuditAction.PLAYER_PICTURE_REMOVE: AuditGroup.ACCOUNTS,
    AuditAction.EVENT_CREATE: AuditGroup.ORGANIZERS,
    AuditAction.EVENT_CHANGE: AuditGroup.ORGANIZERS,
    AuditAction.EVENT_DELETE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_TRIAL_END: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_CREATE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_CHANGE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_CLOSE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_INVITE_CREATE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_INVITE_CANCEL: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_MEMBER_ADD: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_MEMBER_CHANGE: AuditGroup.ORGANIZERS,
    AuditAction.ORGANIZER_MEMBER_REMOVE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_CREATE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_CHANGE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_PICTURE_SET: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_PICTURE_REMOVE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_INVITE_CREATE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_INVITE_CANCEL: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_ROLE_ADD: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_ROLE_CHANGE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_ROLE_REMOVE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_ORGANIZER_GRANT_ADD: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_ORGANIZER_GRANT_CHANGE: AuditGroup.ORGANIZERS,
    AuditAction.CLUB_ORGANIZER_GRANT_REMOVE: AuditGroup.ORGANIZERS,
    AuditAction.OAUTH_APP_REGISTER: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_REQUEST: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_APPROVE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_REJECT: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_REVOKE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_SUSPEND: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_UNSUSPEND: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_SCOPE_SET: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_ASSISTANT: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_CLIENT_DOCUMENT: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_LINKING_APPROVE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_LINKING_WITHDRAW: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_DIRECT_APPROVE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_DIRECT_WITHDRAW: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_DIRECT_TRIAL_END: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_LINK_AUTHORIZE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_LINK_REVOKE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_LINK_END: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_SECRET_ROTATE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_SECRET_REVOKE: AuditGroup.PARTNER_APPS,
    AuditAction.OAUTH_APP_CARD_ORIGINS: AuditGroup.PARTNER_APPS,
    AuditAction.MCP_SECRET_ROTATE: AuditGroup.STAFF,
    AuditAction.MCP_SECRET_REVOKE: AuditGroup.STAFF,
    AuditAction.ORGANIZER_APPLICATION_GRANT_ADD: AuditGroup.PARTNER_APPS,
    AuditAction.ORGANIZER_APPLICATION_GRANT_CHANGE: AuditGroup.PARTNER_APPS,
    AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE: AuditGroup.PARTNER_APPS,
    AuditAction.CLUB_APPLICATION_GRANT_ADD: AuditGroup.PARTNER_APPS,
    AuditAction.CLUB_APPLICATION_GRANT_CHANGE: AuditGroup.PARTNER_APPS,
    AuditAction.CLUB_APPLICATION_GRANT_REMOVE: AuditGroup.PARTNER_APPS,
    AuditAction.PLATFORM_PLAYER_LINK_CREATE: AuditGroup.PARTNER_APPS,
    AuditAction.PLATFORM_PLAYER_LINK_CONFIRM: AuditGroup.PARTNER_APPS,
    AuditAction.PLATFORM_PLAYER_LINK_REMOVE: AuditGroup.PARTNER_APPS,
    AuditAction.PLATFORM_PLAYER_LINK_SUPERSEDE: AuditGroup.PARTNER_APPS,
    AuditAction.WEBHOOK_CREATE: AuditGroup.WEBHOOKS,
    AuditAction.WEBHOOK_UPDATE: AuditGroup.WEBHOOKS,
    AuditAction.WEBHOOK_DISABLE: AuditGroup.WEBHOOKS,
    AuditAction.WEBHOOK_DELETE: AuditGroup.WEBHOOKS,
    AuditAction.WEBHOOK_SECRET_ROTATE: AuditGroup.WEBHOOKS,
    AuditAction.ORGANIZER_VERIFY: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_UNVERIFY: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHECK: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_VERIFICATION_REQUEST_QUESTION: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_REREVIEW_OPEN: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_REREVIEW_FLAGS: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_REREVIEW_CLOSE: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_REPORT_CREATE: AuditGroup.MODERATION,
    AuditAction.ORGANIZER_REPORT_CLOSE: AuditGroup.MODERATION,
    AuditAction.PLAYER_PICTURE_BLOCK: AuditGroup.MODERATION,
    AuditAction.PICTURE_REPORT_CREATE: AuditGroup.MODERATION,
    AuditAction.PICTURE_REPORT_CLOSE: AuditGroup.MODERATION,
    AuditAction.CLUB_RENAME: AuditGroup.MODERATION,
    AuditAction.CLUB_TAKE_DOWN: AuditGroup.MODERATION,
    AuditAction.CLUB_PUT_BACK: AuditGroup.MODERATION,
    AuditAction.CLUB_REPORT_CREATE: AuditGroup.MODERATION,
    AuditAction.CLUB_REPORT_CLOSE: AuditGroup.MODERATION,
    AuditAction.CLUB_PICTURE_BLOCK: AuditGroup.MODERATION,
    AuditAction.CLUB_PICTURE_REPORT_CREATE: AuditGroup.MODERATION,
    AuditAction.CLUB_PICTURE_REPORT_CLOSE: AuditGroup.MODERATION,
    AuditAction.APPLICATION_REVIEW_OPEN: AuditGroup.MODERATION,
    AuditAction.APPLICATION_REVIEW_CLOSE: AuditGroup.MODERATION,
    AuditAction.ADMIN_ADD: AuditGroup.STAFF,
    AuditAction.ADMIN_CHANGE: AuditGroup.STAFF,
    AuditAction.ADMIN_DELETE: AuditGroup.STAFF,
    AuditAction.ADMIN_ACTION: AuditGroup.STAFF,
    AuditAction.RATING_EDIT: AuditGroup.STAFF,
    AuditAction.MATCH_EDIT: AuditGroup.STAFF,
    AuditAction.ENGINE_DATASET_EXPORT: AuditGroup.STAFF,
    AuditAction.EVALUATION_EXPORT: AuditGroup.STAFF,
    AuditAction.PLAYER_PERSONAL_DATA_VIEW: AuditGroup.STAFF,
}
