"""The public email status (#605, ADR 0112).

``delayed`` means some queued email has been neither sent nor finally
failed within ``OPEN_EMAIL_DELAY_THRESHOLD_SECONDS``: the email worker or
its queue stopped, a queue message was lost, or a send failed with an
error on OPEN's side (the row is kept for the sweep). A row lives only
until it is sent or finally fails, and the send task's whole retry chain
(about 1440 seconds at worst) is shorter than the threshold's minimum,
so a provider retry alone is never reported; a backlog on a busy worker
can still add queue wait. One indexed query on ``created_at``; nothing
about the rows leaves this module.
"""

from datetime import timedelta
from typing import Literal

from django.conf import settings
from django.utils import timezone

from apps.emails.models import QueuedEmail


def email_status() -> Literal["ok", "delayed"]:
    """``delayed`` when a queued email is older than the threshold."""
    cutoff = timezone.now() - timedelta(
        seconds=settings.OPEN_EMAIL_DELAY_THRESHOLD_SECONDS
    )
    if QueuedEmail.objects.filter(created_at__lt=cutoff).exists():
        return "delayed"
    return "ok"
