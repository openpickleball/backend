"""The email to a Partner Application's owner when OPEN turns a webhook
endpoint off (#87, ADR 0137).

``services.turn_off_failing`` calls ``queue_disabled_email`` in the
transaction that turns the endpoint off, so the two commit together: a
killed worker sends no email about an endpoint that is still on, and loses
none about one that is off. The task that sends it is queued after the
commit, and the email sweep finds a row whose task was lost
(``apps.emails.services.queue_email``).

It goes to the owner Account's login address, as the approval email does
(#430), never to the application's security contact, whose stated purpose
is security problems. A missing or inactive owner, or a deletion's
placeholder address, gets none. The application and the owner are read
without a lock: Account deletion holds the Account and then deletes
events, so waiting for it here could deadlock.

The email names the ``client_id``, the endpoint's OPEN Code, and the time
in UTC to the minute: never the URL, its host, a secret, the application's
name, an event, or an answer, and it holds no link. A failure is logged
with the endpoint's row id and the error class only, and the endpoint
stays off.
"""

import logging
from datetime import datetime
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded
from django.core.mail import EmailMultiAlternatives
from django.db import transaction

from apps.accounts.deletion import is_deleted_email
from apps.emails.rendering import render_email, utc_minute
from apps.emails.services import queue_email
from apps.webhooks.models import WebhookEndpoint

logger = logging.getLogger(__name__)

ENDPOINT_DISABLED: Final = "webhooks/email/endpoint_disabled"


def render_disabled_email(
    to: str, *, client_id: str, endpoint_code: str, at: datetime
) -> EmailMultiAlternatives:
    """The email to ``to`` about the endpoint OPEN turned off ``at`` this
    time."""
    return render_email(
        ENDPOINT_DISABLED,
        to,
        {
            "client_id": client_id,
            "endpoint_code": endpoint_code,
            "disabled_at": utc_minute(at),
        },
    )


def queue_disabled_email(endpoint: WebhookEndpoint, *, at: datetime) -> None:
    """Store the email about ``endpoint``, turned off ``at`` this time, in
    the caller's transaction. Never fails the turn off, except at the
    task's time limit, which undoes it as a whole."""
    try:
        # A savepoint, so a database error here leaves the caller's
        # transaction usable.
        with transaction.atomic():
            application = endpoint.application
            owner = application.user
            if owner is None or not owner.is_active or is_deleted_email(owner.email):
                return
            message = render_disabled_email(
                owner.email,
                client_id=application.client_id,
                endpoint_code=endpoint.public_code,
                at=at,
            )
            queue_email(message, template=ENDPOINT_DISABLED)
    except SoftTimeLimitExceeded:
        raise
    except Exception as error:
        logger.error(
            "Could not queue the turn off email for webhook endpoint %s (%s).",
            endpoint.pk,
            type(error).__name__,
        )
