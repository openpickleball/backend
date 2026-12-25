"""The email to a player whose profile picture a moderator removed
(#169, ADR 0107).

``moderator_remove_picture`` registers ``send_picture_removed_email`` as
a ``transaction.on_commit`` callback. The callback reads the Player and
its Account again and queues one email
(``templates/players/email/picture_removed_*``) to the login address. It
sends nothing to a missing or inactive Account or a deletion's
placeholder address. The email says whether uploads are now blocked. It
never names the reporter, the report's reason, or the moderator. A
failure is logged with the Player's row id and the error class only, and
never fails the removal, which has already committed.
"""

import logging
from typing import Final

from django.core.mail import EmailMultiAlternatives

from apps.accounts.deletion import is_deleted_email
from apps.emails.rendering import render_email
from apps.emails.services import queue_email

logger = logging.getLogger(__name__)

PICTURE_REMOVED: Final = "players/email/picture_removed"


def render_picture_removed_email(
    to: str, *, player_code: str, upload_blocked: bool
) -> EmailMultiAlternatives:
    """The picture removed email to ``to``."""
    return render_email(
        PICTURE_REMOVED,
        to,
        {"player_code": player_code, "upload_blocked": upload_blocked},
    )


def send_picture_removed_email(player_pk: int) -> None:
    """Queue the picture removed email (an on_commit callback)."""
    from apps.players.models import Player

    try:
        player = Player.objects.select_related("account").filter(pk=player_pk).first()
        if player is None:
            return
        account = player.account
        if not account.is_active or is_deleted_email(account.email):
            return
        message = render_picture_removed_email(
            account.email,
            player_code=player.public_code,
            upload_blocked=player.picture_upload_blocked,
        )
        queue_email(message, template=PICTURE_REMOVED)
    except Exception as error:
        logger.error(
            "Could not queue the picture removed email for player %s (%s).",
            player_pk,
            type(error).__name__,
        )
