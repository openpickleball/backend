"""A Partner Application's webhook endpoints, at /api/v1/partner/webhooks
(#84, ADR 0134).

Seven partner operations, each with a ``webhooks:manage`` token
(``PartnerAuth``) and the per application throttle, through
``apps.webhooks.services``: create, list, read, update, delete, rotate the
signing secret, and send a Webhook Test Event (#88, ADR 0138), which is a
404 for every code outside a sandbox. ``apps.webhooks.delivery`` sends the events.

An application reaches only its own endpoints. Another application's
code, an unknown one, and a malformed one get the same 404, before any
URL in the body is checked or counted. A create or a URL change that is
about to resolve a name also counts ``WebhookURLCheckThrottle``, per
application, since a slow lookup holds a web worker. A URL that may not
be used is one 422 on ``body.url`` (``webhook_url``), whatever the
reason. Only the answers to the create and the rotation hold a secret.
Every answer that holds an endpoint is sent with ``Cache-Control:
no-store``, since its URL may hold a secret of the partner's own.

An application suspended, or narrowed to a Scope Set without the scope,
while its request ran gets the 401 or 403 ``PartnerAuth`` gives its next
request, and nothing is written.
"""

import math
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from typing import Annotated

from django.conf import settings
from django.http import Http404, HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Router, Status
from ninja.decorators import decorate_view
from ninja.errors import AuthenticationError, Throttled
from ninja.errors import ValidationError as NinjaValidationError

from apps.partners.auth import InsufficientScope, PartnerAuth, partner_application
from apps.partners.scopes import Scope
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from apps.webhooks import services
from apps.webhooks.schemas import (
    WebhookEndpointCreateIn,
    WebhookEndpointOut,
    WebhookEndpointSecretOut,
    WebhookEndpointUpdateIn,
    WebhookTestEventIn,
    WebhookTestEventOut,
    endpoint_out,
    secret_out,
    sent_test_event_out,
)
from config import security_counts
from config.api_errors import ErrorResponse
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.security_counts import Kind
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    partner_bucket,
    partner_throttle,
)

partner_router = Router(
    tags=["partner"],
    auth=PartnerAuth(scopes=[Scope.WEBHOOKS_MANAGE]),
    throttle=partner_throttle,
)

EndpointCode = Annotated[str, PublicCodePath(CodeType.WEBHOOK_ENDPOINT)]


class WebhookURLCheckThrottle(FixedWindowThrottle):
    """Webhook URL checks per Partner Application that resolve a name
    (#84), from ``API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE`` and
    ``API_WEBHOOK_URL_CHECK_THROTTLE_PER_DAY``.

    Not an operation throttle: the operations keep ``partner_throttle``,
    and the service counts this one through ``_count_lookup`` just before
    a lookup, after it found the endpoint. The rates are read on each
    request.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return partner_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.API_WEBHOOK_URL_CHECK_THROTTLE_PER_DAY, DAY),
        )


_url_check_throttle = WebhookURLCheckThrottle("webhook_url_check")


def _count_lookup(request: HttpRequest) -> None:
    """Count one name lookup, or answer 429 when the budget is used."""
    if not _url_check_throttle.allow_request(request):
        wait = _url_check_throttle.wait()
        raise Throttled(wait=None if wait is None else math.ceil(wait))


@contextmanager
def _service_errors(request: HttpRequest) -> Iterator[None]:
    """Turn the service's refusals into the API's errors."""
    try:
        yield
    except services.NotFound:
        raise Http404 from None
    except services.InvalidURL as error:
        raise NinjaValidationError(
            [{"loc": ("body", "url"), "type": "webhook_url", "msg": str(error)}]
        ) from None
    except (
        services.LimitReached,
        services.EndpointOff,
        services.EventNotChosen,
    ) as error:
        raise Conflict(error.code, str(error)) from None
    except services.ApplicationNotApproved:
        # As PartnerAuth refuses the application's next request.
        PartnerAuth._refuse(request, "not_approved")
        raise AuthenticationError from None
    except services.ScopeLost:
        security_counts.note(Kind.PARTNER_TOKENS, "insufficient_scope")
        raise InsufficientScope([Scope.WEBHOOKS_MANAGE]) from None


@partner_router.post(
    "/webhooks",
    response={201: WebhookEndpointSecretOut, 409: ErrorResponse},
    operation_id="create_webhook_endpoint",
    openapi_extra=conflict_responses(ConflictCode.WEBHOOK_ENDPOINT_LIMIT),
)
@decorate_view(never_cache)
def create_webhook_endpoint(
    request: HttpRequest, payload: WebhookEndpointCreateIn
) -> Status[WebhookEndpointSecretOut]:
    """Register a URL for events.

    OPEN sends each event as a signed `POST` with a JSON body. Check the
    signature with the endpoint's `secret`, and answer with a 2xx. After
    a 5xx, a 408, 425, or 429, or no answer, OPEN sends it again for about
    a day, with the same event ID. Any other 4xx and a redirect end it.

    The URL must be https on port 443, with no user name, password, or
    `#fragment`, and its name must resolve to public addresses only. Only
    the partner sandbox also takes `http://host.docker.internal:<port>`,
    your own machine. Any other URL is a 422 with code `webhook_url`, which
    never says why. The answer holds the signing `secret`, once: store it
    now, since OPEN never shows it again. If you lose the answer, find the
    endpoint in the list and rotate its secret. 409 when your application
    already has as many endpoints as it may keep (5 by default); one that is
    turned off counts too.

    OPEN looks up the URL's host name, so creates and URL changes that need a
    lookup share a lower limit of their own (5 a minute and 50 a day by
    default). Past it the answer is a 429 with a `Retry-After` header.
    """
    with _service_errors(request):
        issued = services.create_endpoint(
            partner_application(request),
            url=payload.url,
            events=payload.events,
            before_lookup=partial(_count_lookup, request),
        )
    return Status(201, secret_out(issued))


@partner_router.get(
    "/webhooks",
    response={200: list[WebhookEndpointOut]},
    operation_id="list_webhook_endpoints",
)
@decorate_view(never_cache)
def list_webhook_endpoints(request: HttpRequest) -> list[WebhookEndpointOut]:
    """Your application's webhook endpoints, oldest first. Never a signing
    secret."""
    endpoints = services.own_endpoints(partner_application(request))
    return [endpoint_out(endpoint) for endpoint in endpoints]


@partner_router.get(
    "/webhooks/{code}",
    response={200: WebhookEndpointOut, 404: ErrorResponse},
    operation_id="get_webhook_endpoint",
)
@decorate_view(never_cache)
def get_webhook_endpoint(
    request: HttpRequest, code: EndpointCode
) -> WebhookEndpointOut:
    """One of your application's webhook endpoints. Never its signing
    secret. Another application's endpoint and an unknown code get the
    same 404."""
    with _service_errors(request):
        return endpoint_out(services.get_endpoint(partner_application(request), code))


@partner_router.patch(
    "/webhooks/{code}",
    response={200: WebhookEndpointOut, 404: ErrorResponse},
    operation_id="update_webhook_endpoint",
)
@decorate_view(never_cache)
def update_webhook_endpoint(
    request: HttpRequest, code: EndpointCode, payload: WebhookEndpointUpdateIn
) -> WebhookEndpointOut:
    """Change an endpoint's URL, its events, or whether it is on.

    Send only what changes. `events` replaces the whole list. A new `url`
    is checked and limited as at registration, and keeps the signing
    secret: rotate the secret too if the old receiver should not have it.
    Another application's endpoint and an unknown code get the same 404.

    OPEN turns an endpoint off when it took no event for 72 hours and lost
    several (5 by default) on at least 3 different days, and emails your
    application's owner. Then `disabled_by_open` is true. Set `active` to
    true to turn it on again: a new `url` alone does not.
    """
    with _service_errors(request):
        endpoint = services.update_endpoint(
            partner_application(request),
            code,
            url=payload.url,
            events=payload.events,
            active=payload.active,
            before_lookup=partial(_count_lookup, request),
        )
    return endpoint_out(endpoint)


@partner_router.delete(
    "/webhooks/{code}",
    response={204: None, 404: ErrorResponse},
    operation_id="delete_webhook_endpoint",
)
def delete_webhook_endpoint(request: HttpRequest, code: EndpointCode) -> Status[None]:
    """Delete an endpoint with its URL, its signing secrets, and all its
    events, sent or not.

    This cannot be undone. To turn an endpoint off and keep it, set
    `active` to false instead: nothing is sent to it while it is off.
    Another application's endpoint and an unknown code get the same 404.
    """
    with _service_errors(request):
        services.delete_endpoint(partner_application(request), code)
    return Status(204, None)


@partner_router.post(
    "/webhooks/{code}/rotate-secret",
    response={200: WebhookEndpointSecretOut, 404: ErrorResponse},
    operation_id="rotate_webhook_secret",
)
@decorate_view(never_cache)
def rotate_webhook_secret(
    request: HttpRequest, code: EndpointCode
) -> WebhookEndpointSecretOut:
    """Give an endpoint a new signing secret.

    The answer holds the new `secret`, once: store it now. The old one
    stays valid until `previous_secret_expires_at` (24 hours by default).
    During that time each event is signed with both, so you can switch
    without dropping any. Rotating again during that time ends the older
    secret at once: only the secret the latest rotation replaced is kept.
    Another application's endpoint and an unknown code get the same 404.
    """
    with _service_errors(request):
        issued = services.rotate_secret(partner_application(request), code)
    return secret_out(issued)


@partner_router.post(
    "/webhooks/{code}/test",
    response={202: WebhookTestEventOut, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="send_webhook_test_event",
    openapi_extra=conflict_responses(
        ConflictCode.WEBHOOK_ENDPOINT_OFF, ConflictCode.WEBHOOK_EVENT_NOT_CHOSEN
    ),
)
def send_webhook_test_event(
    request: HttpRequest, code: EndpointCode, payload: WebhookTestEventIn
) -> Status[WebhookTestEventOut]:
    """Send one of your endpoints a test event. This works only in the
    partner sandbox that you run yourself: everywhere else, production
    included, the answer is a 404 for every code.

    OPEN signs the event, sends it, and tries it again like a real one. Its
    body has the same fields, with made-up values, and also `"test": true`,
    which no real event has. Its OPEN Codes belong to no record. The answer's
    `id` is the event's ID. OPEN does not wait for the delivery, so the event
    can arrive before the answer.

    The endpoint must be on and have asked for the event's type. Otherwise
    the answer is a 409, and nothing is sent. Another application's endpoint
    and an unknown code get the same 404.
    """
    with _service_errors(request):
        event = services.send_test_event(
            partner_application(request), code, payload.type
        )
    return Status(202, sent_test_event_out(event))
