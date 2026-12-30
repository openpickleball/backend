"""Build the player data export from the database (issue #39, ADR 0051).

``build_export(account)`` only reads. It gathers every record that
belongs to the Account (``docs/data-export.md`` lists the sections) and
returns a ``DataExportOut``. Decrypted values (the first and last name,
birth year and month, and gender division) are the Account's own Player's
only.
Other players appear only in matches, through ``match_out`` with this
Account as the viewer, so another player's private data never appears:
a deleted Account's Player shows as "Deleted player", and any other
inactive Account's as "Inactive player", with no code (ADR 0139).

Audit Events (decision 4 on #39): events that target the Account, its
Player, its privacy row, its rating states, or its agreement rows, plus
events the Account made. Each shows its action, time, target type, the
target's OPEN Code (null when it has none), and the actor only as
``you``, ``staff``, ``other``, or ``system``. ``before`` and ``after``
appear only for the Account's own records, with every row id removed;
the reason never appears.

No session key, MFA secret, client secret, token, or code is read into
the export.
"""

import base64
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from allauth.usersessions.models import UserSession
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Exists, OuterRef, Q
from django.db.models.fields.json import KT
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_application_model,
    get_device_grant_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
)
from pydantic import JsonValue

from apps.accounts.models import AgreementAcceptance
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import (
    ClubPictureReport,
    ClubPictureReportReason,
    ClubReport,
    ClubReportReason,
    ClubRole,
    ClubRoleKind,
    MemberRole,
    OrganizerMember,
    OrganizerReport,
    OrganizerReportReason,
    OrganizerVerificationRequest,
    SubmissionMethod,
)
from apps.clubs.schemas import OrganizerMembershipOut, OrganizerTrialOut
from apps.exports.schemas import (
    FORMAT_VERSION,
    AuditActor,
    DataExportOut,
    ExportAccountOut,
    ExportAgreementOut,
    ExportAuditEventOut,
    ExportClubMembershipOut,
    ExportClubPictureReportOut,
    ExportClubReportOut,
    ExportClubRoleOut,
    ExportConfirmationOut,
    ExportConnectedProviderOut,
    ExportEmailAddressOut,
    ExportLinkConsentOut,
    ExportLinkedAppOut,
    ExportMatchOut,
    ExportMFAMethodOut,
    ExportNotificationOut,
    ExportOAuthRecordOut,
    ExportOrganizerReportOut,
    ExportPartnerApplicationOut,
    ExportPictureReportOut,
    ExportPlatformPlayerLinkOut,
    ExportProfilePictureOut,
    ExportPushSubscriptionOut,
    ExportRatingHistoryItemOut,
    ExportRatingOut,
    ExportResultsFileOut,
    ExportSessionOut,
    ExportSignupHoldOut,
    ExportSubmissionBatchOut,
    ExportSubmittedMatchOut,
    ExportVerificationRequestOut,
    ExportVoidDisputeOut,
    ExportVouchOut,
    OAuthRecordKind,
    VerificationRequestStatus,
    _RatingDetail,
)
from apps.matches.models import (
    ConfirmationDecision,
    Match,
    MatchConfirmation,
    MatchParticipant,
    MatchType,
    MatchVouch,
    RatingFormat,
    ResultsFile,
    ResultsFileStatus,
    SubmissionBatch,
    VoidDispute,
    VoidDisputeOutcome,
)
from apps.matches.schemas import match_out, with_match_details
from apps.notifications.models import Notification, PushSubscription
from apps.partners.models import LinkConsent
from apps.platform_links.services import links_of_player
from apps.players import pictures
from apps.players.estimate import format_estimated_rating
from apps.players.memberships import stored_memberships
from apps.players.models import (
    PictureReport,
    PictureReportReason,
    Player,
    PlayerPrivacy,
    SignupHold,
)
from apps.players.schemas import HomeClubOut, MyPlayerOut, my_player_out
from apps.public_ids.models import PublicCodeModel
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.schemas import (
    rating_history_item_out,
    rating_out,
)
from apps.ratings.shown import shown_rating, with_rating_before

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Keys in an Audit Event's values that hold row ids, which the API never
# returns (ADR 0008): the replay of a rating change, and the groups and
# permissions of an admin change. Keys named like a row id (``id``,
# ``pk``, ``*_id``) are removed too.
ROW_ID_VALUE_KEYS = frozenset({"replay", "groups", "user_permissions"})


def build_export(account: "_User", *, now: datetime | None = None) -> DataExportOut:
    """Every record that belongs to ``account``, as the export's sections."""
    player = (
        Player.objects.filter(account_id=account.pk)
        .select_related("privacy", "home_club")
        .first()
    )
    return DataExportOut(
        format_version=FORMAT_VERSION,
        generated_at=now or timezone.now(),
        account=_account(account),
        email_addresses=_email_addresses(account),
        sessions=_sessions(account),
        mfa_methods=_mfa_methods(account),
        connected_providers=_connected_providers(account),
        agreements=_agreements(account),
        profile=_profile(player),
        profile_picture=_profile_picture(player),
        signup_hold=_signup_hold(account),
        matches=_matches(player, account),
        confirmations=_confirmations(player),
        vouches=_vouches(account),
        void_disputes=_void_disputes(player),
        submitted_matches=_submitted_matches(account),
        submission_batches=_submission_batches(account),
        ratings=_ratings(player),
        rating_history=_rating_history(player),
        organizer_memberships=_memberships(account),
        club_memberships=_club_memberships(player),
        club_roles=_club_roles(account),
        organizer_reports=_organizer_reports(account),
        club_reports=_club_reports(account),
        club_picture_reports=_club_picture_reports(account),
        picture_reports=_picture_reports(account),
        organizer_verification_requests=_verification_requests(account),
        partner_applications=_partner_applications(account),
        platform_player_links=_platform_player_links(player),
        oauth=_oauth(account),
        link_consents=_link_consents(account),
        linked_apps=_linked_apps(account),
        notifications=_notifications(account),
        push_subscriptions=_push_subscriptions(account),
        audit_events=_audit_events(account, player),
    )


def _account(account: "_User") -> ExportAccountOut:
    groups = sorted(account.groups.values_list("name", flat=True))
    permissions = sorted(
        f"{app_label}.{codename}"
        for app_label, codename in account.user_permissions.values_list(
            "content_type__app_label", "codename"
        )
    )
    return ExportAccountOut(
        email=account.email,
        date_joined=account.date_joined,
        last_login=account.last_login,
        is_active=account.is_active,
        is_staff=account.is_staff,
        is_superuser=account.is_superuser,
        groups=groups,
        permissions=permissions,
    )


def _email_addresses(account: "_User") -> list[ExportEmailAddressOut]:
    rows = EmailAddress.objects.filter(user_id=account.pk).order_by("pk")
    return [
        ExportEmailAddressOut(
            email=row.email, verified=row.verified, primary=row.primary
        )
        for row in rows
    ]


def _connected_providers(account: "_User") -> list[ExportConnectedProviderOut]:
    rows = SocialAccount.objects.filter(user_id=account.pk).order_by("pk")
    return [
        ExportConnectedProviderOut(
            provider=row.provider, uid=row.uid, connected_at=row.date_joined
        )
        for row in rows
    ]


def _sessions(account: "_User") -> list[ExportSessionOut]:
    rows = (
        UserSession.objects.filter(user_id=account.pk)
        .only("ip", "user_agent", "created_at", "last_seen_at")
        .order_by("created_at", "pk")
    )
    return [
        ExportSessionOut(
            ip=row.ip,
            user_agent=row.user_agent,
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
        )
        for row in rows
    ]


def _mfa_methods(account: "_User") -> list[ExportMFAMethodOut]:
    # Never ``data``, which holds the secrets: only a passkey's name is
    # read from it (#117), never its credential.
    rows = (
        Authenticator.objects.filter(user_id=account.pk)
        .annotate(passkey_name=KT("data__name"))
        .values_list("type", "passkey_name", "created_at", "last_used_at")
        .order_by("created_at", "pk")
    )
    return [
        ExportMFAMethodOut(
            type=kind,
            name=name if kind == Authenticator.Type.WEBAUTHN else None,
            created_at=created_at,
            last_used_at=last_used_at,
        )
        for kind, name, created_at, last_used_at in rows
    ]


def _agreements(account: "_User") -> list[ExportAgreementOut]:
    rows = AgreementAcceptance.objects.filter(account_id=account.pk).order_by(
        "accepted_at", "pk"
    )
    return [
        ExportAgreementOut(
            agreement=row.agreement, version=row.version, accepted_at=row.accepted_at
        )
        for row in rows
    ]


def _signup_hold(account: "_User") -> ExportSignupHoldOut | None:
    hold = SignupHold.objects.filter(account_id=account.pk).first()
    if hold is None:
        return None
    return ExportSignupHoldOut(
        first_name=hold.first_name,
        last_name=hold.last_name,
        birth_year=hold.birth_year,
        birth_month=hold.birth_month,
        gender_division=hold.gender_division,
        city=hold.city,
        region=hold.region,
        estimated_rating=format_estimated_rating(hold.estimated_rating),
        created_at=hold.created_at,
    )


def _profile(player: Player | None) -> MyPlayerOut | None:
    if player is None:
        return None
    privacy: PlayerPrivacy = player.privacy
    out = my_player_out(player, privacy)
    if player.home_club is not None:
        # What is stored, so a Club that was taken down too (#888).
        out.home_club = HomeClubOut(
            code=player.home_club.public_code, name=player.home_club.name
        )
    return out


def _profile_picture(player: Player | None) -> ExportProfilePictureOut | None:
    """The player's stored 512 pixel picture, their own data (ADR 0051,
    ADR 0107)."""
    if player is None or not player.picture_key:
        return None
    try:
        data = pictures.read_object(player.picture_key, pictures.SIZES[1])
    except (FileNotFoundError, pictures.PictureStorageError):
        # Missing, or the storage failed: the export is built without
        # it, and the error's text (which can hold the key) is dropped.
        return None
    return ExportProfilePictureOut(
        content_type="image/webp",
        size=512,
        data=base64.b64encode(data).decode("ascii"),
    )


def _matches(player: Player | None, account: "_User") -> list[ExportMatchOut]:
    if player is None:
        return []
    participations = MatchParticipant.objects.filter(player=player)
    # The set is only for the corrects check below; the filter stays a
    # subquery, so it binds no parameter per match.
    played = set(participations.values_list("match_id", flat=True))
    matches = with_match_details(
        Match.objects.filter(pk__in=participations.values("match_id"))
        .select_related("corrects")
        .order_by("played_on", "created_at", "pk"),
        account,
    )
    return [
        ExportMatchOut(
            **match_out(match, viewer=account).model_dump(),
            match_type=MatchType(match.match_type),
            location=match.location,
            played_at=match.played_at,
            played_at_utc_offset=match.played_at_utc_offset,
            event_label=match.event_label,
            bracket_label=match.bracket_label,
            # Only a match the player played in: a correction can change
            # the teams, and the match read hides the old match from others.
            corrects=(
                match.corrects.public_code
                if match.corrects is not None and match.corrects_id in played
                else None
            ),
        )
        for match in matches
    ]


def _confirmations(player: Player | None) -> list[ExportConfirmationOut]:
    if player is None:
        return []
    rows = (
        MatchConfirmation.objects.filter(player=player)
        .select_related("match")
        .only("decision", "created_at", "match__public_code")
        .order_by("created_at", "pk")
    )
    return [
        ExportConfirmationOut(
            match=row.match.public_code,
            decision=ConfirmationDecision(row.decision),
            created_at=row.created_at,
        )
        for row in rows
    ]


def _vouches(account: "_User") -> list[ExportVouchOut]:
    # The match vouched for, never the flag's other match (ADR 0011).
    rows = (
        MatchVouch.objects.filter(account_id=account.pk)
        .select_related("match")
        .only("created_at", "match__public_code")
        .order_by("created_at", "pk")
    )
    return [
        ExportVouchOut(match=row.match.public_code, created_at=row.created_at)
        for row in rows
    ]


def _void_disputes(player: Player | None) -> list[ExportVoidDisputeOut]:
    if player is None:
        return []
    rows = (
        VoidDispute.objects.filter(player=player)
        .select_related("match")
        .only("created_at", "closed_at", "outcome", "match__public_code")
        .order_by("created_at", "pk")
    )
    return [
        ExportVoidDisputeOut(
            match=row.match.public_code,
            created_at=row.created_at,
            closed_at=row.closed_at,
            outcome=VoidDisputeOutcome(row.outcome) if row.outcome else None,
        )
        for row in rows
    ]


def _submitted_matches(account: "_User") -> list[ExportSubmittedMatchOut]:
    rows = (
        Match.objects.filter(submitted_by_user_id=account.pk)
        .only("public_code", "created_at")
        .order_by("created_at", "pk")
    )
    return [
        ExportSubmittedMatchOut(match=row.public_code, submitted_at=row.created_at)
        for row in rows
    ]


def _submission_batches(account: "_User") -> list[ExportSubmissionBatchOut]:
    batches = list(
        SubmissionBatch.objects.filter(submitted_by_user_id=account.pk)
        .select_related("event", "club")
        .order_by("created_at", "pk")
    )
    ids = [batch.pk for batch in batches]
    codes: dict[int, list[str]] = defaultdict(list)
    for batch_id, code in (
        Match.objects.filter(submission_batch_id__in=ids)
        .order_by("created_at", "pk")
        .values_list("submission_batch_id", "public_code")
    ):
        codes[batch_id].append(code)
    # Never the file's content or report, which name other players.
    files = {
        row.submission_batch_id: row
        for row in ResultsFile.objects.filter(submission_batch_id__in=ids).only(
            "submission_batch_id",
            "public_code",
            "status",
            "error_code",
            "location",
            "game_target",
            "win_by",
            "score_cap",
            "created_at",
            "processed_at",
        )
    }
    return [
        ExportSubmissionBatchOut(
            created_at=batch.created_at,
            event=None if batch.event is None else batch.event.public_code,
            club=None if batch.club is None else batch.club.public_code,
            matches=codes[batch.pk],
            expected_size=batch.expected_size,
            results_file=_results_file(files.get(batch.pk)),
        )
        for batch in batches
    ]


def _results_file(row: ResultsFile | None) -> ExportResultsFileOut | None:
    if row is None:
        return None
    return ExportResultsFileOut(
        code=row.public_code,
        status=ResultsFileStatus(row.status),
        error_code=row.error_code,
        location=row.location,
        game_target=row.game_target,
        win_by=row.win_by,
        score_cap=row.score_cap,
        created_at=row.created_at,
        processed_at=row.processed_at,
    )


_DETAIL_FIELDS = tuple(_RatingDetail.model_fields)


def _detail(row: RatingState | RatingHistory) -> dict[str, Any]:
    return {name: getattr(row, name) for name in _DETAIL_FIELDS}


def _ratings(player: Player | None) -> dict[RatingFormat, ExportRatingOut]:
    if player is None:
        return {}
    states = RatingState.objects.filter(player=player).order_by("rating_format")
    return {
        RatingFormat(state.rating_format): ExportRatingOut(
            **(rating_out(state, own=True).model_dump() | _detail(state))
        )
        for state in states
    }


def _rating_history(player: Player | None) -> list[ExportRatingHistoryItemOut]:
    # Never the replay, a row id.
    if player is None:
        return []
    rows = (
        with_rating_before(RatingHistory.objects.filter(player=player))
        .select_related("match")
        .order_by("created_at", "pk")
    )
    return [
        ExportRatingHistoryItemOut(
            **rating_history_item_out(
                row, match=None if row.match is None else row.match.public_code
            ).model_dump(),
            **_detail(row),
        )
        for row in rows
    ]


def _memberships(account: "_User") -> list[OrganizerMembershipOut]:
    # As list_my_organizers shows them (ADR 0050).
    rows = (
        OrganizerMember.objects.filter(account_id=account.pk)
        .select_related("organizer")
        .annotate(
            verification_requested=Exists(
                OrganizerVerificationRequest.objects.filter(
                    organizer_id=OuterRef("organizer_id"), closed_at__isnull=True
                )
            )
        )
        .order_by("organizer__public_code")
    )
    return [
        OrganizerMembershipOut(
            organizer=row.organizer.public_code,
            name=row.organizer.name,
            verified=row.organizer.is_verified,
            verification_requested=row.verification_requested,
            role=MemberRole(row.role),
            in_trial=row.organizer.in_trial,
            trial=OrganizerTrialOut.for_organizer(row.organizer),
            listed=row.organizer.listed,
        )
        for row in rows
    ]


def _club_memberships(player: Player | None) -> list[ExportClubMembershipOut]:
    if player is None:
        return []
    return [
        ExportClubMembershipOut(
            club=club.public_code, name=club.name, joined_at=joined_at
        )
        for club, joined_at in stored_memberships(player)
    ]


def _club_roles(account: "_User") -> list[ExportClubRoleOut]:
    rows = (
        ClubRole.objects.filter(account_id=account.pk)
        .select_related("club")
        .order_by("club__public_code")
    )
    return [
        ExportClubRoleOut(
            club=row.club.public_code, name=row.club.name, role=ClubRoleKind(row.role)
        )
        for row in rows
    ]


def _picture_reports(account: "_User") -> list[ExportPictureReportOut]:
    # Never the close reason, the rule, or the closer, which live only in
    # the close event (ADR 0107).
    rows = (
        PictureReport.objects.filter(reporter_id=account.pk)
        .select_related("player")
        .only("reason", "created_at", "closed_at", "player__public_code")
        .order_by("created_at", "pk")
    )
    return [
        ExportPictureReportOut(
            player=row.player.public_code,
            reason=PictureReportReason(row.reason),
            created_at=row.created_at,
            closed_at=row.closed_at,
        )
        for row in rows
    ]


def _organizer_reports(account: "_User") -> list[ExportOrganizerReportOut]:
    # Never the close reason or the closer, which live only in the close
    # event (ADR 0037).
    rows = (
        OrganizerReport.objects.filter(reporter_id=account.pk)
        .select_related("organizer")
        .only("reason", "created_at", "closed_at", "organizer__public_code")
        .order_by("created_at", "pk")
    )
    return [
        ExportOrganizerReportOut(
            organizer=row.organizer.public_code,
            reason=OrganizerReportReason(row.reason),
            created_at=row.created_at,
            closed_at=row.closed_at,
        )
        for row in rows
    ]


def _club_reports(account: "_User") -> list[ExportClubReportOut]:
    # As the Organizer Reports: never the close reason or the closer.
    rows = (
        ClubReport.objects.filter(reporter_id=account.pk)
        .select_related("club")
        .only("reason", "created_at", "closed_at", "club__public_code")
        .order_by("created_at", "pk")
    )
    return [
        ExportClubReportOut(
            club=row.club.public_code,
            reason=ClubReportReason(row.reason),
            created_at=row.created_at,
            closed_at=row.closed_at,
        )
        for row in rows
    ]


def _club_picture_reports(account: "_User") -> list[ExportClubPictureReportOut]:
    # As the Club Reports: never the close reason or the closer.
    rows = (
        ClubPictureReport.objects.filter(reporter_id=account.pk)
        .select_related("club")
        .only("reason", "created_at", "closed_at", "club__public_code")
        .order_by("created_at", "pk")
    )
    return [
        ExportClubPictureReportOut(
            club=row.club.public_code,
            reason=ClubPictureReportReason(row.reason),
            created_at=row.created_at,
            closed_at=row.closed_at,
        )
        for row in rows
    ]


def _verification_requests(account: "_User") -> list[ExportVerificationRequestOut]:
    """The verification requests the Account submitted (#372): those whose
    create event it made. No requester field exists (ADR 0054), so other
    admins of the Organizer do not get them. Never the old statement,
    the close reason or closer, the check results, or the accepted level.
    """
    target_ids = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE,
        actor_user_id=account.pk,
        target_content_type=ContentType.objects.get_for_model(
            OrganizerVerificationRequest
        ),
    ).values_list("target_object_id", flat=True)
    ids = [int(value) for value in target_ids if str(value).isdigit()]
    rows = (
        OrganizerVerificationRequest.objects.filter(pk__in=ids)
        .select_related("organizer")
        .order_by("created_at", "pk")
    )
    return [
        ExportVerificationRequestOut(
            organizer=row.organizer.public_code,
            website=row.website,
            event_links=[str(link) for link in row.event_links]
            if isinstance(row.event_links, list)
            else [],
            events_per_month=row.events_per_month,
            matches_per_month=row.matches_per_month,
            submission_method=(
                SubmissionMethod(row.submission_method)
                if row.submission_method
                else None
            ),
            platform_name=row.platform_name,
            clubs=sorted(
                str(code)
                for code in (row.club_codes if isinstance(row.club_codes, list) else [])
            ),
            note=row.note,
            attests_honest_results=row.attests_honest_results,
            attests_void_and_unverify=row.attests_void_and_unverify,
            status=(
                VerificationRequestStatus.OPEN
                if row.closed_at is None
                else VerificationRequestStatus.CLOSED
            ),
            created_at=row.created_at,
            closed_at=row.closed_at,
        )
        for row in rows
    ]


def _partner_applications(account: "_User") -> list[ExportPartnerApplicationOut]:
    # Never the client secret, the previous one kept by a rotation (#118),
    # or who reviewed it (#29).
    # The stub types the swapped model as AbstractApplication, without
    # OPEN's fields.
    model: Any = get_application_model()
    rows = (
        model._default_manager.filter(user_id=account.pk)
        .select_related("organizer")
        .defer("client_secret", "previous_client_secret")
        .order_by("created", "pk")
    )
    return [
        ExportPartnerApplicationOut(
            client_id=row.client_id,
            name=row.name,
            organizer=_organizer_code(row),
            redirect_uris=row.redirect_uris,
            post_logout_redirect_uris=row.post_logout_redirect_uris,
            allowed_origins=row.allowed_origins,
            card_origins=row.card_origins,
            client_type=row.client_type,
            authorization_grant_type=row.authorization_grant_type,
            skip_authorization=row.skip_authorization,
            algorithm=row.algorithm,
            is_sandbox=row.is_sandbox,
            purpose=row.purpose,
            security_contact_email=row.security_contact_email,
            requested_scope_set=row.requested_scope_set,
            scope_set=row.scope_set,
            sharing_rules_accepted_at=row.sharing_rules_accepted_at,
            production_requested_at=row.production_requested_at,
            approved_at=row.approved_at,
            suspended_at=row.suspended_at,
            revoked_at=row.revoked_at,
            created=row.created,
            updated=row.updated,
        )
        for row in rows
    ]


def _platform_player_links(
    player: Player | None,
) -> list[ExportPlatformPlayerLinkOut]:
    # Never who confirmed it: that Account is another person.
    if player is None:
        return []
    return [
        ExportPlatformPlayerLinkOut(
            application=row.application,
            platform_player_id=row.platform_player_id,
            source=row.source,
            organizer=row.organizer,
            confirmed_at=row.confirmed_at,
            created_at=row.created_at,
            superseded_at=row.superseded_at,
        )
        for row in links_of_player(player.pk)
    ]


def _notifications(account: "_User") -> list[ExportNotificationOut]:
    rows = (
        Notification.objects.filter(account_id=account.pk)
        .select_related("match")
        .order_by("created_at", "pk")
    )
    return [
        ExportNotificationOut(
            kind=row.kind,
            match=None if row.match is None else str(row.match.public_code),
            created_at=row.created_at,
            read_at=row.read_at,
        )
        for row in rows
    ]


def _push_subscriptions(account: "_User") -> list[ExportPushSubscriptionOut]:
    # The push service's host only: the endpoint identifies the device and
    # the keys are secrets (ADR 0075, decided question 6).
    rows = (
        PushSubscription.objects.filter(account_id=account.pk)
        .only("endpoint", "created_at", "last_used_at")
        .order_by("created_at", "pk")
    )
    return [
        ExportPushSubscriptionOut(
            service_host=urlsplit(row.endpoint).hostname or "",
            created_at=row.created_at,
            last_used_at=row.last_used_at,
        )
        for row in rows
    ]


def _link_consents(account: "_User") -> list[ExportLinkConsentOut]:
    rows = (
        LinkConsent.objects.filter(account_id=account.pk)
        .select_related("application")
        .only("scope", "first_granted_at", "granted_at", "application__client_id")
        .order_by("first_granted_at", "pk")
    )
    return [
        ExportLinkConsentOut(
            application=row.application.client_id,
            scope=row.scope,
            first_granted_at=row.first_granted_at,
            granted_at=row.granted_at,
        )
        for row in rows
    ]


def _linked_apps(account: "_User") -> list[ExportLinkedAppOut]:
    # Imported here: the linked apps service imports the approval service,
    # whose approval email imports Account deletion, which imports this
    # module.
    from apps.partners.linked_apps import linked_apps

    return [
        ExportLinkedAppOut(
            application=item.application,
            name=item.name,
            scope=" ".join(item.scopes),
            linked_at=item.linked_at,
            last_used_at=item.last_used_at,
        )
        for item in linked_apps(account)
    ]


def _organizer_code(application: Any) -> str | None:
    organizer = application.organizer
    return None if organizer is None else str(organizer.public_code)


def _oauth(account: "_User") -> list[ExportOAuthRecordOut]:
    """Each OAuth token and grant issued to the Account, never its value."""
    records: list[ExportOAuthRecordOut] = []
    timed: list[tuple[OAuthRecordKind, Any, bool]] = [
        (OAuthRecordKind.ACCESS_TOKEN, get_access_token_model(), True),
        (OAuthRecordKind.REFRESH_TOKEN, get_refresh_token_model(), False),
        (OAuthRecordKind.ID_TOKEN, get_id_token_model(), True),
        (OAuthRecordKind.GRANT, get_grant_model(), True),
    ]
    for kind, model, has_scope in timed:
        fields = ["created", "application__client_id"]
        if has_scope:
            fields += ["scope", "expires"]
        if kind == OAuthRecordKind.GRANT:
            fields.append("redirect_uri")
        if kind == OAuthRecordKind.REFRESH_TOKEN:
            fields.append("revoked")
        rows = (
            model._default_manager.filter(user_id=account.pk)
            .select_related("application")
            .only(*fields)
            .order_by("created", "pk")
        )
        for row in rows:
            application = row.application
            records.append(
                ExportOAuthRecordOut(
                    kind=kind,
                    application=None if application is None else application.client_id,
                    scope=row.scope if has_scope else None,
                    redirect_uri=(
                        row.redirect_uri if kind == OAuthRecordKind.GRANT else None
                    ),
                    created=row.created,
                    expires=row.expires if has_scope else None,
                    revoked=(
                        row.revoked if kind == OAuthRecordKind.REFRESH_TOKEN else None
                    ),
                )
            )
    for grant in (
        get_device_grant_model()
        .objects.filter(user_id=account.pk)
        .only("client_id", "scope", "expires")
        .order_by("pk")
    ):
        records.append(
            ExportOAuthRecordOut(
                kind=OAuthRecordKind.DEVICE_GRANT,
                application=grant.client_id,
                scope=grant.scope,
                redirect_uri=None,
                created=None,
                expires=grant.expires,
                revoked=None,
            )
        )
    return records


def _own_targets(account: "_User", player: Player | None) -> dict[int, set[str]]:
    """The Account's own records, as content type id to target ids."""
    own: dict[type[models.Model], Iterable[Any]] = {
        get_user_model(): [account.pk],
        AgreementAcceptance: AgreementAcceptance.objects.filter(
            account_id=account.pk
        ).values_list("pk", flat=True),
    }
    if player is not None:
        own[Player] = [player.pk]
        own[PlayerPrivacy] = PlayerPrivacy.objects.filter(player=player).values_list(
            "pk", flat=True
        )
        own[RatingState] = _rating_state_ids(player)
    content_types = ContentType.objects.get_for_models(*own)
    return {
        content_types[model].pk: {str(pk) for pk in pks} for model, pks in own.items()
    }


def _rating_state_ids(player: Player) -> set[Any]:
    """Every rating state the player has had, removed ones included.

    The live rows, plus each state an ``apply_rating`` event names this
    player for (``after["player"]``, the OPEN Code). A state's id belongs
    to one player for good and every state starts with such an event, so
    a state a replay removed keeps its events here, and no other
    player's state is picked up. Events recorded before that key existed
    name no player, so a state removed before then is not found.
    """
    content_type = ContentType.objects.get_for_model(RatingState)
    ids: set[Any] = set(
        RatingState.objects.filter(player=player).values_list("pk", flat=True)
    )
    ids.update(
        AuditEvent.objects.filter(
            action=AuditAction.RATING_CHANGE,
            target_content_type=content_type,
            after__player=player.public_code,
        ).values_list("target_object_id", flat=True)
    )
    return ids


def _audit_events(account: "_User", player: Player | None) -> list[ExportAuditEventOut]:
    own = _own_targets(account, player)
    about_own = Q(pk__in=[])
    for content_type_id, ids in own.items():
        if ids:
            about_own |= Q(
                target_content_type_id=content_type_id, target_object_id__in=ids
            )
    events = list(
        AuditEvent.objects.filter(about_own | Q(actor_user_id=account.pk))
        .select_related("target_content_type")
        .defer("reason")
        .order_by("created_at", "pk")
    )
    staff = set(
        get_user_model()
        .objects.filter(
            Q(is_staff=True) | Q(is_superuser=True),
            pk__in={e.actor_user_id for e in events if e.actor_user_id is not None},
        )
        .values_list("pk", flat=True)
    )
    codes = _target_codes(events)
    out: list[ExportAuditEventOut] = []
    for event in events:
        content_type = event.target_content_type
        is_own = event.target_object_id in own.get(content_type.pk, set())
        out.append(
            ExportAuditEventOut(
                action=event.action,
                at=event.created_at,
                target_type=f"{content_type.app_label}.{content_type.model}",
                target_code=codes.get((content_type.pk, event.target_object_id)),
                actor=_actor(event, account, staff),
                before=_audit_values(event, event.before) if is_own else None,
                after=_audit_values(event, event.after) if is_own else None,
            )
        )
    return out


def _actor(event: AuditEvent, account: "_User", staff: set[Any]) -> AuditActor:
    if event.actor_user_id == account.pk:
        return AuditActor.YOU
    if event.actor_user_id is not None:
        return AuditActor.STAFF if event.actor_user_id in staff else AuditActor.OTHER
    if event.actor_application_id is not None:
        return AuditActor.OTHER
    return AuditActor.SYSTEM


def _target_codes(events: list[AuditEvent]) -> dict[tuple[int, str], str]:
    """The OPEN Code of each event's target that has one and still exists."""
    wanted: dict[int, set[str]] = defaultdict(set)
    for event in events:
        wanted[event.target_content_type_id].add(event.target_object_id)
    codes: dict[tuple[int, str], str] = {}
    for content_type_id, ids in wanted.items():
        model = ContentType.objects.get_for_id(content_type_id).model_class()
        if model is None or not issubclass(model, PublicCodeModel):
            continue
        numeric = [value for value in ids if value.isdigit()]
        for pk, code in model._default_manager.filter(pk__in=numeric).values_list(
            "pk", "public_code"
        ):
            codes[(content_type_id, str(pk))] = code
    return codes


def _is_row_id_key(key: str) -> bool:
    return (
        key in ROW_ID_VALUE_KEYS
        or key.lower() in {"id", "ids", "pk", "pks"}
        or key.endswith(("_id", "_ids"))
    )


def _audit_values(event: AuditEvent, values: Any) -> JsonValue:
    """An own event's ``before`` or ``after``, with no row id.

    A rating change is recorded with the real rating, for staff. The player
    gets the shown one, by the parameter set recorded with it (ADR 0170).
    """
    if event.action == AuditAction.RATING_CHANGE and values and "rating" in values:
        values = values | {
            "rating": shown_rating(values["rating"], values.get("params_version"))
        }
    return _without_row_ids(values)


def _without_row_ids(value: Any) -> JsonValue:
    """``value`` with every row id key removed, at any depth."""
    if isinstance(value, dict):
        return {
            str(key): _without_row_ids(item)
            for key, item in value.items()
            if not _is_row_id_key(str(key))
        }
    if isinstance(value, list):
        return [_without_row_ids(item) for item in value]
    return cast("JsonValue", value)
