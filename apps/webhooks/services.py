"""Register and change a Partner Application's webhook endpoints (#84).

Security-sensitive (CLAUDE.md, hard rule 8): the URL is chosen outside
OPEN, and the signing secret is what lets a partner trust an event. ADR
0134 records the rules. ``apps.webhooks.delivery`` sends the events (#86).

Every function a partner's request reaches takes the calling application,
and finds an endpoint only among that application's own: another
application's code and an unknown one are the same ``NotFound``.
``turn_off_failing`` is the exception: OPEN calls it itself, with the
endpoint's row.

- ``create_endpoint``: a new endpoint and its signing secret, which only
  this result and a rotation's hold. ``LimitReached`` at
  ``WEBHOOK_ENDPOINTS_PER_APPLICATION``, read before the URL check, so a
  full application resolves nothing, and again under the lock.
- ``update_endpoint``: any of the URL, the events, and the active flag. A
  new URL, or turning the endpoint on, also ends the rest it was in after
  failed tries (``resting_until``, #86) and forgets since when it failed
  (``failing_since``, #87). A new URL does not turn an endpoint on.
- ``turn_off_failing``: OPEN turns off an endpoint that keeps failing
  (#87, ADR 0137) and stores the email to the application's owner
  (``apps.webhooks.emails``). Only ``apps.webhooks.delivery`` calls it, and
  decides when.
- ``delete_endpoint``: removes the row and its secrets.
- ``rotate_secret``: a new signing secret. The old one stays valid for
  ``WEBHOOK_SECRET_OVERLAP_HOURS`` (0 ends it at once), and only the
  secret the latest rotation replaced is kept.
- ``send_test_event``: a Webhook Test Event (#88, ADR 0138), only in a
  sandbox: anywhere else every code is ``NotFound``. The endpoint must be
  on (``EndpointOff``) and have asked for the type (``EventNotChosen``), as
  for a real event.
- ``signing_secrets``: what to sign an event with now.

URL check: ``_public_destination`` (the outbound client's registration
check, ADR 0065) resolves the name, so it runs outside any transaction,
never while a lock is held, and for an update only after the endpoint was
found and only when the URL changes. A slow lookup holds a web worker, so
``create_endpoint`` and ``update_endpoint`` take ``before_lookup``, called
just before a name is resolved and never otherwise: the API counts its
throttle there and raises to stop the request. Every refusal is one
``InvalidURL`` with fixed text: never the reason, the host, or an address,
so the API does not help map a network. The check is never trusted later:
a delivery resolves and checks again. In a sandbox it also takes the
partner's own machine (``allow_sandbox_receiver``, ADR 0138).

Locks: the application ``FOR NO KEY UPDATE``, then the endpoint ``FOR NO
KEY UPDATE``, or ``FOR UPDATE`` to delete it. A change that wrote an event
to the endpoint holds it ``FOR KEY SHARE`` until it commits
(``apps.webhooks.outbox``), and a replay is one long transaction. An
update and a rotation do not themselves wait for it. A delete does, and
holds the application meanwhile, so they can wait behind that delete.
Approval, suspension, and revocation take the application ``FOR UPDATE``,
so under the lock its approval and scope are read again: one that commits
first wins (``ApplicationNotApproved``, ``ScopeLost``).
Token requests and match submissions take the application only ``FOR KEY
SHARE`` and do not wait.

``turn_off_failing`` runs under the endpoint's and an event's lock, which
its caller holds, and must not wait for the application or an Account.
Account deletion holds both ``FOR UPDATE`` while it waits for the events,
so that would deadlock. This is why its Audit Event has no actor
application: the foreign key would lock the application's row.

Each change records one Audit Event in its transaction, with the
application as actor (nobody for OPEN's turn off). It holds only the
events, whether the endpoint is on, whether the URL changed, and when the
old secret ends, and for OPEN's turn off the rule, how many events were
lost, and since when the endpoint failed. Never the URL or a secret. An
update that changes nothing records none, and neither does a test event,
since it changes nothing about the endpoint.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.outbound_http.client import (
    Destination,
    DestinationRefused,
    OutboundHTTPError,
    count_refusal,
    validate_destination,
    validate_url,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, scopes_for
from apps.sandbox.checks import in_sandbox
from apps.webhooks.emails import queue_disabled_email
from apps.webhooks.models import (
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventType,
    generate_secret,
)
from apps.webhooks.outbox import delete_events, record_test_event
from config.conflicts import ConflictCode

# Fixed texts, never a submitted value.
INVALID_URL_MESSAGE: Final = (
    "Give a public https URL on port 443, with no user name, password, or #fragment."
)
LIMIT_MESSAGE: Final = "Your application has as many webhook endpoints as it may keep."
OFF_MESSAGE: Final = "The webhook endpoint is off."
NOT_CHOSEN_MESSAGE: Final = "The webhook endpoint did not ask for this event."

URL_MAX_LENGTH: Final = 2048


class NotFound(LookupError):
    """The application has no endpoint with this code (the API's 404)."""


class InvalidURL(ValueError):
    """The URL may not be used. One fixed text for every reason."""

    def __init__(self) -> None:
        super().__init__(INVALID_URL_MESSAGE)


class LimitReached(ValueError):
    """The application already keeps as many endpoints as it may."""

    code = ConflictCode.WEBHOOK_ENDPOINT_LIMIT

    def __init__(self) -> None:
        super().__init__(LIMIT_MESSAGE)


class EndpointOff(ValueError):
    """The endpoint is off, so it gets no event."""

    code = ConflictCode.WEBHOOK_ENDPOINT_OFF

    def __init__(self) -> None:
        super().__init__(OFF_MESSAGE)


class EventNotChosen(ValueError):
    """The endpoint did not ask for this type of event."""

    code = ConflictCode.WEBHOOK_EVENT_NOT_CHOSEN

    def __init__(self) -> None:
        super().__init__(NOT_CHOSEN_MESSAGE)


class ApplicationNotApproved(PermissionError):
    """The application lost its approval while the request ran."""


class ScopeLost(PermissionError):
    """The application lost ``webhooks:manage`` while the request ran."""


@dataclass(frozen=True)
class IssuedSecret:
    """An endpoint and its new signing secret, to show once."""

    endpoint: WebhookEndpoint
    # Left out of the repr, so no log line or error report shows it.
    secret: str = field(repr=False)


def _public_destination(url: str) -> Destination:
    """The outbound client's registration check (a seam tests replace)."""
    return validate_destination(url, allow_sandbox_receiver=True)


def _check_url(url: str, before_lookup: Callable[[], None]) -> None:
    """``InvalidURL`` unless OPEN may send to ``url``. Resolves its name,
    so never call it inside a transaction.

    The syntax comes first, so ``before_lookup`` runs only when a name is
    about to be resolved: not for a URL refused as written, nor for an IP
    address. A ``#fragment`` is refused here, not in the shared client:
    no request ever carries one, so an endpoint with one is a mistake.
    """
    if len(url) > URL_MAX_LENGTH or "#" in url:
        raise InvalidURL
    try:
        destination = validate_url(url, allow_sandbox_receiver=True)
    except DestinationRefused as refused:
        count_refusal(refused)
        raise InvalidURL from None
    except (OutboundHTTPError, ValueError):
        raise InvalidURL from None
    if destination.ip_literal is None:
        before_lookup()
    try:
        _public_destination(url)
    except (OutboundHTTPError, ValueError):
        raise InvalidURL from None


def own_endpoints(application: PartnerApplication) -> QuerySet[WebhookEndpoint]:
    """The application's endpoints, oldest first."""
    return WebhookEndpoint.objects.filter(application_id=application.pk).order_by(
        "created_at", "pk"
    )


def get_endpoint(application: PartnerApplication, code: str) -> WebhookEndpoint:
    """The application's endpoint with this canonical code, or ``NotFound``."""
    endpoint = own_endpoints(application).filter(public_code=code).first()
    if endpoint is None:
        raise NotFound
    return endpoint


def create_endpoint(
    application: PartnerApplication,
    *,
    url: str,
    events: Iterable[WebhookEventType],
    before_lookup: Callable[[], None],
) -> IssuedSecret:
    """Register ``url`` for ``events``. See the module docstring."""
    _refuse_past_limit(application)
    _check_url(url, before_lookup)
    secret = generate_secret()
    with transaction.atomic():
        locked = _lock_application(application)
        # Again, now that no other create can run.
        _refuse_past_limit(locked)
        endpoint = WebhookEndpoint.objects.create(
            application=locked, url=url, events=_in_order(events), secret=secret
        )
        record_event(
            action=AuditAction.WEBHOOK_CREATE,
            target=endpoint,
            actor_application=locked,
            after=_state(endpoint),
        )
    return IssuedSecret(endpoint, secret)


def update_endpoint(
    application: PartnerApplication,
    code: str,
    *,
    url: str | None = None,
    events: Iterable[WebhookEventType] | None = None,
    active: bool | None = None,
    before_lookup: Callable[[], None],
) -> WebhookEndpoint:
    """Change what is given (None keeps it) and return the endpoint.

    A new URL is found under the locks, which are then released for the
    check and taken again for the write, so a slow name lookup never
    holds one, and a URL another request stored meanwhile is compared
    again.
    """
    wanted = None if events is None else _in_order(events)
    endpoint = _write_update(application, code, url, wanted, active, url_checked=False)
    if endpoint is None:
        assert url is not None  # noqa: S101 - for mypy: None only when a url needs its check
        _check_url(url, before_lookup)
        endpoint = _write_update(
            application, code, url, wanted, active, url_checked=True
        )
        assert endpoint is not None  # noqa: S101 - for mypy: never None once url_checked
    return endpoint


def _write_update(
    application: PartnerApplication,
    code: str,
    url: str | None,
    events: list[str] | None,
    active: bool | None,
    *,
    url_checked: bool,
) -> WebhookEndpoint | None:
    """Write the change and return the endpoint. None, with nothing
    written, when the URL is new and was not checked yet."""
    with transaction.atomic():
        locked, endpoint = _lock_own(application, code)
        url_changed = url is not None and url != endpoint.url
        if url_changed and not url_checked:
            return None
        before = _state(endpoint)
        if url is not None:
            endpoint.url = url
        if events is not None:
            endpoint.events = events
        turned_on = active is True and not endpoint.is_active
        if active is not None and active != endpoint.is_active:
            endpoint.disabled_at = None if active else timezone.now()
            endpoint.disabled_by_open = False
        if url_changed or turned_on:
            # The partner fixed something: send again at once (#86).
            endpoint.resting_until = None
            endpoint.failures_in_a_row = 0
            endpoint.failing_since = None
        after = _state(endpoint)
        if url_changed or before != after:
            endpoint.save(
                update_fields=[
                    "url",
                    "events",
                    "disabled_at",
                    "disabled_by_open",
                    "resting_until",
                    "failures_in_a_row",
                    "failing_since",
                ]
            )
            record_event(
                action=AuditAction.WEBHOOK_UPDATE,
                target=endpoint,
                actor_application=locked,
                before=before,
                after={**after, "url_changed": url_changed},
            )
    return endpoint


def turn_off_failing(
    endpoint: WebhookEndpoint, *, failed_events: int, now: datetime
) -> None:
    """Turn ``endpoint`` off because it lost ``failed_events`` events since
    ``failing_since``. Call it in a transaction that holds the endpoint
    ``FOR NO KEY UPDATE``, with the row as it is stored."""
    before = _state(endpoint)
    endpoint.disabled_at = now
    endpoint.disabled_by_open = True
    endpoint.save(update_fields=["disabled_at", "disabled_by_open"])
    record_event(
        action=AuditAction.WEBHOOK_DISABLE,
        target=endpoint,
        before=before,
        after={
            **_state(endpoint),
            "rule": "failing",
            "failed_events": failed_events,
            "failing_since": DjangoJSONEncoder().default(endpoint.failing_since),
        },
    )
    queue_disabled_email(endpoint, at=now)


def delete_endpoint(application: PartnerApplication, code: str) -> None:
    """Remove the endpoint, its URL, its secrets, and all its events with
    their tries. Its Audit Events stay."""
    with transaction.atomic():
        locked, endpoint = _lock_own(application, code, delete=True)
        record_event(
            action=AuditAction.WEBHOOK_DELETE,
            target=endpoint,
            actor_application=locked,
            before=_state(endpoint),
        )
        delete_events(WebhookEvent.objects.filter(endpoint=endpoint))
        endpoint.delete()


def rotate_secret(application: PartnerApplication, code: str) -> IssuedSecret:
    """Give the endpoint a new signing secret. See the module docstring."""
    secret = generate_secret()
    with transaction.atomic():
        locked, endpoint = _lock_own(application, code)
        before = _overlap(endpoint)
        hours = settings.WEBHOOK_SECRET_OVERLAP_HOURS
        if hours > 0:
            endpoint.previous_secret = endpoint.secret
            endpoint.previous_secret_expires_at = timezone.now() + timedelta(
                hours=hours
            )
        else:
            endpoint.previous_secret = None
            endpoint.previous_secret_expires_at = None
        endpoint.secret = secret
        endpoint.save(
            update_fields=["secret", "previous_secret", "previous_secret_expires_at"]
        )
        record_event(
            action=AuditAction.WEBHOOK_SECRET_ROTATE,
            target=endpoint,
            actor_application=locked,
            before=before,
            after=_overlap(endpoint),
        )
    return IssuedSecret(endpoint, secret)


def send_test_event(
    application: PartnerApplication, code: str, event_type: WebhookEventType
) -> WebhookEvent:
    """Queue one Webhook Test Event. See the module docstring."""
    if not in_sandbox():
        raise NotFound
    with transaction.atomic():
        _, endpoint = _lock_own(application, code)
        if not endpoint.is_active:
            raise EndpointOff
        if event_type not in endpoint.events:
            raise EventNotChosen
        return record_test_event(endpoint, event_type)


def previous_secret_ends_at(
    endpoint: WebhookEndpoint, *, at: datetime | None = None
) -> datetime | None:
    """When the old secret stops being valid, or None when none is valid
    ``at`` this time (now by default)."""
    expires = endpoint.previous_secret_expires_at
    if expires is None or expires <= (at or timezone.now()):
        return None
    return expires


def signing_secrets(
    endpoint: WebhookEndpoint, *, at: datetime | None = None
) -> tuple[str, ...]:
    """The secrets to sign an event with ``at`` this time (now by
    default), newest first: one, or two during a rotation's overlap."""
    if (
        endpoint.previous_secret is None
        or previous_secret_ends_at(endpoint, at=at) is None
    ):
        return (endpoint.secret,)
    return (endpoint.secret, endpoint.previous_secret)


def _refuse_past_limit(application: PartnerApplication) -> None:
    """``LimitReached`` when the application keeps as many as it may. One
    that is off counts."""
    limit = settings.WEBHOOK_ENDPOINTS_PER_APPLICATION
    if own_endpoints(application).count() >= limit:
        raise LimitReached


def _lock_application(application: PartnerApplication) -> PartnerApplication:
    """The application, locked and read again, while it may still manage
    its webhooks. Call inside the write transaction, before any other
    lock."""
    locked = (
        PartnerApplication.objects.select_for_update(no_key=True)
        .filter(pk=application.pk)
        .first()
    )
    if locked is None or not locked.is_approved:
        raise ApplicationNotApproved
    if Scope.WEBHOOKS_MANAGE not in scopes_for(locked):
        raise ScopeLost
    return locked


def _lock_own(
    application: PartnerApplication, code: str, *, delete: bool = False
) -> tuple[PartnerApplication, WebhookEndpoint]:
    """The application and its endpoint with ``code``, both locked: the
    endpoint ``FOR UPDATE`` to delete it, else ``FOR NO KEY UPDATE``,
    which does not wait for a transaction that wrote an event to it."""
    locked = _lock_application(application)
    endpoint = (
        WebhookEndpoint.objects.select_for_update(no_key=not delete)
        .filter(application_id=locked.pk, public_code=code)
        .first()
    )
    if endpoint is None:
        raise NotFound
    return locked, endpoint


def _in_order(events: Iterable[WebhookEventType]) -> list[str]:
    """The events' values in ``WebhookEventType``'s order, each once."""
    wanted = set(events)
    return [event.value for event in WebhookEventType if event in wanted]


def _state(endpoint: WebhookEndpoint) -> dict[str, Any]:
    """What an Audit Event says of an endpoint: never its URL or a secret."""
    return {"events": list(endpoint.events), "active": endpoint.is_active}


def _overlap(endpoint: WebhookEndpoint) -> dict[str, Any]:
    """When the old secret ends, as an Audit Event stores a time. The key
    names no secret, since ``record_event`` redacts one that does."""
    ends_at = previous_secret_ends_at(endpoint)
    return {
        "overlap_ends_at": DjangoJSONEncoder().default(ends_at) if ends_at else None
    }
