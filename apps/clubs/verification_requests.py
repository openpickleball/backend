"""Closing Organizer Verification Requests (#229, ADR 0054).

An admin member asks moderators to verify an Organizer through
``apps.clubs.self_service.request_verification``. A request changes
nothing about verification: only ``verify_organizer`` verifies. A request
is closed in one of five ways, each with one
``organizer_verification_request.close`` Audit Event in the same
transaction:

- ``close_open_verification_requests()``, which only ``verify_organizer``
  calls, under its Organizer lock, with rule ``verified``.
- ``close_verification_request()``, by a moderator who does not verify:
  an Account ``apps.clubs.reports.may_close`` allows (active, with
  ``clubs.verify_organizer``, not a member of the Organizer), with a
  required reason, and rule ``moderator``. It locks only the request
  row, never the Organizer, like ``close_report``.
- ``apps.clubs.self_service.withdraw_verification_request`` (#687), by an
  admin member of the Organizer: a fixed reason and rule ``withdrawn``,
  under its Organizer lock, through ``close_locked_request``.
- Once, by migration ``0012_close_statement_only_requests`` (#372):
  every open request on the old statement-only form, with no actor and
  rule ``form_changed``.
- ``apps.clubs.verification_questions.close_stale_requests`` (#394), the
  daily task, when the request's moderator question went unanswered for
  ``ORGANIZER_VERIFICATION_REQUEST_DAYS``: no actor, rule ``unanswered``,
  through ``close_locked_request``.

``withdrawn_before()`` counts an Organizer's earlier withdrawals for the
moderator checklist and ``verify_organizer``, which after one needs the
number of the request the moderator read (#687). It changes no evidence
level.

``evidence_level_met()`` says which evidence level a request meets now
(#372, ADR 0064). ``verify_organizer`` and the request admin's moderator
checklist both use it, so they cannot disagree.

``blank_free_text()`` clears the free text (the old statement, the
website, the event links, the platform name, the note, the listing
check results, and the notes of its Moderator Questions, #394) of an
Organizer whose only member deletes their Account (ADR 0048), or that an
admin member closes (#889).
"""

import secrets
import unicodedata
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event, snapshot
from apps.clubs.models import (
    CheckState,
    ClubOrganizerGrant,
    ClubRole,
    EvidenceLevel,
    Organizer,
    OrganizerMember,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.reports import may_close
from apps.clubs.visibility import shown_club_q

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

RULE_VERIFIED = "verified"
RULE_MODERATOR = "moderator"
# A moderator's question went unanswered (#394).
RULE_UNANSWERED = "unanswered"
# An admin member of the Organizer withdrew it (#687).
RULE_WITHDRAWN = "withdrawn"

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
# Control, surrogate, format (zero width, direction overrides, a byte
# order mark), and line and paragraph separator characters. A link may
# hold none of them, nor any whitespace.
_LINK_REFUSED_CATEGORIES = frozenset({"Cc", "Cs", "Cf", "Zl", "Zp"})
# Control characters and lone surrogates, as the models refuse them.
_TEXT_REFUSED_CATEGORIES = frozenset({"Cc", "Cs"})
# A note may have line breaks and tabs.
NOTE_ALLOWED: Final = frozenset({"\n", "\r", "\t"})


def new_domain_token() -> str:
    """A random token for a new request's domain check (#373): 43 URL-safe
    characters, which fits ``domain_token``. The Organizer publishes it;
    it proves nothing about a person and is not personal data."""
    return secrets.token_urlsafe(32)


def has_refused_characters(value: str, allowed: frozenset[str] = frozenset()) -> bool:
    """Whether ``value`` holds a control character or a lone surrogate
    outside ``allowed``. The API schema and ``request_verification`` both
    use it, so the two cannot disagree."""
    return any(
        unicodedata.category(char) in _TEXT_REFUSED_CATEGORIES and char not in allowed
        for char in value
    )


def https_link(value: object) -> str | None:
    """``value`` trimmed when it is an ``https`` link of at most
    ``LINK_MAX_LENGTH`` characters with an ASCII host (an internationalized
    host in its punycode form) and no user name or password, holding no
    whitespace and no control, format, or separator character anywhere;
    else None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > LINK_MAX_LENGTH:
        return None
    if any(
        char.isspace() or unicodedata.category(char) in _LINK_REFUSED_CATEGORIES
        for char in value
    ):
        return None
    try:
        parts = urlsplit(value)
        if not parts.netloc.isascii():
            return None
        _HTTPS_LINK(value)
    except (ValidationError, ValueError):
        return None
    if parts.scheme != "https" or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return value


def free_text_ok(
    value: str, *, max_length: int, allowed: frozenset[str] = frozenset()
) -> bool:
    """Whether ``value`` is already trimmed, at most ``max_length``
    characters, and free of refused characters outside ``allowed``: the
    schema's rule for the note and the platform name."""
    return (
        value == value.strip()
        and len(value) <= max_length
        and not has_refused_characters(value, allowed)
    )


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


def _named_codes(request: OrganizerVerificationRequest) -> list[str]:
    codes = request.club_codes if isinstance(request.club_codes, list) else []
    return [code for code in codes if isinstance(code, str)]


def granted_club_codes(request: OrganizerVerificationRequest) -> set[str]:
    """The OPEN Codes of the Clubs named on ``request`` that have a current
    Club Organizer Grant to its Organizer, read by code. A grant from a
    Club the request does not name does not count (#372), nor does a
    taken-down Club's (#888)."""
    return set(
        ClubOrganizerGrant.objects.filter(
            shown_club_q("club__"),
            organizer_id=request.organizer_id,
            club__public_code__in=_named_codes(request),
        ).values_list("club__public_code", flat=True)
    )


def shared_admin_codes(request: OrganizerVerificationRequest) -> set[str]:
    """The OPEN Codes of the named Clubs one of whose admins (a Club Role)
    is also a member of the request's Organizer, so a moderator sees a
    grant the Organizer may have made itself. Information for the
    checklist only: it changes no evidence level."""
    members = OrganizerMember.objects.filter(organizer_id=request.organizer_id).values(
        "account_id"
    )
    return set(
        ClubRole.objects.filter(
            club__public_code__in=_named_codes(request), account_id__in=members
        ).values_list("club__public_code", flat=True)
    )


def evidence_problem(
    request: OrganizerVerificationRequest, evidence_level: str
) -> str | None:
    """What ``request`` lacks for ``evidence_level``, as fixed text, or
    None when it meets it.

    Basic: at least one event link, both attestations, and a current
    grant from a Club the request names. Strong: basic, plus a passed
    domain check (#373, ``apps.clubs.verification_checks``).
    """
    if not request.event_links:
        return NO_LISTING_MESSAGE
    if not (request.attests_honest_results and request.attests_void_and_unverify):
        return NO_ATTESTATIONS_MESSAGE
    if not granted_club_codes(request):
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


def withdrawn_before(request: OrganizerVerificationRequest) -> int:
    """How many earlier requests of ``request``'s Organizer an admin member
    withdrew (#687), from their close events. Above 0,
    ``verify_organizer`` needs the number of the request the moderator
    read. It changes no evidence level."""
    earlier = OrganizerVerificationRequest.objects.filter(
        organizer_id=request.organizer_id,
        pk__lt=request.pk,
        closed_at__isnull=False,
    ).values_list("pk", flat=True)
    return AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE,
        target_content_type=ContentType.objects.get_for_model(
            OrganizerVerificationRequest
        ),
        target_object_id__in=[str(pk) for pk in earlier],
        after__rule=RULE_WITHDRAWN,
    ).count()


def blank_free_text(organizer_id: int) -> None:
    """Clear the free text of every request on the Organizer (for Account
    deletion and a close, #889, each under its Organizer lock): the old statement, the website,
    the event links, the platform name, the note, the listing check
    results, and its Moderator Questions' notes (#394). Each may describe
    or name the person."""
    requests = OrganizerVerificationRequest.objects.filter(organizer_id=organizer_id)
    for name in FREE_TEXT_FIELDS:
        requests.exclude(**{name: ""}).update(**{name: ""})
    # The listing check results may hold the links (#373).
    for name in ("event_links", "listing_results"):
        requests.exclude(**{name: []}).update(**{name: []})
    # A moderator's question may name the person too.
    OrganizerVerificationQuestion.objects.filter(
        request__organizer_id=organizer_id
    ).exclude(note="").update(note="")


def close_locked_request(
    locked: OrganizerVerificationRequest,
    *,
    actor: "_User | AnonymousUser | None",
    reason: str,
    rule: str,
) -> None:
    """Close ``locked``, an open request the caller holds ``FOR UPDATE``,
    with one ``organizer_verification_request.close`` Audit Event naming
    ``rule``. For ``apps.clubs.verification_questions`` (#394) and
    ``apps.clubs.self_service`` (#687)."""
    _close(locked, actor=actor, reason=reason, rule=rule)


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
