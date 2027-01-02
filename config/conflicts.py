"""The stable codes of every 409 the API returns (#470, ADR 0102).

Every 409 under /api/v1/ carries one ``ConflictCode`` in
``ErrorResponse.code``, with its fixed message. A view raises
``Conflict(code, message)``; a service's own conflict exception carries
a ``code`` that the view passes on. The two codes that existed before
are kept stable: a match's ``MatchStateError`` is ``conflict`` and a
``DuplicateMatchError`` ``duplicate_match`` (``config/api_errors.py``).
``conflict`` is for ``MatchStateError`` only; every other 409 has its
own code.

Each operation that declares a 409 documents its codes with
``conflict_responses()`` in its ``openapi_extra``: an ``x-error-codes``
list on the 409 response. Building the document (``config/api.py``)
refuses a 409 without known codes, codes without a 409, and a 409 with
another schema, and adds each code's description to the 409's.

This module imports nothing from ``apps``, so any service may import it.
"""

import copy
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Final

from ninja.errors import HttpError

CONFLICT_STATUS: Final = 409
ERROR_CODES_KEY: Final = "x-error-codes"


class ConflictCode(StrEnum):
    """One code for each distinct reason a change is refused with 409."""

    CREATE_LIMIT = "create_limit"
    CLUB_TAKEN_DOWN = "club_taken_down"
    CLUB_LIMIT = "club_limit"
    NAME_LOCKED = "name_locked"
    OPEN_INVITES_LIMIT = "open_invites_limit"
    ALREADY_MEMBER = "already_member"
    ALREADY_ADMIN = "already_admin"
    LAST_ADMIN = "last_admin"
    ADMIN_ACCOUNT_REFUSED = "admin_account_refused"
    ALREADY_GRANTED = "already_granted"
    ALREADY_VERIFIED = "already_verified"
    REQUEST_OPEN = "request_open"
    NO_OPEN_QUESTION = "no_open_question"
    REPORT_OPEN = "report_open"
    PICTURE_REPORT_EXISTS = "picture_report_exists"
    PICTURE_UPLOAD_BLOCKED = "picture_upload_blocked"
    STAFF_DELETION = "staff_deletion"
    EVENT_LOCKED = "event_locked"
    EVENT_PROTECTED = "event_protected"
    EVENT_NOT_SAVED = "event_not_saved"
    PUSH_OFF = "push_off"
    LINK_EXISTS = "link_exists"
    PLATFORM_LINK_TAKEN = "platform_link_taken"
    APPLICATION_REVOKED = "application_revoked"
    APPLICATION_SUSPENDED = "application_suspended"
    SCOPE_SET_HELD = "scope_set_held"
    NOT_ORGANIZER_ADMIN = "not_organizer_admin"
    ORGANIZER_CHANGED = "organizer_changed"
    NO_PREVIOUS_SECRET = "no_previous_secret"  # noqa: S105 - an error code
    LISTING_UNVERIFIED = "listing_unverified"
    LISTING_AGE = "listing_age"
    ORGANIZER_TRIAL = "organizer_trial"
    ORGANIZER_HAS_EVENTS = "organizer_has_events"
    ORGANIZER_OWNS_APPLICATION = "organizer_owns_application"
    CHANGE_WINDOW_CLOSED = "change_window_closed"
    WEBHOOK_ENDPOINT_LIMIT = "webhook_endpoint_limit"
    WEBHOOK_ENDPOINT_OFF = "webhook_endpoint_off"
    WEBHOOK_EVENT_NOT_CHOSEN = "webhook_event_not_chosen"
    # Only a match's MatchStateError, whose code it was before ADR 0102.
    CONFLICT = "conflict"
    DUPLICATE_MATCH = "duplicate_match"


CONFLICT_DESCRIPTIONS: Final[Mapping[ConflictCode, str]] = {
    ConflictCode.CREATE_LIMIT: (
        "you already have as many of these as an Account may create or own."
    ),
    ConflictCode.NAME_LOCKED: (
        "the name cannot change now (a verified Organizer, or a Club that "
        "an Event or a match names, or whose name OPEN moderators set)."
    ),
    ConflictCode.CLUB_TAKEN_DOWN: "OPEN moderators took this Club down.",
    ConflictCode.CLUB_LIMIT: "you are already in as many Clubs as a player may be in.",
    ConflictCode.OPEN_INVITES_LIMIT: (
        "there are too many open invites. Cancel one, or wait until some are "
        "accepted or expire."
    ),
    ConflictCode.ALREADY_MEMBER: "you are already a member of this Organizer.",
    ConflictCode.ALREADY_ADMIN: "you are already an admin of this Club.",
    ConflictCode.LAST_ADMIN: (
        "the change would leave no admin with two-factor authentication."
    ),
    ConflictCode.ADMIN_ACCOUNT_REFUSED: (
        "the member's Account cannot be an admin (inactive, or its login "
        "address is not verified)."
    ),
    ConflictCode.ALREADY_GRANTED: (
        "the Club already allows this Organizer, the Organizer already owns "
        "or granted this partner application, or the Club already grants this "
        "partner application."
    ),
    ConflictCode.ALREADY_VERIFIED: "the Organizer is already verified.",
    ConflictCode.REQUEST_OPEN: "the Organizer already has an open request.",
    ConflictCode.NO_OPEN_QUESTION: (
        "no moderator question is open, so the request cannot be updated."
    ),
    ConflictCode.REPORT_OPEN: "your earlier report on this Organizer or Club is open.",
    ConflictCode.PICTURE_REPORT_EXISTS: (
        "your earlier report on this player's or Club's picture is open."
    ),
    ConflictCode.PICTURE_UPLOAD_BLOCKED: (
        "OPEN moderators do not let this Club upload a picture."
    ),
    ConflictCode.STAFF_DELETION: "a staff Account cannot be deleted here.",
    ConflictCode.EVENT_LOCKED: (
        "the Event's name and dates cannot change once a match names it."
    ),
    ConflictCode.EVENT_PROTECTED: "a match or an upload names the Event.",
    ConflictCode.EVENT_NOT_SAVED: (
        "the Event could not be saved; its Organizer or Club changed."
    ),
    ConflictCode.PUSH_OFF: "push notifications are off.",
    ConflictCode.LINK_EXISTS: (
        "the Organizer already links this platform player ID or this Player "
        "for the application."
    ),
    ConflictCode.PLATFORM_LINK_TAKEN: (
        "the player already links another platform player ID for your "
        "application, or another player links this one."
    ),
    ConflictCode.APPLICATION_REVOKED: "the application is revoked.",
    ConflictCode.APPLICATION_SUSPENDED: "the application is suspended.",
    ConflictCode.SCOPE_SET_HELD: (
        "the application already holds the Scope Set it asks for."
    ),
    ConflictCode.NOT_ORGANIZER_ADMIN: (
        "you no longer administer the application's owning Organizer."
    ),
    ConflictCode.ORGANIZER_CHANGED: (
        "the application's Organizer changed while you asked; try again."
    ),
    ConflictCode.NO_PREVIOUS_SECRET: (
        "the application has no previous client secret that still works."
    ),
    ConflictCode.LISTING_UNVERIFIED: (
        "only a verified Organizer can be listed on openpb.org."
    ),
    ConflictCode.LISTING_AGE: (
        "only an admin aged 18 or older can list the Organizer on openpb.org."
    ),
    ConflictCode.ORGANIZER_TRIAL: (
        "the organizer is in its trial, or the match was recorded during it."
    ),
    ConflictCode.ORGANIZER_HAS_EVENTS: "the Organizer has an Event.",
    ConflictCode.ORGANIZER_OWNS_APPLICATION: (
        "the Organizer owns a partner application."
    ),
    ConflictCode.CHANGE_WINDOW_CLOSED: (
        "the Event ended more than 30 days ago, so its matches cannot change."
    ),
    ConflictCode.WEBHOOK_ENDPOINT_LIMIT: (
        "your application already has as many webhook endpoints as it may keep."
    ),
    ConflictCode.WEBHOOK_ENDPOINT_OFF: (
        "the webhook endpoint is off, so it gets no event."
    ),
    ConflictCode.WEBHOOK_EVENT_NOT_CHOSEN: (
        "the webhook endpoint did not ask for this type of event."
    ),
    ConflictCode.CONFLICT: (
        "the match does not allow this change now. Its status can be the cause. "
        "So can a trial period: an application in one changes no match it sent "
        "with no Event. An application's vouch also gets it for a match its "
        "players decide. It never says which cause applied."
    ),
    ConflictCode.DUPLICATE_MATCH: (
        "the match repeats one already recorded, or its external ID does."
    ),
}


class Conflict(HttpError):
    """A 409 with a stable code and fixed text, never a submitted value."""

    def __init__(self, code: ConflictCode, message: str) -> None:
        super().__init__(CONFLICT_STATUS, message)
        self.code = code


def conflict_responses(
    *codes: ConflictCode, extra: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """An operation's ``openapi_extra`` naming its 409's ``codes``, merged
    into a copy of ``extra`` (another ``openapi_extra``, left unchanged)."""
    merged: dict[str, Any] = copy.deepcopy(dict(extra or {}))
    responses = merged.setdefault("responses", {})
    conflict = responses.setdefault(CONFLICT_STATUS, {})
    conflict[ERROR_CODES_KEY] = [code.value for code in codes]
    return merged


def conflict_description(codes: list[str]) -> str:
    """The text the document adds to a 409 for its ``codes``."""
    return " ".join(
        f"Code `{code}`: {CONFLICT_DESCRIPTIONS[ConflictCode(code)]}" for code in codes
    )
