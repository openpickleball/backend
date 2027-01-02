"""The API's request and response schemas for self-serve Partner
Applications (#430), Organizer Application Grants (#231), and Club
Application Grants (#556).

No schema carries a row id. An application is named by its
``client_id``, its owning Organizer by its OPEN Code. Only the
registration's answer and the rotation's answer (#118) hold a client
secret, once; no other schema does, and none names who reviewed the application or a pending first
approval. Unknown keys are refused. Validation messages are fixed text
and never repeat the submitted value.
"""

from datetime import datetime
from typing import Any

from ninja import Field, Schema
from pydantic import ConfigDict, field_validator
from pydantic_core import PydanticCustomError

from apps.accounts.validators import EMAIL_MAX_LENGTH
from apps.clubs.invites import InvalidInviteEmail, normalized_invite_email
from apps.clubs.verification_requests import NOTE_ALLOWED, has_refused_characters
from apps.partners.grants import (
    UNKNOWN_APPLICATION_MESSAGE,
    ApplicationStatus,
    Relation,
)
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    CARD_ORIGINS_MAX,
    NAME_MAX_LENGTH,
    NO_SCOPE_SET,
    ORGANIZER_UNKNOWN,
    PURPOSE_MAX_LENGTH,
    REDIRECT_URIS_MAX,
    card_origin,
    is_client_id,
    redirect_uri,
)
from apps.partners.scopes import GRANTED_SCOPE_SETS, ScopeSet
from apps.public_ids.codes import CodeType, normalize

_TEXT = "Enter text."
_NAME_REQUIRED = "Enter a name."
_NAME_TOO_LONG = f"Keep the name to {NAME_MAX_LENGTH} characters or fewer."
_PURPOSE_REQUIRED = "Say what the application is for."
_PURPOSE_TOO_LONG = f"Keep the purpose to {PURPOSE_MAX_LENGTH} characters or fewer."
_CONTROL_CHARACTER = "Remove control or invalid characters."
_REDIRECT_URIS = (
    f"Give at most {REDIRECT_URIS_MAX} redirect URIs as a list of https links."
)
_BAD_REDIRECT_URI = "Give an https redirect URI with no fragment."
_REDIRECT_TWICE = "Name each redirect URI once."
_CARD_ORIGINS = f"Give at most {CARD_ORIGINS_MAX} card origins as a list."
_BAD_CARD_ORIGIN = (
    "Give each card origin as https://, a host, and an optional port, "
    "with nothing after it."
)
_ORIGIN_TWICE = "Name each card origin once."
_SHARING_RULES = "Accept the sharing rules to register an application."


def _scope_set(value: object) -> ScopeSet:
    if not isinstance(value, str) or value not in GRANTED_SCOPE_SETS:
        raise PydanticCustomError("invalid_choice", NO_SCOPE_SET)
    return ScopeSet(value)


def _text(
    value: object,
    *,
    required: str,
    too_long: str,
    max_length: int,
    allowed: frozenset[str] = frozenset(),
) -> str:
    if not isinstance(value, str):
        raise PydanticCustomError("string_type", _TEXT)
    value = value.strip()
    if not value:
        raise PydanticCustomError("required", required)
    if len(value) > max_length:
        raise PydanticCustomError("too_long", too_long)
    if has_refused_characters(value, allowed):
        raise PydanticCustomError("invalid_characters", _CONTROL_CHARACTER)
    return value


def _origins(value: object) -> list[str]:
    if not isinstance(value, list) or len(value) > CARD_ORIGINS_MAX:
        raise PydanticCustomError("card_origins", _CARD_ORIGINS)
    origins = []
    for item in value:
        origin = card_origin(item)
        if origin is None:
            raise PydanticCustomError("invalid_origin", _BAD_CARD_ORIGIN)
        origins.append(origin)
    if len(set(origins)) != len(origins):
        raise PydanticCustomError("duplicate", _ORIGIN_TWICE)
    return origins


class PartnerApplicationRegisterIn(Schema):
    """A new Partner Application, owned by the signed-in Account.

    - ``name``: 1 to 255 characters after trimming, no control characters.
      Shown to OPEN staff, to you, and to members of an Organizer that
      owns or grants the application. Players see it when the
      application asks to link their account (the Log in with OPEN
      consent page), in their list of linked apps, and in their own data
      export. If the application submits matches with no Event, every
      signed-in player who can see one of them sees the name too. Do not
      use a person's name.
    - ``purpose``: what the application is for, 1 to 1000 characters,
      line breaks and tabs allowed. Moderators read it.
    - ``requested_scope_set``: ``read_only`` (read ratings, manage
      webhooks), ``results_only`` (submit matches and read them back), or
      ``submitter`` (both, and more). Approval grants it or a narrower
      one.
    - ``security_contact_email``: where OPEN writes about a security
      problem with the application.
    - ``redirect_uris``: optional, up to 10 https links with no fragment.
      Client credentials need none. Log in with OPEN needs at least one
      at its approval, every one https, and sends the player's browser
      only to one of them, matched as the exact string.
    - ``card_origins``: optional, the sites that may show your
      application's rating cards, up to 10 exact https origins such as
      ``https://club.example.org`` (a port is allowed, a path or a wildcard
      is not). You can change them later with ``set_partner_card_origins``.
    - ``organizer``: optional, the OPEN Code of a verified Organizer you
      are an admin of, which then owns the application. Without one the
      application is a platform, which acts only for Organizers that
      grant it, and needs two moderators to approve it.
    - ``sharing_rules_accepted``: must be ``true``: you accept OPEN's
      partner sharing rules (OPEN never shares a player's birth year and
      month, city or region, or picture, and never a player whose data was
      removed or whose Account is inactive. It shares a player's age and
      gender division only when that player allowed your application to see
      them through Log in with OPEN, to check event eligibility).
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=NAME_MAX_LENGTH)
    purpose: str = Field(max_length=PURPOSE_MAX_LENGTH)
    requested_scope_set: ScopeSet
    security_contact_email: str = Field(max_length=EMAIL_MAX_LENGTH)
    redirect_uris: list[str] = Field(default_factory=list)
    card_origins: list[str] = Field(default_factory=list)
    organizer: str | None = None
    sharing_rules_accepted: bool

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: object) -> str:
        return _text(
            value,
            required=_NAME_REQUIRED,
            too_long=_NAME_TOO_LONG,
            max_length=NAME_MAX_LENGTH,
        )

    @field_validator("purpose", mode="before")
    @classmethod
    def _purpose(cls, value: object) -> str:
        return _text(
            value,
            required=_PURPOSE_REQUIRED,
            too_long=_PURPOSE_TOO_LONG,
            max_length=PURPOSE_MAX_LENGTH,
            allowed=NOTE_ALLOWED,
        )

    @field_validator("requested_scope_set", mode="before")
    @classmethod
    def _requested(cls, value: object) -> ScopeSet:
        return _scope_set(value)

    @field_validator("security_contact_email", mode="before")
    @classmethod
    def _email(cls, value: object) -> str:
        if not isinstance(value, str):
            raise PydanticCustomError("string_type", _TEXT)
        try:
            return normalized_invite_email(value)
        except InvalidInviteEmail:
            raise PydanticCustomError(
                "invalid_email", str(InvalidInviteEmail())
            ) from None

    @field_validator("redirect_uris", mode="before")
    @classmethod
    def _redirect_uris(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > REDIRECT_URIS_MAX:
            raise PydanticCustomError("redirect_uris", _REDIRECT_URIS)
        uris = []
        for item in value:
            uri = redirect_uri(item)
            if uri is None:
                raise PydanticCustomError("invalid_link", _BAD_REDIRECT_URI)
            uris.append(uri)
        if len(set(uris)) != len(uris):
            raise PydanticCustomError("duplicate", _REDIRECT_TWICE)
        return uris

    @field_validator("card_origins", mode="before")
    @classmethod
    def _card_origins(cls, value: object) -> list[str]:
        return [] if value is None else _origins(value)

    @field_validator("organizer", mode="before")
    @classmethod
    def _organizer(cls, value: object) -> str | None:
        """The canonical code. A malformed one gets the same fixed text as
        an unknown one, or one you may not manage."""
        if value is None:
            return None
        code = normalize(value, CodeType.ORGANIZER) if isinstance(value, str) else None
        if code is None:
            raise PydanticCustomError("invalid", ORGANIZER_UNKNOWN)
        return code

    @field_validator("sharing_rules_accepted", mode="before")
    @classmethod
    def _sharing_rules(cls, value: object) -> bool:
        if value is not True:
            raise PydanticCustomError("sharing_rules", _SHARING_RULES)
        return True


class ProductionRequestIn(Schema):
    """A request for production access. ``requested_scope_set`` is
    optional: leave it out to ask for the Scope Set already requested, or
    give ``submitter`` to raise a ``read_only`` or ``results_only`` request
    (which goes back to review). The new set must hold every scope of the
    one already requested, so a request never narrows, or moves between
    ``read_only`` and ``results_only``."""

    model_config = ConfigDict(extra="forbid")

    requested_scope_set: ScopeSet | None = None

    @field_validator("requested_scope_set", mode="before")
    @classmethod
    def _requested(cls, value: object) -> ScopeSet | None:
        if value is None:
            return None
        return _scope_set(value)


class CardOriginsIn(Schema):
    """The sites that may show your application's rating cards, replacing
    the whole list: up to 10 exact https origins, such as
    ``https://club.example.org`` (a port is allowed, a path or a wildcard is
    not). An empty list lets no site show them."""

    model_config = ConfigDict(extra="forbid")

    card_origins: list[str]

    @field_validator("card_origins", mode="before")
    @classmethod
    def _card_origins(cls, value: object) -> list[str]:
        return _origins(value)


class PartnerApplicationOut(Schema):
    """One of your Partner Applications. Never its secret, who reviewed
    it, or a pending first approval.

    ``organizer`` is the owning Organizer's OPEN Code, or null for a
    platform. ``scope_set`` is the Scope Set it holds while approved
    (empty before). ``approved`` is true while it may get tokens:
    approved, not suspended, and not revoked. ``production_requested_at``
    is when you asked for production access, while that request is open
    (null otherwise). Tokens are issued only once a moderator approves it.
    ``previous_secret_expires_at`` is when the previous client secret
    stops working after you rotated the secret, or null when there is
    none or its overlap has ended. ``card_origins`` are the sites that may
    show its rating cards.
    """

    client_id: str
    name: str
    organizer: str | None
    purpose: str
    security_contact_email: str
    redirect_uris: list[str]
    card_origins: list[str]
    requested_scope_set: ScopeSet
    scope_set: ScopeSet
    approved: bool
    is_sandbox: bool
    sharing_rules_accepted_at: datetime | None
    production_requested_at: datetime | None
    approved_at: datetime | None
    suspended_at: datetime | None
    revoked_at: datetime | None
    created: datetime
    previous_secret_expires_at: datetime | None


class PartnerApplicationRegisteredOut(PartnerApplicationOut):
    """The new application, with its client secret. The secret is shown
    only here, once: store it now. OPEN keeps only its hash and cannot
    show it again."""

    client_secret: str


class PartnerClientSecretOut(Schema):
    """A rotated client secret. ``client_secret`` is the new secret,
    shown only here, once: store it now. OPEN keeps only its hash and
    cannot show it again. ``previous_secret_expires_at`` is when the old
    secret stops working, or null when it already has."""

    client_id: str
    client_secret: str
    previous_secret_expires_at: datetime | None


def application_out(
    application: PartnerApplication, organizer_code: str | None
) -> PartnerApplicationOut:
    """The answer for ``application``; ``organizer_code`` is its owning
    Organizer's OPEN Code."""
    return PartnerApplicationOut(**_fields(application, organizer_code))


def registered_out(
    application: PartnerApplication, organizer_code: str | None, secret: str
) -> PartnerApplicationRegisteredOut:
    """The registration's answer, with the raw secret shown once."""
    return PartnerApplicationRegisteredOut(
        **_fields(application, organizer_code), client_secret=secret
    )


def _fields(
    application: PartnerApplication, organizer_code: str | None
) -> dict[str, Any]:
    return {
        "client_id": application.client_id,
        "name": application.name,
        "organizer": organizer_code,
        "purpose": application.purpose,
        "security_contact_email": application.security_contact_email,
        "redirect_uris": application.redirect_uris.split(),
        "card_origins": application.card_origin_list,
        "requested_scope_set": application.requested_scope_set,
        "scope_set": application.scope_set,
        "approved": application.is_approved,
        "is_sandbox": application.is_sandbox,
        "sharing_rules_accepted_at": application.sharing_rules_accepted_at,
        "production_requested_at": application.production_requested_at,
        "approved_at": application.approved_at,
        "suspended_at": application.suspended_at,
        "revoked_at": application.revoked_at,
        "created": application.created,
        "previous_secret_expires_at": application.previous_secret_expires_at,
    }


class OrganizerApplicationOut(Schema):
    """A Partner Application that acts for the Organizer (#231).

    ``application`` is its client_id and ``name`` the name its owner gave
    it. ``relation`` is ``owner`` when the Organizer owns it and
    ``grant`` when the Organizer granted it an Organizer Application
    Grant; an application both owned and granted appears once for each.
    ``status`` says whether it may act now (#517). ``granted_at`` is when
    the grant was made, null for ``owner``.
    """

    application: str = Field(description="The application's client_id.")
    name: str
    relation: Relation
    status: ApplicationStatus = Field(
        description=(
            "`active`: approved and not suspended or revoked; it acts for "
            "the Organizer while the Organizer is verified, within its "
            "scopes. `pending`: it may not act yet: not approved, its "
            "approval was rejected, or it is still in the sandbox. "
            "`suspended`: approved, but suspended, by a moderator or because "
            "its owner is no longer an admin of the Organizer that owns it, "
            "so it may not act. `revoked`: "
            "revoked by a moderator; it never acts again. A suspended or "
            "revoked application stays listed, with its grant, until the "
            "grant is removed."
        )
    )
    granted_at: datetime | None


class ClubApplicationOut(Schema):
    """A Partner Application the Club lets name it on matches submitted
    directly, with no Event (#556).

    ``application`` is its client_id and ``name`` the name its owner gave
    it. ``status`` says whether it may act now, and ``granted_at`` is when
    the grant was made.
    """

    application: str = Field(description="The application's client_id.")
    name: str
    status: ApplicationStatus = Field(
        description=(
            "`active`: approved and not suspended or revoked; it names the "
            "Club while it is also approved to submit matches directly. "
            "`pending`: it may not act: not approved, or still in the "
            "sandbox. `suspended`: suspended, by a moderator or because its "
            "owner is no longer an admin of the Organizer that owns it, so "
            "it may not act. `revoked`: revoked by a moderator. The grant of one that "
            "may not act does nothing, and stays listed until it is removed."
        )
    )
    granted_at: datetime


class ApplicationGrantIn(Schema):
    """The application to grant, by its client_id (#231, #556). Any client_id
    that cannot be granted gets the same 422, which never says why."""

    model_config = ConfigDict(extra="forbid")

    application: str = Field(description="The application's client_id.")

    @field_validator("application", mode="before")
    @classmethod
    def _application(cls, value: object) -> str:
        # Refused before any query, with the text an unknown one gets.
        if not is_client_id(value):
            raise PydanticCustomError("invalid", UNKNOWN_APPLICATION_MESSAGE)
        assert isinstance(value, str)  # noqa: S101 - for mypy: is_client_id accepts only text
        return value


class PartnerClubOut(Schema):
    """A Club that lets your application name it on your direct matches
    (#654), by OPEN Code and name. ``granted_at`` is when the Club's admin
    granted it. The grant works only while your application is approved to
    submit directly and the Club is available."""

    club: str = Field(description="The Club's OPEN Code.")
    name: str = Field(description="The Club's name.")
    granted_at: datetime = Field(description="When the Club granted your app.")


class PartnerOrganizerOut(Schema):
    """An Organizer your application acts for (#231): one that owns it
    (``relation`` ``owner``) or granted it (``grant``), by OPEN Code.
    ``verified`` is whether the Organizer is verified now: only a
    verified Organizer's Events take your submissions. ``granted_at`` is
    when the grant was made, null for ``owner``."""

    organizer: str = Field(description="The Organizer's OPEN Code.")
    relation: Relation
    verified: bool
    granted_at: datetime | None
