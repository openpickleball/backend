"""The API's request and response schemas for Organizer Reports (#271),
the signed-in Account's own Organizer memberships (#301), Organizer
self-service (#229), and Club self-service (#230).

No schema here carries a row id, an email, or names the reporter: an
Organizer and a Club are named by their OPEN Codes and a member or Club
admin by its Player's OPEN Code. A Club grant list names the Organizer
by its OPEN Code only, never its name. Unknown keys are refused, so a report carries no free text.
Validation messages are fixed text and never repeat the submitted value.
"""

import unicodedata
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Final

from ninja import Field, Schema
from pydantic import ConfigDict, StrictBool, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from apps.accounts.validators import EMAIL_MAX_LENGTH
from apps.clubs.club_pictures import picture_shown, picture_url
from apps.clubs.invites import (
    InvalidInviteEmail,
    normalized_invite_email,
)
from apps.clubs.models import (
    CheckState,
    Club,
    ClubPictureReportReason,
    ClubReportReason,
    MemberRole,
    Organizer,
    OrganizerReportReason,
    SubmissionMethod,
)
from apps.clubs.trials import trial_progress
from apps.clubs.verification_requests import (
    CLUBS_MAX,
    EVENT_LINKS_MAX,
    EVENTS_PER_MONTH_MAX,
    LINK_MAX_LENGTH,
    MATCHES_PER_MONTH_MAX,
    NOTE_ALLOWED,
    NOTE_MAX_LENGTH,
    PLATFORM_NAME_MAX_LENGTH,
    has_refused_characters,
    https_link,
)
from apps.players.pictures import SIZES
from apps.public_ids.codes import CodeType, normalize

NAME_MAX_LENGTH: Final = 200
PLACE_MAX_LENGTH: Final = 100
_NAME_REQUIRED = "Enter a name."
_NAME_TOO_LONG = f"Keep the name to {NAME_MAX_LENGTH} characters or fewer."
_CONTROL_CHARACTER = "Remove control or invalid characters."
# Control characters and lone surrogates, as the models refuse them.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs"})
# The verification request form (#372). Fixed texts, never a value.
_EVENT_LINKS = f"Give 1 to {EVENT_LINKS_MAX} event listing links."
_BAD_LINK = f"Give an https link of at most {LINK_MAX_LENGTH} characters."
_METHOD = "Choose csv, platform, or own_integration."
_PLATFORM_REQUIRED = "Name the platform you will submit through."
_PLATFORM_REFUSED = "Name a platform only when you submit through one."
_PLATFORM_TOO_LONG = (
    f"Keep the platform name to {PLATFORM_NAME_MAX_LENGTH} characters or fewer."
)
_NOTE_TOO_LONG = f"Keep the note to {NOTE_MAX_LENGTH} characters or fewer."
_CLUBS_TOO_MANY = f"Name at most {CLUBS_MAX} clubs."
_CLUBS_NOT_A_LIST = "Give the clubs as a list of club codes."
_CLUB_UNKNOWN = "Choose an existing club."
_CLUB_TWICE = "Name each club once."
_ATTESTATION = "Confirm this to send the request."


def _has_refused(value: str, allowed: frozenset[str] = frozenset()) -> bool:
    return any(
        unicodedata.category(char) in _REFUSED_CATEGORIES and char not in allowed
        for char in value
    )


def _place(label: str) -> Callable[[object], str]:
    """A check for a Club's city or region: text of at most
    ``PLACE_MAX_LENGTH`` characters after trimming, empty allowed, with no
    control characters. ``label`` names the field in the fixed text."""
    too_long = f"Keep the {label} to {PLACE_MAX_LENGTH} characters or fewer."

    def check(value: object) -> str:
        if not isinstance(value, str):
            raise PydanticCustomError("string_type", "Enter text.")
        value = value.strip()
        if len(value) > PLACE_MAX_LENGTH:
            raise PydanticCustomError("too_long", too_long)
        if _has_refused(value):
            raise PydanticCustomError("invalid_characters", _CONTROL_CHARACTER)
        return value

    return check


_city_text = _place("city")
_region_text = _place("region")


def _invite_email(value: object) -> str:
    if not isinstance(value, str):
        raise PydanticCustomError("string_type", "Enter text.")
    try:
        return normalized_invite_email(value)
    except InvalidInviteEmail:
        raise PydanticCustomError("invalid_email", str(InvalidInviteEmail())) from None


def _organizer_name(value: object) -> str:
    if not isinstance(value, str):
        raise PydanticCustomError("string_type", "Enter text.")
    value = value.strip()
    if not value:
        raise PydanticCustomError("required", _NAME_REQUIRED)
    if len(value) > NAME_MAX_LENGTH:
        raise PydanticCustomError("too_long", _NAME_TOO_LONG)
    if _has_refused(value):
        raise PydanticCustomError("invalid_characters", _CONTROL_CHARACTER)
    return value


class OrganizerReportIn(Schema):
    """A report of a verified Organizer to OPEN Moderators.

    ``reason`` is one of the listed reasons. There is no free text.
    """

    model_config = ConfigDict(extra="forbid")

    reason: OrganizerReportReason


class OrganizerReportOut(Schema):
    """The report just made: the Organizer's OPEN Code, the reason, and
    when it was made. It never names the reporter."""

    organizer: str
    reason: OrganizerReportReason
    created_at: datetime


class OrganizerTrialOut(Schema):
    """Where an Organizer's trial stands (#371, ADR 0064).

    ``confirmed_matches`` is how many of its trial matches are confirmed
    (by players on both teams, or released by a moderator), out of
    ``matches_required``. ``earliest_end`` is the soonest date (UTC) the
    trial can end on its days alone; it also needs the matches, and no
    open dispute or possible duplicate hold on the Organizer's matches.
    """

    confirmed_matches: int
    matches_required: int
    earliest_end: date

    @classmethod
    def for_organizer(cls, organizer: Organizer) -> "OrganizerTrialOut | None":
        """The trial's progress while ``organizer`` is in its trial, else None."""
        progress = trial_progress(organizer)
        if not progress.in_trial or progress.earliest_end is None:
            return None
        return cls(
            confirmed_matches=progress.confirmed_matches,
            matches_required=progress.matches_required,
            earliest_end=progress.earliest_end.astimezone(UTC).date(),
        )


class OrganizerMembershipOut(Schema):
    """One of the signed-in Account's own Organizer memberships.

    ``organizer`` is the Organizer's OPEN Code, the value
    ``EventCreateIn.organizer`` takes. ``name`` is the Organizer's name,
    shown only to its own members. ``verified`` says whether the Organizer
    is verified; it does not say whether the Account may act for it now
    (Organizer authority also needs MFA, ADR 0043).
    ``verification_requested`` says whether a request that moderators
    verify it is open (#229). ``role`` is the Account's own role there.
    ``in_trial`` says whether the verified Organizer is in its trial
    (#371, ADR 0064): its matches count only once a player on each team
    confirms them. ``trial`` is the trial's progress while it lasts, else
    null. ``listed`` says whether an admin has listed the Organizer on
    the public listing on openpb.org (#539); the listing shows it only
    while it is also verified. It names no other member.
    """

    organizer: str
    name: str
    verified: bool
    verification_requested: bool
    role: MemberRole
    in_trial: bool
    trial: OrganizerTrialOut | None
    listed: bool


class OrganizerListingIn(Schema):
    """Turn the Organizer's public listing on openpb.org on or off (#539).

    ``listed`` is a JSON boolean. Turning it on shows the Organizer's
    name and OPEN Code to anyone while it is verified.
    """

    model_config = ConfigDict(extra="forbid")

    listed: StrictBool


class ListedOrganizerOut(Schema):
    """One Organizer on the public listing (#539, ADR 0124).

    ``organizer`` is its OPEN Code and ``name`` its name. It holds nothing
    else: no member, match count, verification evidence, or trial.
    """

    organizer: str
    name: str


class OrganizerCreateIn(Schema):
    """A new Organizer. ``name`` is 1 to 200 characters after trimming,
    with no control characters. It may be a person's name: it is shown
    only to the Organizer's members and staff."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=NAME_MAX_LENGTH)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: object) -> str:
        return _organizer_name(value)


class OrganizerUpdateIn(Schema):
    """A new name for an Organizer, with the create's rules."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=NAME_MAX_LENGTH)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: object) -> str:
        return _organizer_name(value)


class OrganizerInviteIn(Schema):
    """An invite of an email address to act for the Organizer as ``role``."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=EMAIL_MAX_LENGTH)
    role: MemberRole

    @field_validator("email", mode="before")
    @classmethod
    def _email(cls, value: object) -> str:
        return _invite_email(value)


class OrganizerInviteSentOut(Schema):
    """The same answer for every accepted invite request: it never says
    whether the address has an Account, is a member, or was invited."""

    message: str


class OrganizerInviteOut(Schema):
    """One open invite to an Organizer, as its admins see it.

    ``invite`` names it for ``cancel_organizer_invite``. ``invited_by`` is
    the sender's Player's OPEN Code and ``invited_by_name`` that Player's
    display name; each is null when there is none, and the name also when
    the Account is inactive. ``you`` marks an invite you sent. Never the
    invited address.
    """

    invite: str
    role: MemberRole
    invited_by: str | None
    invited_by_name: str | None
    you: bool
    created_at: datetime
    expires_at: datetime


class OrganizerInviteAcceptIn(Schema):
    """The key from the invite email's link."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        description=(
            "The key from the link in the invite email. A key longer than "
            "128 characters gets the same 404 as an unknown one."
        ),
    )


class OrganizerMemberOut(Schema):
    """One member of an Organizer, as its admins see it.

    ``player`` is the member's Player's OPEN Code (the value the member
    operations take), or null when the Account has no Player.
    ``display_name`` is that Player's display name, or null when there is
    none or the Account is inactive. ``you`` marks the signed-in Account.
    Never an email.
    """

    player: str | None
    display_name: str | None
    role: MemberRole
    you: bool


class OrganizerMemberRoleIn(Schema):
    """A member's new role."""

    model_config = ConfigDict(extra="forbid")

    role: MemberRole


def _link(value: object) -> str:
    link = https_link(value)
    if link is None:
        raise PydanticCustomError("invalid_link", _BAD_LINK)
    return link


def _whole_number(maximum: int) -> Callable[[object], int]:
    """A check for a whole number from 0 to ``maximum``: a JSON integer,
    never a boolean, a string, or a fraction."""
    message = f"Give a whole number from 0 to {maximum}."

    def check(value: object) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= maximum
        ):
            raise PydanticCustomError("whole_number", message)
        return value

    return check


_events_per_month = _whole_number(EVENTS_PER_MONTH_MAX)
_matches_per_month = _whole_number(MATCHES_PER_MONTH_MAX)


class OrganizerVerificationRequestIn(Schema):
    """A request that moderators verify the Organizer (#372, ADR 0064).
    Moderators see it, the Organizer's admins read the open request's
    form back (#470), and the submitting admin gets it in their own data
    export; no one else does. It never asks for a phone number, a street
    address, an ID document, or payment.

    - ``website``: optional, an ``https`` link to the Organizer's public
      website or social page (empty means none).
    - ``event_links``: 1 to 5 ``https`` links to public event listings,
      past or upcoming. A link has an ASCII host (give an
      internationalized one in its punycode form, ``xn--``), no user name
      or password, and no whitespace or control, format, or separator
      character anywhere.
    - ``events_per_month``, ``matches_per_month``: expected numbers, 0 to
      1000 and 0 to 100000.
    - ``submission_method``: ``csv``, ``platform``, or
      ``own_integration``; ``platform_name`` (1 to 100 characters) only
      with ``platform``.
    - ``clubs``: a list of up to 20 OPEN Codes of the Clubs it runs events for,
      each named once and existing. A named Club's grant to the
      Organizer is evidence for verification.
    - ``note``: optional, at most 1000 characters, line breaks and tabs
      allowed.
    - ``attests_honest_results``, ``attests_void_and_unverify``: each must
      be ``true``.
    - ``attests_no_players_under_13``: deprecated and ignored (#674).
      Leave it out.
    """

    model_config = ConfigDict(extra="forbid")

    website: str | None = None
    event_links: list[str]
    events_per_month: int
    matches_per_month: int
    submission_method: SubmissionMethod
    platform_name: str = Field(default="", validate_default=True)
    clubs: list[str] = Field(default_factory=list)
    note: str = ""
    attests_honest_results: bool
    attests_void_and_unverify: bool
    # No longer asked (#674). Declared only so that an app that still sends
    # it is not refused by extra="forbid". Any value is accepted, and nothing
    # may read it.
    attests_no_players_under_13: Any = Field(
        default=None,
        deprecated=True,
        description="Deprecated and ignored, whatever its value. Leave it out.",
    )

    @field_validator("website", mode="before")
    @classmethod
    def _website(cls, value: object) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return ""
        return _link(value)

    @field_validator("event_links", mode="before")
    @classmethod
    def _event_links(cls, value: object) -> list[str]:
        if not isinstance(value, list) or not 1 <= len(value) <= EVENT_LINKS_MAX:
            raise PydanticCustomError("event_links", _EVENT_LINKS)
        return [_link(item) for item in value]

    @field_validator("events_per_month", mode="before")
    @classmethod
    def _events(cls, value: object) -> int:
        return _events_per_month(value)

    @field_validator("matches_per_month", mode="before")
    @classmethod
    def _matches(cls, value: object) -> int:
        return _matches_per_month(value)

    @field_validator("submission_method", mode="before")
    @classmethod
    def _method(cls, value: object) -> SubmissionMethod:
        if not isinstance(value, str) or value not in SubmissionMethod.values:
            raise PydanticCustomError("invalid_choice", _METHOD)
        return SubmissionMethod(value)

    @field_validator("platform_name", mode="before")
    @classmethod
    def _platform_name(cls, value: object, info: ValidationInfo) -> str:
        if not isinstance(value, str):
            raise PydanticCustomError("string_type", "Enter text.")
        value = value.strip()
        method = info.data.get("submission_method")
        if method is None:
            # The method is invalid: its own error says so.
            return value
        if method != SubmissionMethod.PLATFORM:
            if value:
                raise PydanticCustomError("platform_name", _PLATFORM_REFUSED)
            return value
        if not value:
            raise PydanticCustomError("required", _PLATFORM_REQUIRED)
        if len(value) > PLATFORM_NAME_MAX_LENGTH:
            raise PydanticCustomError("too_long", _PLATFORM_TOO_LONG)
        if has_refused_characters(value):
            raise PydanticCustomError("invalid_characters", _CONTROL_CHARACTER)
        return value

    @field_validator("clubs", mode="before")
    @classmethod
    def _clubs(cls, value: object) -> list[str]:
        """Canonical Club codes. A malformed one gets the same fixed text
        as an unknown one (the operation checks that they exist)."""
        if value is None:
            return []
        if not isinstance(value, list):
            raise PydanticCustomError("list_type", _CLUBS_NOT_A_LIST)
        if len(value) > CLUBS_MAX:
            raise PydanticCustomError("clubs", _CLUBS_TOO_MANY)
        codes = []
        for item in value:
            code = normalize(item, CodeType.CLUB) if isinstance(item, str) else None
            if code is None:
                raise PydanticCustomError("invalid", _CLUB_UNKNOWN)
            codes.append(code)
        if len(set(codes)) != len(codes):
            raise PydanticCustomError("duplicate", _CLUB_TWICE)
        return codes

    @field_validator("note", mode="before")
    @classmethod
    def _note(cls, value: object) -> str:
        if not isinstance(value, str):
            raise PydanticCustomError("string_type", "Enter text.")
        value = value.strip()
        if len(value) > NOTE_MAX_LENGTH:
            raise PydanticCustomError("too_long", _NOTE_TOO_LONG)
        if has_refused_characters(value, NOTE_ALLOWED):
            raise PydanticCustomError("invalid_characters", _CONTROL_CHARACTER)
        return value

    @field_validator(
        "attests_honest_results",
        "attests_void_and_unverify",
        mode="before",
    )
    @classmethod
    def _attests(cls, value: object) -> bool:
        if value is not True:
            raise PydanticCustomError("attestation", _ATTESTATION)
        return True


class OrganizerVerificationRequestOut(Schema):
    """The request just made: the Organizer's OPEN Code and when. Nothing
    of the form is repeated."""

    organizer: str
    created_at: datetime


class OrganizerVerificationQuestionOut(Schema):
    """A moderator's open question about the request (#394): the note the
    moderator wrote, when it was asked, and when the time to answer ends
    (``answer_by``). To answer, update the request's form with
    ``update_organizer_verification_request`` before ``answer_by``;
    otherwise the request closes."""

    note: str
    asked_at: datetime
    answer_by: datetime


class OrganizerVerificationFormOut(Schema):
    """The open request's form as it stands now (#470). The field names
    are ``OrganizerVerificationRequestIn``'s, so the app can send it back
    with ``update_organizer_verification_request``. ``website`` is empty
    when there is none, and ``clubs`` holds the OPEN Codes of the named
    Clubs that exist and are available now, in the order given (a Club deleted
    since, or one whose page an OPEN moderator took down, is left out, so the
    form sent back unchanged passes the Club check).
    ``events_per_month``, ``matches_per_month``, and ``submission_method``
    are null only on a request stored without them (none made through
    this API)."""

    website: str
    event_links: list[str]
    events_per_month: int | None
    matches_per_month: int | None
    submission_method: SubmissionMethod | None
    platform_name: str
    clubs: list[str]
    note: str
    attests_honest_results: bool
    attests_void_and_unverify: bool


class OrganizerVerificationChecksOut(Schema):
    """The open request's form, its domain token, and its automated check
    states (#373, #470), for the Organizer's admins. To prove it controls
    its website's domain, the Organizer publishes ``expected_value``
    either as a DNS TXT record named ``dns_record_name`` in front of its
    website's host (``website_host``: for ``https://example.com``, the
    record ``_open-verification.example.com``) or as a line of the file
    at ``well_known_path`` on that host. ``has_website`` says whether the
    form names a website: without one the domain check never runs.
    ``website_host`` is the stored website's host, lowercased and without
    a trailing dot, null when there is no website, the scheme is not
    https, or the host is an IP address; it is not a promise that the
    domain check accepts it. Each check is ``not_run``,
    ``passed``, or ``failed``, with when it last ran (null until then).
    No check verifies the Organizer: a moderator decides. The per-link
    results are never shown. ``question`` is a moderator's open question
    (#394), null when none is open."""

    organizer: str
    created_at: datetime
    form: OrganizerVerificationFormOut
    has_website: bool
    website_host: str | None
    domain_token: str
    dns_record_name: str
    well_known_path: str
    expected_value: str
    domain_check: CheckState
    domain_checked_at: datetime | None
    listing_check: CheckState
    listings_checked_at: datetime | None
    question: OrganizerVerificationQuestionOut | None


class ClubPictureOut(Schema):
    """A Club's picture: the addresses of its two sizes, square WebP.

    Each is an API route that needs sign-in and changes with every new
    picture. It answers 404 once the picture is replaced or removed.
    """

    small: str = Field(description="The 128 pixel picture.")
    large: str = Field(description="The 512 pixel picture.")


def club_picture_out(club: Club) -> ClubPictureOut | None:
    """The addresses of ``club``'s picture, or None. For an Account that may
    read the Club."""
    if not picture_shown(club):
        return None
    return ClubPictureOut(
        small=picture_url(club, SIZES[0]), large=picture_url(club, SIZES[1])
    )


class ClubOut(Schema):
    """A Club's public profile: its OPEN Code (``club``), name, city,
    region, and picture. Any signed-in Account may read it, and only its own
    admins a taken-down one. Never a row id or an admin."""

    club: str
    name: str
    city: str
    region: str
    taken_down: bool = Field(
        description=(
            "Whether OPEN moderators took the club down. Only its own admins "
            "ever see true: for anyone else a taken-down club is not found."
        )
    )
    picture: ClubPictureOut | None = Field(
        description="The club's picture; null when it has none."
    )


class ClubPageOut(ClubOut):
    """A Club's page: its public profile, how many members its list has, and
    whether the viewer is one (#884)."""

    member_count: int = Field(
        description=(
            "How many players the club's member list has, the same for every viewer."
        )
    )
    is_member: bool = Field(
        description=(
            "Whether you, the signed-in player, are in this club, whatever "
            "your privacy settings."
        )
    )


class ClubCreateIn(Schema):
    """A new Club. ``name`` is 1 to 200 characters after trimming;
    ``city`` and ``region`` are optional, at most 100 characters each.
    None has control characters. A Club is a place or group, not a
    person: its profile is shown to any signed-in Account."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=NAME_MAX_LENGTH)
    city: str = Field("", max_length=PLACE_MAX_LENGTH)
    region: str = Field("", max_length=PLACE_MAX_LENGTH)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: object) -> str:
        return _organizer_name(value)

    @field_validator("city", mode="before")
    @classmethod
    def _city(cls, value: object) -> str:
        return _city_text(value)

    @field_validator("region", mode="before")
    @classmethod
    def _region(cls, value: object) -> str:
        return _region_text(value)


class ClubUpdateIn(Schema):
    """The profile fields to change, with the create's rules. A field left
    out or null is not changed; an empty body changes nothing. ``city``
    and ``region`` may be set to an empty string; ``name`` may not."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, max_length=NAME_MAX_LENGTH)
    city: str | None = Field(None, max_length=PLACE_MAX_LENGTH)
    region: str | None = Field(None, max_length=PLACE_MAX_LENGTH)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: object) -> str | None:
        return None if value is None else _organizer_name(value)

    @field_validator("city", mode="before")
    @classmethod
    def _city(cls, value: object) -> str | None:
        return None if value is None else _city_text(value)

    @field_validator("region", mode="before")
    @classmethod
    def _region(cls, value: object) -> str | None:
        return None if value is None else _region_text(value)


class ClubReportIn(Schema):
    """A report of a Club to OPEN Moderators.

    ``reason`` is one of the listed reasons. There is no free text.
    """

    model_config = ConfigDict(extra="forbid")

    reason: ClubReportReason


class ClubReportOut(Schema):
    """The report just made: the Club's OPEN Code, the reason, and when it
    was made. It never names the reporter."""

    club: str
    reason: ClubReportReason
    created_at: datetime


class ClubPictureReportIn(Schema):
    """A report of a Club's picture to OPEN Moderators.

    ``reason`` is one of the listed reasons. ``shows_a_person`` is for a
    picture with somebody in it who should not be. There is no free text.
    """

    model_config = ConfigDict(extra="forbid")

    reason: ClubPictureReportReason


class ClubPictureReportOut(Schema):
    """The report just made: the Club's OPEN Code, the reason, and when it
    was made. It never names the reporter."""

    club: str
    reason: ClubPictureReportReason
    created_at: datetime


class ClubInviteIn(Schema):
    """An invite of an email address to be an admin of the Club."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=EMAIL_MAX_LENGTH)

    @field_validator("email", mode="before")
    @classmethod
    def _email(cls, value: object) -> str:
        return _invite_email(value)


class ClubInviteSentOut(Schema):
    """The same answer for every accepted Club invite request: it never
    says whether the address has an Account, is an admin, or was
    invited."""

    message: str


class ClubInviteAcceptIn(OrganizerInviteAcceptIn):
    """The key from the Club invite email's link."""


class ClubInviteOut(Schema):
    """One open invite to be an admin of a Club, as its admins see it.

    ``invite`` names it for ``cancel_club_invite``. ``invited_by`` is the
    sender's Player's OPEN Code and ``invited_by_name`` that Player's
    display name; each is null when there is none, and the name also when
    the Account is inactive. ``you`` marks an invite you sent. Never the
    invited address.
    """

    invite: str
    invited_by: str | None
    invited_by_name: str | None
    you: bool
    created_at: datetime
    expires_at: datetime


class ClubAdminOut(Schema):
    """One admin of a Club, as its admins see it.

    ``player`` is the admin's Player's OPEN Code (the value the remove
    operation takes), or null when the Account has no Player.
    ``display_name`` is that Player's display name, or null when there is
    none or the Account is inactive. ``you`` marks the signed-in Account.
    Never an email.
    """

    player: str | None
    display_name: str | None
    you: bool


class ClubOrganizerGrantIn(Schema):
    """The Organizer to allow, by its OPEN Code, in any case, with or
    without hyphens. An unknown or malformed code gets the same 404 as an
    unknown Club."""

    model_config = ConfigDict(extra="forbid")

    organizer: str


class ClubOrganizerGrantOut(Schema):
    """An Organizer the Club allows to name it: the Organizer's OPEN Code
    and when the Club allowed it. Never the Organizer's name, which may be
    a person's."""

    organizer: str
    created_at: datetime


class OrganizerClubGrantOut(Schema):
    """A Club that allows the Organizer to name it, as the Organizer's
    members see it: the Club's OPEN Code, name, city, and region,
    and when it allowed it."""

    club: str
    name: str
    city: str
    region: str
    created_at: datetime
