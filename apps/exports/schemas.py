"""The player data export's format, and the request and download schemas
(issue #39, ADR 0051).

``DataExportOut`` is the whole file. Its sections reuse the schemas the
other first-party operations return, so the export shows a record the
way the API already shows it to the same Account: the Player through
``MyPlayerOut``, each match through ``MatchOut`` (other players only as
``match_out`` shows them to this Account), ratings through ``RatingOut``
and ``RatingHistoryItemOut``, and memberships through
``OrganizerMembershipOut``. ``docs/data-export.md`` describes every
section. No row id, session key, secret, token, or event reason appears.
"""

from datetime import date, datetime
from enum import StrEnum
from typing import Final, Literal

from ninja import Field, Schema
from pydantic import JsonValue

from apps.clubs.models import (
    ClubPictureReportReason,
    ClubReportReason,
    ClubRoleKind,
    OrganizerReportReason,
    SubmissionMethod,
)
from apps.clubs.schemas import OrganizerMembershipOut
from apps.matches.models import (
    ConfirmationDecision,
    MatchType,
    RatingFormat,
    ResultsFileStatus,
    VoidDisputeOutcome,
)
from apps.matches.schemas import MatchOut
from apps.players.models import PictureReportReason
from apps.players.schemas import MyPlayerOut
from apps.ratings.schemas import (
    SHOWN_CHANGE,
    SHOWN_CHANGE_NULL,
    RatingHistoryItemOut,
    RatingOut,
)

FORMAT_VERSION: Final = "7"
EXPORT_FILENAME: Final = "open-data-export.json"


class DataExportRequestOut(Schema):
    """A data export request was stored; the email follows."""

    requested_at: datetime = Field(
        description=(
            "When the request was stored. An email with a single-use download "
            "link follows once the export is built; the link lasts 24 hours."
        )
    )


class DataExportDownloadIn(Schema):
    """The download key from the data export email."""

    key: str = Field(
        description=(
            "The key from the link in the data export email. A key longer "
            "than 128 characters gets the same 404 as an unknown one."
        )
    )


class ExportAccountOut(Schema):
    """The Account: its login email, dates, and access."""

    email: str
    date_joined: datetime
    last_login: datetime | None
    is_active: bool
    is_staff: bool
    is_superuser: bool
    groups: list[str] = Field(description="The names of the Account's groups.")
    permissions: list[str] = Field(
        description="The Account's own permissions, as app_label.codename."
    )


class ExportEmailAddressOut(Schema):
    """One email address on the Account."""

    email: str
    verified: bool
    primary: bool


class ExportConnectedProviderOut(Schema):
    """One provider account connected to the Account (#176, ADR 0151).

    ``uid`` is the provider's id for the player. OPEN keeps nothing else
    from the provider.
    """

    provider: str
    uid: str
    connected_at: datetime


class ExportSessionOut(Schema):
    """One signed-in session, as the session list records it."""

    ip: str | None
    user_agent: str
    created_at: datetime
    last_seen_at: datetime


class ExportMFAMethodOut(Schema):
    """One two-factor method: its type, a passkey's name, and its dates,
    never its secret or credential."""

    type: str
    name: str | None = Field(
        None, description="The name the player chose for a passkey; null otherwise."
    )
    created_at: datetime
    last_used_at: datetime | None


class ExportAgreementOut(Schema):
    """One version of a legal agreement the Account accepted."""

    agreement: str
    version: int
    accepted_at: datetime


class ExportSignupHoldOut(Schema):
    """The details given at signup, kept until the Player exists (#476,
    ADR 0094)."""

    first_name: str
    last_name: str
    birth_year: int
    birth_month: int
    gender_division: str
    city: str
    region: str
    estimated_rating: str | None = Field(
        description=(
            "The player's own estimate of their rating, given at signup, "
            "with two decimals; null when they gave none. Not a rating."
        )
    )
    created_at: datetime


class ExportConfirmationOut(Schema):
    """One confirm, dispute, or withdrawal the Player made on a match."""

    match: str = Field(description="The match's OPEN Code.")
    decision: ConfirmationDecision
    created_at: datetime


class ExportVouchOut(Schema):
    """One vouch the Account gave for a held match."""

    match: str = Field(description="The match's OPEN Code.")
    created_at: datetime


class ExportVoidDisputeOut(Schema):
    """One dispute the Player made of an organizer's void of their match."""

    match: str = Field(description="The voided match's OPEN Code.")
    created_at: datetime
    closed_at: datetime | None = Field(description="Null while it is open.")
    outcome: VoidDisputeOutcome | None = Field(
        description="How it ended; null while it is open."
    )


class ExportSubmittedMatchOut(Schema):
    """A match the Account submitted."""

    match: str = Field(description="The match's OPEN Code.")
    submitted_at: datetime


class ExportResultsFileOut(Schema):
    """A CSV results file the Account uploaded, without its contents."""

    code: str
    status: ResultsFileStatus
    error_code: str = Field(description="Why processing failed; empty if not.")
    location: str
    game_target: int
    win_by: int
    score_cap: int | None
    created_at: datetime
    processed_at: datetime | None


class ExportSubmissionBatchOut(Schema):
    """One upload or bulk request of matches the Account submitted."""

    created_at: datetime
    event: str | None = Field(description="The Event's OPEN Code, if any.")
    club: str | None = Field(description="The Club's OPEN Code, if any.")
    matches: list[str] = Field(description="The OPEN Codes of its matches.")
    expected_size: int | None = Field(
        description="How many matches the batch meant to record, if set."
    )
    results_file: ExportResultsFileOut | None


class ExportClubMembershipOut(Schema):
    """One Club the player is in (#884), a Club that OPEN moderators took down
    included."""

    club: str = Field(description="The Club's OPEN Code.")
    name: str
    joined_at: datetime = Field(
        description=(
            "When the player joined. For a home club chosen before OPEN had "
            "Club memberships, when OPEN added them."
        )
    )


class ExportClubRoleOut(Schema):
    """One of the Account's Club Roles."""

    club: str = Field(description="The Club's OPEN Code.")
    name: str
    role: ClubRoleKind


class ExportOrganizerReportOut(Schema):
    """An Organizer Report the Account filed."""

    organizer: str = Field(description="The Organizer's OPEN Code.")
    reason: OrganizerReportReason
    created_at: datetime
    closed_at: datetime | None


class ExportClubReportOut(Schema):
    """A Club Report the Account filed (#888)."""

    club: str = Field(description="The Club's OPEN Code.")
    reason: ClubReportReason
    created_at: datetime
    closed_at: datetime | None


class ExportClubPictureReportOut(Schema):
    """A Club Picture Report the Account filed (#885)."""

    club: str = Field(description="The Club's OPEN Code.")
    reason: ClubPictureReportReason
    created_at: datetime
    closed_at: datetime | None


class ExportProfilePictureOut(Schema):
    """The player's own profile picture (#169, ADR 0107): its 512 pixel
    square, as stored, base64 encoded."""

    content_type: Literal["image/webp"]
    size: Literal[512] = Field(description="Its width and height in pixels.")
    data: str = Field(description="The image bytes, base64 encoded.")


class ExportPictureReportOut(Schema):
    """A Picture Report the Account filed (#169, ADR 0107)."""

    player: str = Field(description="The reported Player's OPEN Code.")
    reason: PictureReportReason
    created_at: datetime
    closed_at: datetime | None


class VerificationRequestStatus(StrEnum):
    """Whether a verification request is still open."""

    OPEN = "open"
    CLOSED = "closed"


class ExportVerificationRequestOut(Schema):
    """A verification request the Account submitted (#372, ADR 0054 as
    amended): the form as sent and whether it is open. Its text is empty
    once the Organizer is closed (#889). Never the old
    statement, the close reason, who closed it, the automated check
    results, or the evidence level a moderator accepted."""

    organizer: str = Field(description="The Organizer's OPEN Code.")
    website: str
    event_links: list[str]
    events_per_month: int | None
    matches_per_month: int | None
    submission_method: SubmissionMethod | None
    platform_name: str
    clubs: list[str] = Field(description="The named Clubs' OPEN Codes.")
    note: str
    attests_honest_results: bool
    attests_void_and_unverify: bool
    status: VerificationRequestStatus
    created_at: datetime
    closed_at: datetime | None


class ExportPartnerApplicationOut(Schema):
    """A Partner Application the Account owns, never its secret or who
    reviewed it (#29)."""

    client_id: str
    name: str
    organizer: str | None = Field(description="The owning Organizer's OPEN Code.")
    redirect_uris: str
    post_logout_redirect_uris: str
    allowed_origins: str
    card_origins: str = Field(
        description="The sites that may show its rating cards, space separated."
    )
    client_type: str
    authorization_grant_type: str
    skip_authorization: bool
    algorithm: str
    is_sandbox: bool
    purpose: str
    security_contact_email: str
    requested_scope_set: str = Field(
        description="The Scope Set the application asked for, or empty."
    )
    scope_set: str = Field(
        description="The Scope Set it holds while approved, or empty."
    )
    sharing_rules_accepted_at: datetime | None
    production_requested_at: datetime | None = Field(
        description="When the owner asked for production access, while that "
        "request is open, or null."
    )
    approved_at: datetime | None
    suspended_at: datetime | None
    revoked_at: datetime | None
    created: datetime
    updated: datetime


class ExportPlatformPlayerLinkOut(Schema):
    """A Partner Application's own player ID for the Account's Player
    (#82): confirmed or not, and who made it, as an Organizer's OPEN Code.
    Never the Account that confirmed it."""

    application: str = Field(description="The application's client_id.")
    platform_player_id: str
    source: str
    organizer: str | None = Field(
        description="The OPEN Code of the Organizer that made the link."
    )
    confirmed_at: datetime | None
    created_at: datetime
    superseded_at: datetime | None = Field(
        description=(
            "When the player's own link for the same platform player ID"
            " replaced this Organizer's link (#75); it then no longer counts."
        )
    )


class OAuthRecordKind(StrEnum):
    """Which kind of OAuth record an entry describes."""

    ACCESS_TOKEN = "access_token"  # noqa: S105 - a record kind, not a token
    REFRESH_TOKEN = "refresh_token"  # noqa: S105 - a record kind, not a token
    ID_TOKEN = "id_token"  # noqa: S105 - a record kind, not a token
    GRANT = "grant"
    DEVICE_GRANT = "device_grant"


class ExportOAuthRecordOut(Schema):
    """An OAuth token or grant issued to the Account, never its value."""

    kind: OAuthRecordKind
    application: str | None = Field(
        description="The application's client_id, if the record names one."
    )
    scope: str | None
    redirect_uri: str | None = Field(description="A grant's redirect URI.")
    created: datetime | None
    expires: datetime | None
    revoked: datetime | None = Field(description="When a refresh token was revoked.")


class ExportLinkConsentOut(Schema):
    """The player's remembered consent to one Partner Application (#76,
    ADR 0116): the scopes it may get without the consent page again. An AI
    assistant always shows the page again."""

    application: str = Field(description="The application's client_id.")
    scope: str = Field(description="The allowed scopes, sorted, space separated.")
    first_granted_at: datetime = Field(
        description="When the player first allowed it since its current approval; "
        "for an AI assistant, when the player last allowed it."
    )
    granted_at: datetime = Field(description="When the player last allowed it.")


class ExportLinkedAppOut(Schema):
    """An app the player linked through Log in with OPEN (#77, ADR 0117),
    as the connected apps page lists it."""

    application: str = Field(description="The application's client_id.")
    name: str = Field(description="The application's name.")
    scope: str = Field(
        description="The scopes it holds, sorted, space separated; empty for none."
    )
    linked_at: datetime = Field(description="When the player linked it.")
    last_used_at: datetime | None = Field(
        description="When it last got a token for the player; null for never."
    )


class ExportMatchOut(MatchOut):
    """A match the player played: ``MatchOut`` as match responses show it
    to the player, plus the match's own details. Never its rating format,
    which reveals the players' gender divisions."""

    match_type: MatchType
    location: str
    played_at: datetime | None
    played_at_utc_offset: int | None = Field(
        description="Minutes east of UTC where the match was played."
    )
    event_label: str
    bracket_label: str
    corrects: str | None = Field(
        description=(
            "The OPEN Code of the match this one corrects, only when the "
            "player played in that match too; null otherwise."
        )
    )


class _RatingDetail(Schema):
    """The engine's detail and versions behind a rating, as stored."""

    rd: float
    matches_played: int
    last_played: date | None
    calculated_as_of: date | None
    live_updates_since_recalculation: int
    config_version: str
    params_version: str | None = Field(
        description="The published parameter set label; null when it is not one."
    )
    parameter_fingerprint: str
    engine_version: str


class ExportRatingOut(RatingOut, _RatingDetail):
    """A current rating, with its reliability and ``demonstration: true``,
    plus the stored detail and versions. The player's own data, so
    ``matches_played``, ``last_played``, and ``reliability_path`` are given
    in every format (the path is null until the rating has one)."""

    matches_played: int
    last_played: date | None


class ExportRatingHistoryItemOut(RatingHistoryItemOut, _RatingDetail):
    """A rating change, with its reliability and ``demonstration: true``,
    plus the stored detail. The player's own data, so ``match`` always
    names the causing match, whatever its format or status."""

    match: str | None = Field(description="The causing match's OPEN Code.")
    delta: float | None = Field(
        description=f"The change a live update made. {SHOWN_CHANGE} {SHOWN_CHANGE_NULL}"
    )


class ExportNotificationOut(Schema):
    """One in-app notification (ADR 0075)."""

    kind: str
    match: str | None = Field(
        description="The Match's OPEN Code, or null for a data export notice."
    )
    created_at: datetime
    read_at: datetime | None


class ExportPushSubscriptionOut(Schema):
    """One device's push subscription (ADR 0075): only its push service's
    host and its times, never the endpoint or the keys."""

    service_host: str
    created_at: datetime
    last_used_at: datetime


class AuditActor(StrEnum):
    """Who acted, without naming another Account."""

    YOU = "you"
    STAFF = "staff"
    OTHER = "other"
    SYSTEM = "system"


class ExportAuditEventOut(Schema):
    """One Audit Event about the Account's own records, or that it made.

    ``before`` and ``after`` appear only when the target is one of the
    Account's own records (the Account, its Player and privacy row, its
    ratings, and its agreement rows), without row ids. The rating in a
    ``rating.change`` event is the one shown to you. The reason is
    never included.
    """

    action: str
    at: datetime
    target_type: str = Field(description="The target's model, as app.model.")
    target_code: str | None = Field(
        description="The target's OPEN Code, or null when it has none."
    )
    actor: AuditActor
    before: JsonValue = None
    after: JsonValue = None


class DataExportOut(Schema):
    """A copy of the data OPEN holds about the signed-in Account.

    Player sections are null or empty for an Account with no Player. Other
    players appear only as match responses show them. Every rating carries
    its reliability and ``demonstration: true``.
    """

    format_version: Literal["7"]
    generated_at: datetime
    account: ExportAccountOut
    email_addresses: list[ExportEmailAddressOut]
    sessions: list[ExportSessionOut]
    mfa_methods: list[ExportMFAMethodOut]
    connected_providers: list[ExportConnectedProviderOut]
    agreements: list[ExportAgreementOut]
    profile: MyPlayerOut | None
    profile_picture: ExportProfilePictureOut | None = Field(
        description=(
            "The player's own profile picture, while they have one; null otherwise."
        )
    )
    signup_hold: ExportSignupHoldOut | None = Field(
        description=(
            "The details given at signup while the Account has no Player "
            "made from them yet; null otherwise."
        )
    )
    matches: list[ExportMatchOut]
    confirmations: list[ExportConfirmationOut]
    vouches: list[ExportVouchOut]
    void_disputes: list[ExportVoidDisputeOut]
    submitted_matches: list[ExportSubmittedMatchOut]
    submission_batches: list[ExportSubmissionBatchOut]
    ratings: dict[RatingFormat, ExportRatingOut]
    rating_history: list[ExportRatingHistoryItemOut]
    organizer_memberships: list[OrganizerMembershipOut]
    club_memberships: list[ExportClubMembershipOut]
    club_roles: list[ExportClubRoleOut]
    organizer_reports: list[ExportOrganizerReportOut]
    club_reports: list[ExportClubReportOut]
    club_picture_reports: list[ExportClubPictureReportOut]
    picture_reports: list[ExportPictureReportOut]
    organizer_verification_requests: list[ExportVerificationRequestOut]
    partner_applications: list[ExportPartnerApplicationOut]
    platform_player_links: list[ExportPlatformPlayerLinkOut]
    oauth: list[ExportOAuthRecordOut]
    link_consents: list[ExportLinkConsentOut]
    linked_apps: list[ExportLinkedAppOut]
    notifications: list[ExportNotificationOut]
    push_subscriptions: list[ExportPushSubscriptionOut]
    audit_events: list[ExportAuditEventOut]
