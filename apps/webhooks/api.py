"""A Partner Application's webhook endpoints, at /api/v1/partner/webhooks
(#84, ADR 0134).

Six partner operations, each with a ``webhooks:manage`` token
(``PartnerAuth``) and the per application throttle, through
``apps.webhooks.services``: create, list, read, update, delete, and
rotate the signing secret. OPEN does not send events yet.

An application reaches only its own endpoints. Another application's
code, an unknown one, and a malformed one get the same 404, before any
URL in the body is checked. A URL that may not be used is one 422 on
``body.url`` (``webhook_url``), whatever the reason. Only the answers to
the create and the rotation hold a secret. Every answer that holds an
endpoint is sent with ``Cache-Control: no-store``, since its URL may hold
a secret of the partner's own.

An application suspended, or narrowed to a Scope Set without the scope,
while its request ran gets the 401 or 403 ``PartnerAuth`` gives its next
request, and nothing is written.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from django.http import Http404, HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Router, Status
from ninja.decorators import decorate_view
from ninja.errors import AuthenticationError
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
    endpoint_out,
    secret_out,
)
from config.api_errors import ErrorResponse
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import partner_throttle

partner_router = Router(
    tags=["partner"],
    auth=PartnerAuth(scopes=[Scope.WEBHOOKS_MANAGE]),
    throttle=partner_throttle,
)

EndpointCode = Annotated[str, PublicCodePath(CodeType.WEBHOOK_ENDPOINT)]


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
    except services.LimitReached as error:
        raise Conflict(error.code, str(error)) from None
    except services.ApplicationNotApproved:
        # As PartnerAuth refuses the application's next request.
        PartnerAuth._refuse(request, "invalid_token")
        raise AuthenticationError from None
    except services.ScopeLost:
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

    OPEN does not send events yet: you can register now, and nothing
    arrives until a later release.

    The URL must be https on port 443, with no user name or password, and
    its name must resolve to public addresses only. Any other URL is a 422
    with code `webhook_url`, which never says why. The answer holds the
    signing `secret`, once: store it now, since OPEN never shows it again.
    If you lose the answer, find the endpoint in the list and rotate its
    secret. 409 when your application already has as many endpoints as it
    may keep (5 by default); one that is turned off counts too.
    """
    with _service_errors(request):
        issued = services.create_endpoint(
            partner_application(request), url=payload.url, events=payload.events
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
    is checked as at registration, and keeps the signing secret: rotate
    the secret too if the old receiver should not have it. Another
    application's endpoint and an unknown code get the same 404.
    """
    with _service_errors(request):
        endpoint = services.update_endpoint(
            partner_application(request),
            code,
            url=payload.url,
            events=payload.events,
            active=payload.active,
        )
    return endpoint_out(endpoint)


@partner_router.delete(
    "/webhooks/{code}",
    response={204: None, 404: ErrorResponse},
    operation_id="delete_webhook_endpoint",
)
def delete_webhook_endpoint(request: HttpRequest, code: EndpointCode) -> Status[None]:
    """Delete an endpoint with its URL and signing secrets.

    To stop events for a while, set `active` to false instead. Another
    application's endpoint and an unknown code get the same 404.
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
    Once OPEN sends events, each one during that time is signed with both,
    so you can switch without dropping any. Rotating again during that
    time ends the older secret at once: only the secret the latest
    rotation replaced is kept. Another application's endpoint and an
    unknown code get the same 404.
    """
    with _service_errors(request):
        issued = services.rotate_secret(partner_application(request), code)
    return secret_out(issued)
