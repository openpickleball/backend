"""Closing Organizer Verification Requests (#229, ADR 0054).

An admin member asks moderators to verify an Organizer through
``apps.clubs.self_service.request_verification``. A request changes
nothing about verification: only ``verify_organizer`` verifies. A request
is closed in one of two ways, each with one
``organizer_verification_request.close`` Audit Event in the same
transaction:

- ``close_open_verification_requests()``, which only ``verify_organizer``
  calls, under its Organizer lock, with rule ``verified``.
- ``close_verification_request()``, by a moderator who does not verify:
  an Account ``apps.clubs.reports.may_close`` allows (active, with
  ``clubs.verify_organizer``, not a member of the Organizer), with a
  required reason, and rule ``moderator``. It locks only the request
  row, never the Organizer, like ``close_report``.

``evidence_level_met()`` says which evidence level a request meets now
(#372, ADR 0064). ``verify_organizer`` and the request admin's moderator
checklist both use it, so they cannot disagree.

``blank_free_text()`` clears the free text (the old statement, the
website, the event links, the platform name, and the note) of an
Organizer whose only member deletes their Account (ADR 0048).
"""

import unicodedata
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import (
    CheckState,
    ClubOrganizerGrant,
    EvidenceLevel,
    Organizer,
    OrganizerVerificationRequest,
)
from apps.clubs.reports import may_close

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

RULE_VERIFIED = "verified"
RULE_MODERATOR = "moderator"

# Fixed texts, never a submitted value.
_NOT_ALLOWED = "Only a moderator who is not a member of the organizer may close it."
_REASON_REQUIRED = "Give a reason to close the request."
_CLOSED_FIELDS = ["closed_at"]
# What a request needs for each evidence level (#372), fixed text naming
# what is missing.
NO_LISTING_MESSAGE = "The request has no public event listing."
NO_ATTESTATIONS_MESSAGE = "The request is missing an attestation."
NO_GRANT_MESSAGE = "No club named on the request has allowed this organizer to name it."
NO_DOMAIN_CHECK_MESSAGE = "Strong evidence needs a passed domain check."
# The structured form's limits (#372), shared by the API schema and
# ``self_service.request_verification``.
LINK_MAX_LENGTH: Final = 2000
EVENT_LINKS_MAX: Final = 5
EVENTS_PER_MONTH_MAX: Final = 1000
MATCHES_PER_MONTH_MAX: Final = 100000
PLATFORM_NAME_MAX_LENGTH: Final = 100
NOTE_MAX_LENGTH: Final = 1000
CLUBS_MAX: Final = 20
_HTTPS_LINK = URLValidator(schemes=["https"])


def https_link(value: object) -> str | None:
    """``value`` trimmed when it is an ``https`` link of at most
    ``LINK_MAX_LENGTH`` characters with a host and no user name or
    password, else None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > LINK_MAX_LENGTH:
        return None
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in value):
        return None
    try:
        _HTTPS_LINK(value)
        parts = urlsplit(value)
    except (ValidationError, ValueError):
        return None
    if parts.scheme != "https" or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return value


# The free-text fields Account deletion blanks: each may name the person.
FREE_TEXT_FIELDS = ("statement", "website", "platform_name", "note")


class NotAllowedToCloseRequest(PermissionError):
    """The actor may not close this verification request."""

    def __init__(self) -> None:
        super().__init__(_NOT_ALLOWED)


def close_verification_request(
    request: OrganizerVerificationRequest,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Close ``request`` as a moderator, without verifying, with a reason.

    Raises ``NotAllowedToCloseRequest`` for an actor ``may_close`` refuses
    and ``ValueError`` for a blank reason. Returns False and records
    nothing when the request is already closed.
    """
    if not may_close(actor, request.organizer_id):
        raise NotAllowedToCloseRequest
    if not reason.strip():
        raise ValueError(_REASON_REQUIRED)
    with transaction.atomic():
        locked = OrganizerVerificationRequest.objects.select_for_update().get(
            pk=request.pk
        )
        if locked.closed_at is not None:
            return False
        _close(locked, actor=actor, reason=reason, rule=RULE_MODERATOR)
    request.closed_at = locked.closed_at
    return True


def close_open_verification_requests(
    organizer: Organizer, *, actor: "_User", reason: str, evidence_level: str
) -> int:
    """Close the open request on ``organizer`` as verified; return how many.

    For ``apps.clubs.services``: call inside the transaction that holds
    the Organizer row's lock, after it verified the Organizer.
    ``evidence_level`` is the level the verify accepted, stored on the
    request (``accepted_evidence_level``), not in the close event.
    """
    requests = OrganizerVerificationRequest.objects.select_for_update().filter(
        organizer_id=organizer.pk, closed_at__isnull=True
    )
    count = 0
    for request in requests.order_by("pk"):
        request.accepted_evidence_level = evidence_level
        request.save(update_fields=["accepted_evidence_level"])
        _close(request, actor=actor, reason=reason, rule=RULE_VERIFIED)
        count += 1
    return count


def granted_club_ids(request: OrganizerVerificationRequest) -> set[int]:
    """The Clubs named on ``request`` that have a current Club Organizer
    Grant to its Organizer. A grant from a Club the request does not name
    does not count (#372)."""
    return set(
        ClubOrganizerGrant.objects.filter(
            organizer_id=request.organizer_id,
            club_id__in=request.clubs.values("pk"),
        ).values_list("club_id", flat=True)
    )


def evidence_problem(
    request: OrganizerVerificationRequest, evidence_level: str
) -> str | None:
    """What ``request`` lacks for ``evidence_level``, as fixed text, or
    None when it meets it.

    Basic: at least one event link, all three attestations, and a current
    grant from a Club the request names. Strong: basic, plus a passed
    domain check (#373; nothing passes it yet).
    """
    if not request.event_links:
        return NO_LISTING_MESSAGE
    if not (
        request.attests_honest_results
        and request.attests_no_players_under_13
        and request.attests_void_and_unverify
    ):
        return NO_ATTESTATIONS_MESSAGE
    if not granted_club_ids(request):
        return NO_GRANT_MESSAGE
    if (
        evidence_level == EvidenceLevel.STRONG
        and request.domain_check != CheckState.PASSED
    ):
        return NO_DOMAIN_CHECK_MESSAGE
    return None


def evidence_level_met(request: OrganizerVerificationRequest) -> EvidenceLevel | None:
    """The highest evidence level ``request`` meets now, or None when it
    meets neither (not enough to verify)."""
    for level in (EvidenceLevel.STRONG, EvidenceLevel.BASIC):
        if evidence_problem(request, level) is None:
            return level
    return None


def blank_free_text(organizer_id: int) -> None:
    """Clear the free text of every request on the Organizer (Account
    deletion, under its Organizer lock): the old statement, the website,
    the event links, the platform name, and the note. Each may describe
    or name the person."""
    requests = OrganizerVerificationRequest.objects.filter(organizer_id=organizer_id)
    for name in FREE_TEXT_FIELDS:
        requests.exclude(**{name: ""}).update(**{name: ""})
    requests.exclude(event_links=[]).update(event_links=[])


def _close(
    locked: OrganizerVerificationRequest,
    *,
    actor: "_User | AnonymousUser | None",
    reason: str,
    rule: str,
) -> None:
    before = snapshot(locked, _CLOSED_FIELDS)
    locked.closed_at = timezone.now()
    locked.save(update_fields=_CLOSED_FIELDS)
    record_event(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE,
        target=locked,
        actor=actor,
        before=before,
        after={**snapshot(locked, _CLOSED_FIELDS), "rule": rule},
        reason=reason,
    )
