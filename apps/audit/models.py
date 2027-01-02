"""Audit events: an append-only record of sensitive changes.

Write an AuditEvent only through ``apps.audit.services.record_event``.
"""

from collections.abc import Collection, Iterable
from typing import Any, ClassVar, NoReturn

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models.signals import pre_save
from django.dispatch import receiver
from django.utils import timezone


class AuditAction(models.TextChoices):
    """Every action an AuditEvent can record.

    A later issue that needs a new action adds a value here, then generates
    the migration for the changed choices with makemigrations.
    """

    ADMIN_ADD = "admin.add", "Admin: add"
    ADMIN_CHANGE = "admin.change", "Admin: change"
    ADMIN_DELETE = "admin.delete", "Admin: delete"
    ADMIN_ACTION = "admin.action", "Admin: action"
    RATING_EDIT = "rating.edit", "Manual rating edit"
    RATING_CHANGE = "rating.change", "Rating change"
    MATCH_EDIT = "match.edit", "Manual match edit"
    MATCH_CONFIRM = "match.confirm", "Match confirmed"
    MATCH_TRIAL_RECORD = "match.trial_record", "Trial match recorded"
    MATCH_DISPUTE = "match.dispute", "Match disputed"
    MATCH_DISPUTE_WITHDRAW = "match.dispute_withdraw", "Match dispute withdrawn"
    MATCH_VOID = "match.void", "Match voided"
    MATCH_EXPIRE = "match.expire", "Match expired"
    MATCH_VOID_DISPUTE = "match.void_dispute", "Organizer void disputed"
    MATCH_VOID_DISPUTE_WITHDRAW = (
        "match.void_dispute_withdraw",
        "Void dispute withdrawn",
    )
    MATCH_VOID_DISPUTE_OUTCOME = "match.void_dispute_outcome", "Void dispute outcome"
    MATCH_VOID_DISPUTE_EXPIRE = "match.void_dispute_expire", "Void dispute expired"
    DISPUTE_OUTCOME = "dispute.outcome", "Dispute outcome"
    MATCH_FLAG_RESOLVE = "match.flag_resolve", "Match flag resolved"
    MATCH_VOUCH = "match.vouch", "Match vouched for"
    MATCH_BULK_VOID = "match.bulk_void", "Matches voided in bulk"
    MATCH_BULK_RELEASE = "match.bulk_release", "Trial matches released in bulk"
    RESULTS_FILE_CREATE = "results_file.create", "Results file uploaded"
    EVENT_CREATE = "event.create", "Event created"
    EVENT_CHANGE = "event.change", "Event changed"
    EVENT_DELETE = "event.delete", "Event deleted"
    MFA_CHANGE = "mfa.change", "MFA change"
    PASSWORD_CHANGE = "password.change", "Password change"
    SESSION_END = "session.end", "Session ended by the player"
    SOCIAL_SIGNUP = "social.signup", "Signed up with a provider account"
    SOCIAL_CONNECT = "social.connect", "Provider account connected"
    SOCIAL_DISCONNECT = "social.disconnect", "Provider account disconnected"
    ACCOUNT_DELETE = "account.delete", "Account deleted"
    DATA_EXPORT_REQUEST = "data_export.request", "Data export requested"
    DATA_EXPORT_DOWNLOAD = "data_export.download", "Data export downloaded"
    OAUTH_APP_REGISTER = "oauth_app.register", "OAuth application registration"
    OAUTH_APP_REQUEST = "oauth_app.request", "OAuth application request"
    OAUTH_APP_APPROVE = "oauth_app.approve", "OAuth application approval"
    OAUTH_APP_REJECT = "oauth_app.reject", "OAuth application rejection"
    OAUTH_APP_REVOKE = "oauth_app.revoke", "OAuth application revocation"
    OAUTH_APP_SUSPEND = "oauth_app.suspend", "OAuth application suspension"
    OAUTH_APP_UNSUSPEND = "oauth_app.unsuspend", "OAuth application unsuspension"
    OAUTH_APP_SCOPE_SET = "oauth_app.scope_set", "OAuth application Scope Set change"
    OAUTH_APP_ASSISTANT = (
        "oauth_app.assistant",
        "OAuth application marked as an AI assistant or not",
    )
    OAUTH_APP_CLIENT_DOCUMENT = (
        "oauth_app.client_document",
        "OAuth application client ID metadata document read",
    )
    OAUTH_APP_LINKING_APPROVE = (
        "oauth_app.linking_approve",
        "OAuth application Log in with OPEN approval",
    )
    OAUTH_APP_LINKING_WITHDRAW = (
        "oauth_app.linking_withdraw",
        "OAuth application Log in with OPEN approval withdrawn",
    )
    OAUTH_APP_DIRECT_APPROVE = (
        "oauth_app.direct_approve",
        "OAuth application direct submission approval",
    )
    OAUTH_APP_DIRECT_WITHDRAW = (
        "oauth_app.direct_withdraw",
        "OAuth application direct submission approval withdrawn",
    )
    OAUTH_APP_DIRECT_TRIAL_END = (
        "oauth_app.direct_trial_end",
        "OAuth application direct submission trial ended",
    )
    OAUTH_LINK_AUTHORIZE = (
        "oauth_link.authorize",
        "Log in with OPEN request approved by the player",
    )
    OAUTH_LINK_REVOKE = (
        "oauth_link.revoke",
        "Log in with OPEN app removed by the player",
    )
    OAUTH_LINK_END = (
        "oauth_link.end",
        "AI assistant's access ended by a sign-in change",
    )
    OAUTH_APP_SECRET_ROTATE = (
        "oauth_app.secret_rotate",
        "OAuth application client secret rotated",
    )
    OAUTH_APP_SECRET_REVOKE = (
        "oauth_app.secret_revoke",
        "OAuth application previous client secret revoked",
    )
    OAUTH_APP_CARD_ORIGINS = (
        "oauth_app.card_origins",
        "OAuth application card origins changed",
    )
    MCP_SECRET_ROTATE = "mcp_secret.rotate", "MCP server secret rotated"
    MCP_SECRET_REVOKE = "mcp_secret.revoke", "MCP server secrets revoked"
    WEBHOOK_CREATE = "webhook.create", "Webhook endpoint created"
    WEBHOOK_UPDATE = "webhook.update", "Webhook endpoint changed"
    WEBHOOK_DISABLE = "webhook.disable", "Webhook endpoint turned off by OPEN"
    WEBHOOK_DELETE = "webhook.delete", "Webhook endpoint deleted"
    WEBHOOK_SECRET_ROTATE = (
        "webhook.secret_rotate",
        "Webhook endpoint signing secret rotated",
    )
    ENGINE_DATASET_EXPORT = (
        "engine_dataset.export",
        "De-identified match dataset exported",
    )
    EVALUATION_EXPORT = "evaluation.export", "Evaluation export made"
    PRIVACY_CHANGE = "privacy.change", "Privacy setting change"
    PLAYER_PROFILE_CHANGE = "player.profile_change", "Player profile change"
    PLAYER_PERSONAL_DATA_VIEW = (
        "player.personal_data_view",
        "Player personal data viewed",
    )
    PLAYER_UNDERAGE_REMOVE = (
        "player.underage_remove",
        "Under-13 player's personal data removed",
    )
    ORGANIZER_VERIFY = "organizer.verify", "Organizer verification"
    ORGANIZER_UNVERIFY = "organizer.unverify", "Organizer verification removed"
    ORGANIZER_TRIAL_END = "organizer.trial_end", "Organizer trial ended"
    ORGANIZER_NAME_REMOVE = (
        "organizer.name_remove",
        "Organizer name removed at Account deletion",
    )
    ORGANIZER_CREATE = "organizer.create", "Organizer created"
    ORGANIZER_CHANGE = "organizer.change", "Organizer changed"
    ORGANIZER_CLOSE = "organizer.close", "Organizer closed"
    ORGANIZER_INVITE_CREATE = "organizer_invite.create", "Organizer member invited"
    ORGANIZER_INVITE_CANCEL = "organizer_invite.cancel", "Organizer invite canceled"
    ORGANIZER_VERIFICATION_REQUEST_CREATE = (
        "organizer_verification_request.create",
        "Organizer verification requested",
    )
    ORGANIZER_VERIFICATION_REQUEST_CLOSE = (
        "organizer_verification_request.close",
        "Organizer verification request closed",
    )
    ORGANIZER_VERIFICATION_REQUEST_CHECK = (
        "organizer_verification_request.check",
        "Organizer verification request checked",
    )
    ORGANIZER_VERIFICATION_REQUEST_QUESTION = (
        "organizer_verification_request.question",
        "Organizer verification request question asked",
    )
    ORGANIZER_VERIFICATION_REQUEST_CHANGE = (
        "organizer_verification_request.change",
        "Organizer verification request changed",
    )
    ORGANIZER_REREVIEW_OPEN = "organizer_rereview.open", "Organizer re-review opened"
    ORGANIZER_REREVIEW_FLAGS = (
        "organizer_rereview.flags",
        "Unusual flags found on an open organizer re-review",
    )
    ORGANIZER_REREVIEW_CLOSE = (
        "organizer_rereview.close",
        "Organizer re-review closed",
    )
    ORGANIZER_REPORT_CREATE = "organizer_report.create", "Organizer reported"
    ORGANIZER_REPORT_CLOSE = "organizer_report.close", "Organizer report closed"
    PLAYER_PICTURE_SET = "player.picture_set", "Profile picture set"
    PLAYER_PICTURE_REMOVE = "player.picture_remove", "Profile picture removed"
    PLAYER_PICTURE_BLOCK = "player.picture_block", "Profile picture uploads blocked"
    PICTURE_REPORT_CREATE = "picture_report.create", "Profile picture reported"
    PICTURE_REPORT_CLOSE = "picture_report.close", "Picture report closed"
    ORGANIZER_MEMBER_ADD = "organizer_member.add", "Organizer member added"
    ORGANIZER_MEMBER_CHANGE = "organizer_member.change", "Organizer member changed"
    ORGANIZER_MEMBER_REMOVE = "organizer_member.remove", "Organizer member removed"
    CLUB_CREATE = "club.create", "Club created"
    CLUB_CHANGE = "club.change", "Club changed"
    CLUB_RENAME = "club.rename", "Club renamed by a moderator"
    CLUB_TAKE_DOWN = "club.take_down", "Club taken down"
    CLUB_PUT_BACK = "club.put_back", "Club put back"
    CLUB_REPORT_CREATE = "club_report.create", "Club reported"
    CLUB_REPORT_CLOSE = "club_report.close", "Club report closed"
    CLUB_PICTURE_SET = "club.picture_set", "Club picture set"
    CLUB_PICTURE_REMOVE = "club.picture_remove", "Club picture removed"
    CLUB_PICTURE_BLOCK = "club.picture_block", "Club picture uploads blocked"
    CLUB_PICTURE_REPORT_CREATE = "club_picture_report.create", "Club picture reported"
    CLUB_PICTURE_REPORT_CLOSE = (
        "club_picture_report.close",
        "Club picture report closed",
    )
    CLUB_INVITE_CREATE = "club_invite.create", "Club admin invited"
    CLUB_INVITE_CANCEL = "club_invite.cancel", "Club invite canceled"
    CLUB_ROLE_ADD = "club_role.add", "Club role added"
    CLUB_ROLE_CHANGE = "club_role.change", "Club role changed"
    CLUB_ROLE_REMOVE = "club_role.remove", "Club role removed"
    CLUB_ORGANIZER_GRANT_ADD = (
        "club_organizer_grant.add",
        "Club organizer grant added",
    )
    CLUB_ORGANIZER_GRANT_CHANGE = (
        "club_organizer_grant.change",
        "Club organizer grant changed",
    )
    CLUB_ORGANIZER_GRANT_REMOVE = (
        "club_organizer_grant.remove",
        "Club organizer grant removed",
    )
    ORGANIZER_APPLICATION_GRANT_ADD = (
        "organizer_application_grant.add",
        "Organizer application grant added",
    )
    ORGANIZER_APPLICATION_GRANT_CHANGE = (
        "organizer_application_grant.change",
        "Organizer application grant changed",
    )
    ORGANIZER_APPLICATION_GRANT_REMOVE = (
        "organizer_application_grant.remove",
        "Organizer application grant removed",
    )
    CLUB_APPLICATION_GRANT_ADD = (
        "club_application_grant.add",
        "Club application grant added",
    )
    CLUB_APPLICATION_GRANT_CHANGE = (
        "club_application_grant.change",
        "Club application grant changed",
    )
    CLUB_APPLICATION_GRANT_REMOVE = (
        "club_application_grant.remove",
        "Club application grant removed",
    )
    APPLICATION_REVIEW_OPEN = "application_review.open", "Application review opened"
    APPLICATION_REVIEW_CLOSE = (
        "application_review.close",
        "Application review closed",
    )
    PLATFORM_PLAYER_LINK_CREATE = (
        "platform_player_link.create",
        "Platform player link created",
    )
    PLATFORM_PLAYER_LINK_CONFIRM = (
        "platform_player_link.confirm",
        "Platform player link confirmed",
    )
    PLATFORM_PLAYER_LINK_REMOVE = (
        "platform_player_link.remove",
        "Platform player link removed",
    )
    PLATFORM_PLAYER_LINK_SUPERSEDE = (
        "platform_player_link.supersede",
        "Platform player link superseded by the player's own link",
    )


class AuditEventImmutable(RuntimeError):
    """Raised when code tries to change or delete an AuditEvent."""


_IMMUTABLE_MESSAGE = "Audit events are append-only: they cannot be changed or deleted."


class AuditEventQuerySet[ModelT: "AuditEvent" = "AuditEvent", RowT = ModelT](
    models.QuerySet[ModelT, RowT]
):
    """Refuses bulk changes and deletes before any SQL runs."""

    def update(self, **kwargs: Any) -> NoReturn:
        raise AuditEventImmutable(_IMMUTABLE_MESSAGE)

    def delete(self) -> NoReturn:
        raise AuditEventImmutable(_IMMUTABLE_MESSAGE)

    def bulk_update(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise AuditEventImmutable(_IMMUTABLE_MESSAGE)

    def bulk_create(
        self,
        objs: Iterable[ModelT],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Collection[str] | None = None,
        unique_fields: Collection[str] | None = None,
    ) -> list[ModelT]:
        # An upsert would update an existing row.
        if update_conflicts:
            raise AuditEventImmutable(_IMMUTABLE_MESSAGE)
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class AuditEvent(models.Model):
    """One recorded action: who did it, to what, and the before and after.

    Rows are append-only. The ORM refuses changes here, and a database
    trigger (migration 0002) refuses UPDATE, DELETE, and TRUNCATE of a
    non-empty table.
    """

    created_at = models.DateTimeField(
        default=timezone.now, db_index=True, editable=False
    )
    # PROTECT, not SET_NULL: SET_NULL would issue an UPDATE, which the
    # append-only trigger refuses. Deactivate an Account that has acted.
    actor_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # The Partner Application that acted, when one did. PROTECT, like
    # actor_user: revoke an application that has acted, never delete it.
    actor_application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    action = models.CharField(max_length=64, choices=AuditAction.choices, db_index=True)
    target_content_type = models.ForeignKey(
        ContentType, on_delete=models.PROTECT, related_name="+"
    )
    # A string, so integer and UUID primary keys both fit.
    target_object_id = models.CharField(max_length=255)
    # For display only.
    target = GenericForeignKey("target_content_type", "target_object_id")
    before = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    after = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    reason = models.TextField(blank=True)

    objects = AuditEventQuerySet.as_manager()

    class Meta:
        ordering: ClassVar[list[str]] = ["-created_at", "-id"]
        # Only a view permission exists: nobody may add, change, or delete.
        default_permissions = ("view",)
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["target_content_type", "target_object_id"]),
        ]
        verbose_name = "audit event"
        # Django's internal queries (related lookups, deletion collection)
        # use the base manager, so it must be the guarded one too.
        base_manager_name = "objects"

    def __str__(self) -> str:
        return (
            f"{self.get_action_display()}: {self.target_content_type.model} "
            f"{self.target_object_id} at {self.created_at.isoformat()}"
        )

    def save_base(
        self,
        raw: bool = False,
        force_insert: bool | tuple[models.base.ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        # save() and create() go through here. The pre_save receiver below
        # applies the same rule to callers that skip this override.
        if force_update:
            raise AuditEventImmutable(_IMMUTABLE_MESSAGE)
        _refuse_unless_new(self, update_fields)
        super().save_base(
            raw=raw,
            force_insert=force_insert,
            force_update=force_update,
            using=using,
            update_fields=update_fields,
        )

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise AuditEventImmutable(_IMMUTABLE_MESSAGE)


def _refuse_unless_new(
    instance: AuditEvent, update_fields: Iterable[str] | None
) -> None:
    """Refuse any save that could update an existing row.

    Only a brand new instance with no primary key may be saved, and then
    only as a plain insert.
    """
    if (
        not instance._state.adding
        or instance.pk is not None
        or update_fields is not None
    ):
        raise AuditEventImmutable(_IMMUTABLE_MESSAGE)


@receiver(pre_save, sender=AuditEvent)
def _refuse_audit_event_changes(
    sender: type[AuditEvent],
    instance: AuditEvent,
    update_fields: Iterable[str] | None = None,
    **kwargs: Any,
) -> None:
    """Apply the rule to every save, raw ones included.

    Deserialization (loaddata) calls ``models.Model.save_base`` directly,
    which skips the override on AuditEvent but still sends pre_save before
    any SQL runs.
    """
    _refuse_unless_new(instance, update_fields)
