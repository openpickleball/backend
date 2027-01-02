"""The emails of the partner apps: the approval of a Partner Application, to
its owner (#430), and an AI assistant that connected, to the player (#944).

``approve_application`` registers ``send_approval_email`` as a
``transaction.on_commit`` callback when its outcome is ``APPROVED``: a
single approval, a platform's second approval, or a widening. A
platform's first approval, an unchanged approval, a refusal, and a
rolled back transaction send nothing.

The callback reads the application and its owner Account again and
queues the email (``templates/partners/email/application_approved_*``)
through ``apps.emails.services.queue_email`` to the owner's login
address. It sends nothing to a missing or inactive owner, or to a
deletion's placeholder address, nor when the application may no longer
act (``is_approved``: a suspension or revocation committed first). The
email names the application's ``client_id``, the Scope Set granted (or,
for an AI assistant, that it has none and still needs the Log in with
OPEN approval, #942), and
the time in UTC to the minute: never the application's name, purpose, secret, or a link. A failure is
logged with the application's row id and the error class only, and never
fails the approval, which has already committed.

The token endpoint registers ``send_assistant_connected_email`` the same way
when a code of an AI assistant is exchanged, never for a refresh (ADR 0191).
It goes to the player's login address, and to nobody when the Account is
inactive or has not verified that address. It names the assistant, the one
text another person wrote that an OPEN email holds: moderators reviewed it,
and the player saw it on the consent page. It also holds the time in UTC,
the day the access ends, a link to the connected apps page, and OPEN's
security contact: never a ``client_id``, a return address, a token, or an IP
address.
"""

import logging
from datetime import UTC, datetime
from typing import Final

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives

from apps.accounts.addresses import has_verified_login_address
from apps.accounts.deletion import is_deleted_email
from apps.accounts.email_change import security_contact
from apps.emails.rendering import render_email, utc_minute
from apps.emails.services import queue_email
from apps.partners.scopes import ScopeSet

logger = logging.getLogger(__name__)

APPLICATION_APPROVED: Final = "partners/email/application_approved"
ASSISTANT_CONNECTED: Final = "partners/email/assistant_connected"


def render_approval_email(
    to: str,
    *,
    client_id: str,
    scope_set: str,
    at: datetime,
    is_assistant: bool = False,
) -> EmailMultiAlternatives:
    """The approval email to ``to``. ``scope_set`` is a granted
    ``ScopeSet`` value, or none for an AI assistant (#942)."""
    return render_email(
        APPLICATION_APPROVED,
        to,
        {
            "client_id": client_id,
            "is_assistant": is_assistant,
            "scope_set_label": str(ScopeSet(scope_set).label).lower(),
            # Submitter is the widest set: there is nothing wider to ask for.
            "can_widen": ScopeSet(scope_set) != ScopeSet.SUBMITTER,
            "approved_at": utc_minute(at),
        },
    )


def send_approval_email(application_pk: int) -> None:
    """Queue the approval email (an on_commit callback of the approval).

    Reads the application and its owner again. Sends nothing when either
    is gone, the application may not act now (not approved, suspended, or
    revoked: ``is_approved``), or the owner is inactive or has a
    deletion's placeholder address.
    """
    from apps.partners.models import PartnerApplication

    try:
        application = (
            PartnerApplication.objects.select_related("user")
            .filter(pk=application_pk)
            .first()
        )
        if (
            application is None
            or not application.is_approved
            or application.approved_at is None
        ):
            return
        owner = application.user
        if owner is None or not owner.is_active or is_deleted_email(owner.email):
            return
        message = render_approval_email(
            owner.email,
            client_id=application.client_id,
            scope_set=application.scope_set,
            at=application.approved_at,
            is_assistant=application.is_assistant,
        )
        queue_email(message, template=APPLICATION_APPROVED)
    except Exception as error:
        logger.error(
            "Could not queue the approval email for partner application %s (%s).",
            application_pk,
            type(error).__name__,
        )


def render_assistant_connected_email(
    to: str, *, name: str, at: datetime, ends_at: datetime
) -> EmailMultiAlternatives:
    """The email to ``to`` about the AI assistant called ``name``, which
    connected at ``at`` and may read until ``ends_at``."""
    ends = ends_at.astimezone(UTC)
    return render_email(
        ASSISTANT_CONNECTED,
        to,
        {
            "name": " ".join(name.split()),
            "connected_at": utc_minute(at),
            "ends_on": f"{ends.day} {ends:%B %Y}",
            "connected_apps_url": f"{settings.FRONTEND_URL}/profile/connected-apps",
            "contact": security_contact(),
        },
    )


def send_assistant_connected_email(
    application_pk: int, account_pk: int, at: datetime, ends_at: datetime
) -> None:
    """Queue the email about a connected AI assistant (an on_commit callback
    of the exchange). Reads the application and the Account again."""
    from apps.partners.models import PartnerApplication

    try:
        application = PartnerApplication.objects.filter(pk=application_pk).first()
        account = get_user_model()._default_manager.filter(pk=account_pk).first()
        if (
            application is None
            or account is None
            or not account.is_active
            or not has_verified_login_address(account)
        ):
            return
        message = render_assistant_connected_email(
            account.email, name=application.name, at=at, ends_at=ends_at
        )
        queue_email(message, template=ASSISTANT_CONNECTED)
    except Exception as error:
        logger.error(
            "Could not queue the email about a connected AI assistant, "
            "partner application %s (%s).",
            application_pk,
            type(error).__name__,
        )
