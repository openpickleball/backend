"""Public status signals for email and webhooks (#605, ADR 0112).

The status page reads these operations, mounted at /api/v1/status/ next
to the rating status (``apps.ratings.api.status_router``). Each needs no
sign-in, is throttled per client IP only (``ClientIPThrottle``, ADR
0030), is sent with ``Cache-Control: no-store``, and answers 200 with one
field, ``status``: ``ok`` or ``delayed``. No queue name, host, worker
count, queue depth, age, count, or error ever leaves here.
"""

from typing import Literal

from django.http import HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Field, Router, Schema
from ninja.decorators import decorate_view

from apps.emails.status import email_status
from apps.webhooks.status import webhook_status
from config.throttling import ClientIPThrottle

# Public: no sign-in, throttled per client IP only.
status_router = Router(tags=["status"])


class ServiceStatusOut(Schema):
    """Whether one OPEN service is keeping up. For the public status page."""

    status: Literal["ok", "delayed"] = Field(
        description=(
            "delayed when the service's work has waited longer than its "
            "threshold; ok otherwise, including when nothing is waiting."
        )
    )


@status_router.get(
    "/email",
    response=ServiceStatusOut,
    auth=None,
    throttle=ClientIPThrottle("status_email"),
    operation_id="status_email",
)
@decorate_view(never_cache)
def status_email(request: HttpRequest) -> ServiceStatusOut:
    """Whether OPEN is sending its emails.

    Public, for the status page. ``delayed`` means an email OPEN queued
    (a sign-up code, a password reset, a match notice) has waited longer
    than the threshold to be sent. Nothing waiting is ``ok``.
    """
    return ServiceStatusOut(status=email_status())


@status_router.get(
    "/webhooks",
    response=ServiceStatusOut,
    auth=None,
    throttle=ClientIPThrottle("status_webhooks"),
    operation_id="status_webhooks",
)
@decorate_view(never_cache)
def status_webhooks(request: HttpRequest) -> ServiceStatusOut:
    """Whether OPEN is sending webhook events to partners.

    Public, for the status page. ``delayed`` means an event has been due
    longer than the threshold and OPEN has not tried its endpoint in that
    time. A partner's receiver that is slow or failing is not OPEN's
    delay: its endpoint is being tried, its events wait for their next
    retry, or the endpoint rests after failures, for up to an hour when
    the receiver asks with Retry-After. Nothing waiting is ``ok``.
    """
    return ServiceStatusOut(status=webhook_status())
