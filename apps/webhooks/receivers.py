"""Signal receivers that write webhook events (#85, ADR 0135).

``WebhooksConfig.ready()`` imports this module, which connects them. Each
runs inside the transaction that made the change (the timing contract in
``apps.matches.signals`` and ``apps.ratings.signals``): an error here rolls the change back.
"""

from typing import Any

from django.dispatch import receiver

from apps.matches.models import Match
from apps.matches.signals import match_confirmed, match_corrected, match_voided
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.signals import rating_changed
from apps.webhooks.models import WebhookEventType
from apps.webhooks.outbox import record_match_event, record_rating_event
from apps.webhooks.payloads import match_data, match_updated_data


@receiver(match_confirmed, sender=Match, dispatch_uid="webhooks.match_confirmed")
def on_match_confirmed(
    sender: type[Match], match: Match, correction: bool = False, **kwargs: Any
) -> None:
    """``match.confirmed``, except for a match that is confirmed as a
    correction: ``match.updated`` already says so."""
    if correction:
        return
    record_match_event(WebhookEventType.MATCH_CONFIRMED, match, match_data(match))


@receiver(match_corrected, sender=Match, dispatch_uid="webhooks.match_corrected")
def on_match_corrected(
    sender: type[Match], match: Match, correction: Match, **kwargs: Any
) -> None:
    """``match.updated`` about the old match, which names the new one."""
    record_match_event(
        WebhookEventType.MATCH_UPDATED, match, match_updated_data(match, correction)
    )


@receiver(match_voided, sender=Match, dispatch_uid="webhooks.match_voided")
def on_match_voided(sender: type[Match], match: Match, **kwargs: Any) -> None:
    """``match.deleted``: the match is voided and nothing replaces it."""
    record_match_event(WebhookEventType.MATCH_DELETED, match, match_data(match))


@receiver(rating_changed, sender=RatingHistory, dispatch_uid="webhooks.rating_changed")
def on_rating_changed(
    sender: type[RatingHistory],
    history: RatingHistory,
    previous: RatingState | None,
    state: RatingState | None,
    **kwargs: Any,
) -> None:
    """``rating.updated``, when the change shows in the event."""
    record_rating_event(history, previous, state)
