"""The email change notice to the old address (#420, ADR 0081).

When a save changes an Account's login email (allauth's headless change
of address, staff in the admin, or any code), ``User.save()`` registers
``send_email_change_notice`` as a ``transaction.on_commit`` callback,
so a rolled back change queues nothing. It does so only when the old
address had a verified ``EmailAddress`` row for the Account, the change
is more than one of case, and neither address is a deletion's
placeholder. The callback reads the Account again and sends nothing to
an inactive one, or when the login is the old address again.

The notice names the time of the change, in UTC to the minute, and
OPEN's security contact as plain text. It names neither the old nor the
new address and holds no link, IP address, user agent, or request host.
"""

import logging
from datetime import datetime

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives

from apps.emails.rendering import render_email, utc_minute
from apps.emails.services import queue_email

logger = logging.getLogger(__name__)

EMAIL_CHANGED = "accounts/email/email_changed"
_MAILTO = "mailto:"


def _address(contact: str) -> str | None:
    """The address of a ``mailto:`` contact, without any query."""
    if not contact.startswith(_MAILTO):
        return None
    return contact.removeprefix(_MAILTO).partition("?")[0] or None


def security_contact() -> str:
    """OPEN's security contact as an email address, shown as plain text.

    ``SECURITY_TXT_CONTACT`` may be an https URL, which the notice must
    not carry (an email links only to the web app), so that case falls
    back to the address of ``SECURITY_TXT_CONTACT_DEFAULT``.
    """
    address = _address(settings.SECURITY_TXT_CONTACT)
    if address is None:
        address = _address(settings.SECURITY_TXT_CONTACT_DEFAULT)
    return str(address)


def render_email_change_notice(
    old_address: str, *, at: datetime
) -> EmailMultiAlternatives:
    """The email change notice to ``old_address``."""
    return render_email(
        EMAIL_CHANGED,
        old_address,
        {"changed_at": utc_minute(at), "contact": security_contact()},
    )


def send_email_change_notice(account_pk: int, old_address: str, at: str) -> None:
    """Queue the email change notice (an on_commit callback of the change).

    It reads the Account again and sends nothing to an inactive or
    missing one, or when its login is the old address again (the change
    was undone in the same transaction). A failure is logged with the error class only and never
    fails the change, which has already committed.
    """
    try:
        account = get_user_model()._default_manager.filter(pk=account_pk).first()
        if account is None or not account.is_active:
            return
        # The change was undone before it committed: nothing changed.
        if str(account.email).lower() == old_address.lower():
            return
        message = render_email_change_notice(old_address, at=datetime.fromisoformat(at))
        queue_email(message, template=EMAIL_CHANGED)
    except Exception as error:
        logger.error(
            "Could not queue an email change notice (%s).", type(error).__name__
        )
