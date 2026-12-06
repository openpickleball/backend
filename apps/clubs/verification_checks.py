"""Automated evidence checks on Organizer Verification Requests (#373).

The checks only prepare a moderator's review (ADR 0064). No check
verifies, refuses, unverifies, or closes anything: they store a state
(``CheckState``), when each check ran, and per-link results, and record
one ``organizer_verification_request.check`` Audit Event. A moderator
reads them in the request admin's checklist. Strong evidence needs a
passed domain check (``evidence_problem``), and a person still decides.

- Domain control. The domain is the host of the request's ``website``
  (lowercase, as the outbound client reads it). No website: the check is
  not run. A website the client refuses, or an IP address: failed. It
  passes when either a TXT record at ``_open-verification.<host>`` is
  exactly ``open-verification=<token>`` (the strings of one record joined),
  or ``https://<host>/.well-known/open-verification.txt`` answers 2xx with
  a line that, stripped, is exactly that value. A 3xx, any other status,
  or any error fails that method.
- Event listings. Each link is fetched once, by position. A 2xx passes.
  Everything else fails with a fixed reason code (``ListingReason``). A
  redirect stores its target's host only when that target is an ``https``
  URL the client accepts now, never its path or query. ``on_domain`` says
  whether the link's host is the domain or a subdomain of it (no public
  suffix list); it never changes the state.
- Repeat applicants (``repeat_applicants``) and the submitting admin's
  address (``address_on_website``) are information for the checklist,
  read from the database only.

Every HTTP request goes through ``apps.outbound_http.client`` (ADR 0065),
which allows only ``https`` on port 443 to public addresses and follows no
redirect; this module has no HTTP code of its own. The TXT lookup is not
HTTP: it uses dnspython's resolver configured from the system only, with
the fixed ``ORGANIZER_CHECK_DNS_*`` limits, never a nameserver from input.
Nothing stores or logs page content, a header other than the redirect
host, a URL, a host, an address, or the token: log lines carry at most
the request's row id and a reason code.

The network steps are module functions (``_fetch``, ``_txt_strings``,
``_public_destination``) so tests replace them; the root ``conftest.py``
does for every test.
"""

import hmac
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

import dns.exception
import dns.resolver
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q, TextField
from django.db.models.functions import Cast
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event
from apps.clubs.models import (
    CheckState,
    Organizer,
    OrganizerMember,
    OrganizerReport,
    OrganizerVerificationRequest,
)
from apps.outbound_http import client
from apps.outbound_http.client import (
    Destination,
    DestinationRefused,
    FailureReason,
    OutboundHTTPError,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    ResponseTooLarge,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

logger = logging.getLogger(__name__)

# The fixed publishing format (#373): the admin puts the record name in
# front of its website's host, or serves the file on it, holding the value.
DNS_RECORD_NAME = "_open-verification"
WELL_KNOWN_PATH = "/.well-known/open-verification.txt"
VALUE_PREFIX = "open-verification="

_PASSED = "passed"
_FAILED = "failed"
_CHECKED_FIELDS = ["domain_check", "listing_check"]


class ListingReason(StrEnum):
    """Why an event listing passed or failed. Stored; never page text."""

    ANSWERED = "answered"
    NOT_HTTPS = "not_https"
    REDIRECT = "redirect"
    STATUS = "status"
    REFUSED = "refused"
    UNSUPPORTED_LINK = "unsupported_link"
    DNS = "dns"
    TIMEOUT = "timeout"
    TLS = "tls"
    CONNECTION = "connection"
    PROTOCOL = "protocol"
    TOO_LARGE = "too_large"


# Fixed plain text for the moderator, by reason.
_REASON_TEXT: dict[str, str] = {
    ListingReason.ANSWERED: "answered",
    ListingReason.NOT_HTTPS: "not served over https",
    ListingReason.REDIRECT: "redirected",
    ListingReason.STATUS: "answered",
    ListingReason.REFUSED: "address not allowed",
    ListingReason.UNSUPPORTED_LINK: "link form not supported by the check",
    ListingReason.DNS: "name not found",
    ListingReason.TIMEOUT: "timed out",
    ListingReason.TLS: "secure connection failed",
    ListingReason.CONNECTION: "could not connect",
    ListingReason.PROTOCOL: "not a valid web answer",
    ListingReason.TOO_LARGE: "page too large to check",
}
_FAILURE_REASONS: dict[FailureReason, ListingReason] = {
    FailureReason.TIMEOUT: ListingReason.TIMEOUT,
    FailureReason.TLS: ListingReason.TLS,
    FailureReason.CONNECTION: ListingReason.CONNECTION,
    FailureReason.PROTOCOL: ListingReason.PROTOCOL,
}


_UNSUPPORTED_REFUSALS = frozenset(
    {RefusalReason.SYNTAX, RefusalReason.PORT, RefusalReason.CREDENTIALS}
)


def expected_value(token: str) -> str:
    """What the TXT record or a line of the file must hold."""
    return f"{VALUE_PREFIX}{token}"


# The network seams. Tests replace these three.


def _fetch(url: str) -> OutboundResponse:
    """One GET through the outbound client (ADR 0065)."""
    return client.request("GET", url)


def _txt_strings(name: str) -> list[str]:
    """The TXT records at ``name``, each record's strings joined, decoded
    as ASCII with any other byte replaced. Raises ``DNSException``.

    The resolver reads the system configuration only; no nameserver,
    port, or resolver ever comes from input.
    """
    resolver = dns.resolver.Resolver()
    resolver.timeout = settings.ORGANIZER_CHECK_DNS_TIMEOUT_SECONDS
    resolver.lifetime = settings.ORGANIZER_CHECK_DNS_LIFETIME_SECONDS
    answer = resolver.resolve(name, "TXT", search=False)
    return [
        b"".join(rdata.strings).decode("ascii", errors="replace") for rdata in answer
    ]


def _public_destination(url: str) -> Destination:
    """The client's check of a URL and the addresses its host has now."""
    return client.validate_destination(url)


# The domain


def _destination(url: str) -> Destination | None:
    """The client's reading of ``url``, resolving nothing, or None when it
    refuses it."""
    try:
        return client.validate_url(url)
    except OutboundHTTPError:
        return None


def website_domain(website: str) -> str | None:
    """The domain: the ``https`` website's host only, lowercase, with one
    trailing dot dropped, or None when there is no website, the host is
    an IP address, or the client refuses the host. The rest of the URL
    (path, query, port) plays no part: only ``https://<host>/`` is
    checked, and the file is fetched on port 443. The domain check,
    ``on_domain``, the address line, and repeat applicants all read it."""
    if not website:
        return None
    try:
        scheme = urlsplit(website).scheme
    except ValueError:
        return None
    host = _link_host(website)
    if scheme != "https" or host is None:
        return None
    destination = _destination(f"https://{host}/")
    if destination is None or destination.ip_literal is not None:
        return None
    return destination.host


def website_host(website: str) -> str | None:
    """``website_domain`` for an API read (#470): the same parse and
    checks, without the client's refusal warning, since a read sends
    nothing. The check task keeps calling ``website_domain``, which logs."""
    with client.refusals_unlogged():
        return website_domain(website)


def _matches(value: str, expected: bytes) -> bool:
    # A replaced byte encodes as "?", which no token holds.
    return hmac.compare_digest(value.encode("ascii", errors="replace"), expected)


def _record_passes(host: str, expected: bytes) -> bool:
    try:
        strings = _txt_strings(f"{DNS_RECORD_NAME}.{host}")
    except dns.exception.DNSException:
        return False
    # Every string is compared, so the time does not say which matched.
    found = False
    for value in strings:
        found = _matches(value, expected) or found
    return found


def _file_passes(host: str, expected: bytes) -> bool:
    try:
        response = _fetch(f"https://{host}{WELL_KNOWN_PATH}")
    except (OutboundHTTPError, ValueError):
        return False
    if not 200 <= response.status < 300:
        return False
    found = False
    # A UTF-8 byte order mark some editors write before the first line.
    body = response.body.removeprefix(b"\xef\xbb\xbf")
    for line in body.splitlines():
        text = line.decode("ascii", errors="replace").strip()
        found = _matches(text, expected) or found
    return found


def check_domain(website: str, token: str) -> CheckState | None:
    """The domain check's state, or None when there is no website (the
    check is not run). Nothing is sent for a refused or IP website, or a
    blank token, which fail."""
    if not website:
        return None
    host = website_domain(website)
    if host is None or not token:
        return CheckState.FAILED
    expected = expected_value(token).encode("ascii")
    if _record_passes(host, expected) or _file_passes(host, expected):
        return CheckState.PASSED
    return CheckState.FAILED


# The listings


def _link_host(url: object) -> str | None:
    """A URL's host, lowercase, with no trailing dot, read without the
    network, or None."""
    if not isinstance(url, str):
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    if not host:
        return None
    return host.removesuffix(".") or None


def on_domain(host: str | None, domain: str) -> bool:
    """Whether ``host`` is ``domain`` or a subdomain of it."""
    return host is not None and (host == domain or host.endswith(f".{domain}"))


def _redirect_host(link: str, response: OutboundResponse) -> str | None:
    """The redirect target's host, only when the target is public now."""
    location = response.headers.get("location", "").strip()
    if not location:
        return None
    try:
        target = urljoin(link, location)
        if urlsplit(target).scheme != "https":
            return None
    except ValueError:
        # A malformed Location (an unclosed IPv6 bracket, for example).
        return None
    try:
        return _public_destination(target).host
    except OutboundHTTPError:
        return None


def _refusal(error: DestinationRefused) -> ListingReason:
    if error.reason == RefusalReason.SCHEME:
        return ListingReason.NOT_HTTPS
    if error.reason == RefusalReason.DNS:
        return ListingReason.DNS
    if error.reason in _UNSUPPORTED_REFUSALS:
        # The link's form, not its address: refused before any lookup.
        return ListingReason.UNSUPPORTED_LINK
    return ListingReason.REFUSED


def _link_result(position: int, link: str, domain: str | None) -> dict[str, Any]:
    status: int | None = None
    redirect_host: str | None = None
    try:
        response = _fetch(link)
    except DestinationRefused as error:
        reason = _refusal(error)
    except OutboundRequestFailed as error:
        reason = _FAILURE_REASONS.get(error.reason, ListingReason.CONNECTION)
    except ResponseTooLarge:
        reason = ListingReason.TOO_LARGE
    except (OutboundHTTPError, ValueError):
        reason = ListingReason.REFUSED
    else:
        status = response.status
        if 200 <= status < 300:
            reason = ListingReason.ANSWERED
        elif 300 <= status < 400:
            reason = ListingReason.REDIRECT
            redirect_host = _redirect_host(link, response)
        else:
            reason = ListingReason.STATUS
    return {
        "position": position,
        "result": _PASSED if reason == ListingReason.ANSWERED else _FAILED,
        "reason": str(reason),
        "status": status,
        "on_domain": None if domain is None else on_domain(_link_host(link), domain),
        "redirect_host": redirect_host,
    }


def check_listings(
    links: Sequence[object], domain: str | None
) -> tuple[CheckState | None, list[dict[str, Any]]]:
    """The listing check's state and one result per link, by position
    (1-based). No links: not run (None) and no results."""
    results = [
        _link_result(position, link, domain)
        for position, link in enumerate(links, start=1)
        if isinstance(link, str)
    ]
    if not results:
        return None, []
    passed = all(result["result"] == _PASSED for result in results)
    return (CheckState.PASSED if passed else CheckState.FAILED), results


def listing_reason_text(result: object) -> str:
    """A stored result's plain text for the moderator; "unknown" for a
    value this code did not store."""
    if not isinstance(result, dict):
        return "unknown"
    reason = result.get("reason")
    text = _REASON_TEXT.get(reason) if isinstance(reason, str) else None
    if text is None:
        return "unknown"
    status = result.get("status")
    if reason == ListingReason.STATUS and isinstance(status, int):
        return f"{text} {status}"
    host = result.get("redirect_host")
    if reason == ListingReason.REDIRECT and isinstance(host, str) and host:
        return f"{text} to {host}"
    return text


# The run


@dataclass(frozen=True, slots=True)
class CheckOutcome:
    """What one run found. A None state is a check that was not run."""

    domain_check: CheckState | None
    listing_check: CheckState | None
    listing_results: list[dict[str, Any]]


def run_checks(website: str, event_links: Sequence[object], token: str) -> CheckOutcome:
    """Run both checks over the network. Reads and writes no database row."""
    domain_check = check_domain(website, token)
    listing_check, results = check_listings(event_links, website_domain(website))
    return CheckOutcome(domain_check, listing_check, results)


def _links(request: OrganizerVerificationRequest) -> list[object]:
    """The request's event links; a value that is not a list is none."""
    links = request.event_links
    return list(links) if isinstance(links, list) else []


def run_verification_checks(request_id: int) -> bool:
    """Check the open request ``request_id`` and store what was found.

    Returns False and writes nothing when the request is missing or
    closed, when its website, event links, or token changed while the
    checks ran (Account deletion may have blanked them), or when a newer
    run (one that started later) stored its result meanwhile, or when
    neither check ran (no website and no links). Each check
    time is when this run started. Every network
    step runs with no lock held. Then, in one transaction, it locks only
    the request row (``verify_organizer`` takes the Organizer, then the
    request, so this cannot cycle with it), writes only the check fields,
    and records one ``organizer_verification_request.check`` Audit Event
    with no actor and only the two states. Safe to run twice: a second
    run stores the same result. Changes nothing about verification.
    """
    request = OrganizerVerificationRequest.objects.filter(pk=request_id).first()
    if request is None or request.closed_at is not None:
        return False
    website = request.website
    links = _links(request)
    token = request.domain_token
    # Taken before the network, so a later run's time is always later.
    started = timezone.now()
    outcome = run_checks(website, list(links), token)
    if outcome.domain_check is None and outcome.listing_check is None:
        # No website and no links: nothing ran, so nothing is written.
        return False
    with transaction.atomic():
        locked = (
            OrganizerVerificationRequest.objects.select_for_update()
            .filter(pk=request_id)
            .first()
        )
        if (
            locked is None
            or locked.closed_at is not None
            or locked.website != website
            or _links(locked) != links
            or locked.domain_token != token
        ):
            logger.info(
                "Verification request %s changed; checks not stored.", request_id
            )
            return False
        if any(
            at is not None and at > started
            for at in (locked.domain_checked_at, locked.listings_checked_at)
        ):
            # A newer run stored its result while this one ran.
            logger.info(
                "Verification request %s has a newer check; not stored.", request_id
            )
            return False
        before = {name: getattr(locked, name) for name in _CHECKED_FIELDS}
        fields: list[str] = []
        if outcome.domain_check is not None:
            locked.domain_check = outcome.domain_check
            locked.domain_checked_at = started
            fields += ["domain_check", "domain_checked_at"]
        if outcome.listing_check is not None:
            locked.listing_check = outcome.listing_check
            locked.listings_checked_at = started
            locked.listing_results = outcome.listing_results
            fields += ["listing_check", "listings_checked_at", "listing_results"]
        locked.save(update_fields=fields)
        record_event(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHECK,
            target=locked,
            before=before,
            after={name: getattr(locked, name) for name in _CHECKED_FIELDS},
        )
    logger.info("Verification request %s checked.", request_id)
    return True


_BROKER_ERRORS = (OperationalError, OSError)


def queue_checks(request_id: int) -> None:
    """Queue the checks of request ``request_id``. Call it from
    ``transaction.on_commit``. A broker error is logged by id and class
    only; the admin can ask again."""
    from apps.clubs.tasks import run_verification_checks as task

    try:
        task.delay(request_id)
    except _BROKER_ERRORS as exc:
        logger.error(
            "Could not queue checks for verification request %s (%s).",
            request_id,
            type(exc).__name__,
        )


# Information for the moderator checklist


ADDRESS_YES = "yes"
ADDRESS_NO = "no"
ADDRESS_NO_WEBSITE = "no website"
ADDRESS_UNKNOWN = "unknown"


def _submitter_id(request: OrganizerVerificationRequest) -> int | None:
    """The Account that made the request: its create event's actor."""
    return (
        AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE,
            target_content_type=ContentType.objects.get_for_model(
                OrganizerVerificationRequest
            ),
            target_object_id=str(request.pk),
        )
        .order_by("pk")
        .values_list("actor_user_id", flat=True)
        .first()
    )


def address_on_website(request: OrganizerVerificationRequest) -> str:
    """Whether the submitting admin's login address is verified, primary,
    and on the website's host exactly: yes, no, no website, or unknown
    (no submitter found). Weaker evidence, for the moderator only: it
    never sets ``domain_check``, and the address is never shown."""
    if not request.website:
        return ADDRESS_NO_WEBSITE
    host = website_domain(request.website)
    if host is None:
        return ADDRESS_NO
    account_id = _submitter_id(request)
    account: _User | None = (
        get_user_model().objects.filter(pk=account_id).first()
        if account_id is not None
        else None
    )
    if account is None:
        return ADDRESS_UNKNOWN
    verified = EmailAddress.objects.filter(
        user_id=account.pk, email=account.email, verified=True, primary=True
    ).exists()
    domain = account.email.rpartition("@")[2].lower()
    return ADDRESS_YES if verified and domain == host else ADDRESS_NO


@dataclass(frozen=True, slots=True)
class RepeatApplicant:
    """Another Organizer, by OPEN Code, that shares a domain or a member
    with a request and was refused, unverified, or reported."""

    organizer: str
    refused: bool
    unverified: bool
    reported: bool
    by_domain: bool
    by_member: bool


_MEMBER_ACTIONS = (
    AuditAction.ORGANIZER_MEMBER_ADD,
    AuditAction.ORGANIZER_MEMBER_CHANGE,
    AuditAction.ORGANIZER_MEMBER_REMOVE,
)


def _domain_organizer_ids(request: OrganizerVerificationRequest) -> set[int]:
    """Other Organizers with a request whose website or an event link is on
    this request's website host or a subdomain of it."""
    domain = website_domain(request.website)
    if domain is None:
        return set()
    # A text prefilter keeps the rows few; hosts are compared in Python.
    rows = (
        OrganizerVerificationRequest.objects.exclude(organizer_id=request.organizer_id)
        .annotate(links_text=Cast("event_links", TextField()))
        .filter(Q(website__icontains=domain) | Q(links_text__icontains=domain))
        .values_list("organizer_id", "website", "event_links")
    )
    found: set[int] = set()
    for organizer_id, website, links in rows:
        hosts = [_link_host(website)]
        if isinstance(links, list):
            hosts += [_link_host(link) for link in links]
        if any(on_domain(host, domain) for host in hosts):
            found.add(int(organizer_id))
    return found


def _sides(before: object, after: object) -> list[dict[str, Any]]:
    return [side for side in (before, after) if isinstance(side, dict)]


def _member_organizer_ids(organizer: Organizer) -> set[int]:
    """Other Organizers that share a current or past member (from the
    ``organizer_member`` Audit Events) with ``organizer``."""
    code = organizer.public_code
    accounts = set(
        OrganizerMember.objects.filter(organizer_id=organizer.pk).values_list(
            "account_id", flat=True
        )
    )
    own_events = AuditEvent.objects.filter(action__in=_MEMBER_ACTIONS).filter(
        Q(after__organizer=code) | Q(before__organizer=code)
    )
    for before, after in own_events.values_list("before", "after"):
        for side in _sides(before, after):
            account = side.get("account")
            if side.get("organizer") == code and isinstance(account, int):
                accounts.add(account)
    if not accounts:
        return set()
    found = set(
        OrganizerMember.objects.filter(account_id__in=accounts)
        .exclude(organizer_id=organizer.pk)
        .values_list("organizer_id", flat=True)
    )
    account_list = sorted(accounts)
    other_events = AuditEvent.objects.filter(action__in=_MEMBER_ACTIONS).filter(
        Q(after__account__in=account_list) | Q(before__account__in=account_list)
    )
    codes: set[str] = set()
    for before, after in other_events.values_list("before", "after"):
        for side in _sides(before, after):
            other = side.get("organizer")
            if side.get("account") in accounts and isinstance(other, str):
                codes.add(other)
    codes.discard(code)
    if codes:
        found |= set(
            Organizer.objects.filter(public_code__in=codes).values_list("pk", flat=True)
        )
    found.discard(organizer.pk)
    return found


def _refused_ids(organizer_ids: set[int]) -> set[int]:
    """The Organizers with a request a moderator closed without verifying."""
    requests = dict(
        OrganizerVerificationRequest.objects.filter(
            organizer_id__in=organizer_ids, closed_at__isnull=False
        ).values_list("pk", "organizer_id")
    )
    if not requests:
        return set()
    closed = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE,
        target_content_type=ContentType.objects.get_for_model(
            OrganizerVerificationRequest
        ),
        target_object_id__in=[str(pk) for pk in requests],
        after__rule="moderator",
    ).values_list("target_object_id", flat=True)
    return {requests[int(pk)] for pk in closed}


def _unverified_ids(organizer_ids: set[int]) -> set[int]:
    targets = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_UNVERIFY,
        target_content_type=ContentType.objects.get_for_model(Organizer),
        target_object_id__in=[str(pk) for pk in organizer_ids],
    ).values_list("target_object_id", flat=True)
    return {int(pk) for pk in targets}


def repeat_applicants(
    request: OrganizerVerificationRequest, *, viewer: "_User | AnonymousUser"
) -> list[RepeatApplicant]:
    """Other Organizers that share this request's domain (its website host
    equals or is a parent of one of their request's website or event link
    hosts) or a current or past member with its Organizer, and were
    refused (a request closed by a moderator), unverified (any unverify),
    or reported (any Organizer Report). By OPEN Code; never a name or an
    Account. Information only: it changes no evidence level. Every
    Organizer ``viewer`` is a current member of is left out, as reports
    on it are (Clubs and organizers)."""
    by_domain = _domain_organizer_ids(request)
    by_member = _member_organizer_ids(request.organizer)
    candidates = by_domain | by_member
    if candidates and viewer.pk is not None:
        candidates -= set(
            OrganizerMember.objects.filter(account_id=viewer.pk).values_list(
                "organizer_id", flat=True
            )
        )
    if not candidates:
        return []
    refused = _refused_ids(candidates)
    unverified = _unverified_ids(candidates)
    reported = set(
        OrganizerReport.objects.filter(organizer_id__in=candidates).values_list(
            "organizer_id", flat=True
        )
    )
    flagged = refused | unverified | reported
    codes = dict(
        Organizer.objects.filter(pk__in=candidates & flagged).values_list(
            "pk", "public_code"
        )
    )
    return sorted(
        (
            RepeatApplicant(
                organizer=code,
                refused=pk in refused,
                unverified=pk in unverified,
                reported=pk in reported,
                by_domain=pk in by_domain,
                by_member=pk in by_member,
            )
            for pk, code in codes.items()
        ),
        key=lambda applicant: applicant.organizer,
    )
