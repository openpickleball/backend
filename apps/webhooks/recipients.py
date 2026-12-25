"""Which endpoints may have a webhook event (#85, ADR 0135).

The one place that decides who is told about a player or a match, and a
security boundary (hard rule 8). ``apps.webhooks.outbox`` asks it before
it writes an event, and ``outbox.recheck_event`` asks again before each try
to send one, so a link, a grant, or an approval that ended in between stops it.

An event never tells an application more than it could read for itself:

- Every event: the application may act (``is_approved``), holds
  ``webhooks:manage``, and the endpoint is on and asked for the type.
- ``rating.updated``: it holds ``ratings:read``, has a link that counts to
  the player (``applications_linked_to``), and the player's ratings are
  shared with partners (``ratings_shared_with_partners``).
- ``match.*``: it holds ``matches:read``, submitted the match, and may
  still read it (``partner_readable``). A link to a participant gives
  nothing: that application cannot read the match.

A Webhook Test Event (#88, ADR 0138) holds only made-up data, so it needs
no link, match, or data scope. It goes only in a sandbox.

Everything is read from the database, never from a caller's instance.
"""

from collections.abc import Collection

from django.db.models import Q

from apps.matches.models import Match
from apps.matches.permissions import partner_readable
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, scopes_for
from apps.platform_links.services import applications_linked_to
from apps.players.models import Player
from apps.players.sharing import ratings_shared_with_partners
from apps.sandbox.checks import in_sandbox
from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventType


def _endpoints(
    event_type: WebhookEventType,
    scope: Scope,
    condition: Q,
    endpoint_ids: Collection[int] | None,
) -> list[WebhookEndpoint]:
    """The active endpoints that asked for ``event_type``, in id order,
    whose application holds ``webhooks:manage`` and ``scope`` now. One
    query. The URL and the secrets are not loaded."""
    found = WebhookEndpoint.objects.filter(
        condition, disabled_at__isnull=True, events__contains=[event_type]
    )
    if endpoint_ids is not None:
        found = found.filter(pk__in=endpoint_ids)
    needed = {Scope.WEBHOOKS_MANAGE, scope}
    return [
        endpoint
        for endpoint in found.select_related("application")
        .defer("url", "secret", "previous_secret")
        .order_by("pk")
        if needed <= scopes_for(endpoint.application)
    ]


def rating_recipients(
    player_id: int, *, endpoint_ids: Collection[int] | None = None
) -> list[WebhookEndpoint]:
    """The endpoints that may hear about this player's rating, of
    ``endpoint_ids`` only when given. One query when there is none."""
    found = _endpoints(
        WebhookEventType.RATING_UPDATED,
        Scope.RATINGS_READ,
        Q(application__in=applications_linked_to(player_id)),
        endpoint_ids,
    )
    if not found:
        return []
    player = Player.objects.select_related("account").get(pk=player_id)
    return found if ratings_shared_with_partners(player) else []


def _readable(application: PartnerApplication, match: Match) -> bool:
    """Whether ``application`` submitted ``match`` and may read it now."""
    return (
        match.submitted_by_application_id == application.pk
        and Match.objects.filter(partner_readable(application), pk=match.pk).exists()
    )


def rating_match_code(
    application: PartnerApplication, match: Match | None
) -> str | None:
    """The OPEN Code of the match behind a rating change, when this
    application may read that match, else None. No query for a match it
    did not submit."""
    if match is None or Scope.MATCHES_READ not in scopes_for(application):
        return None
    return match.public_code if _readable(application, match) else None


def match_recipients(
    event_type: WebhookEventType,
    match: Match,
    *,
    endpoint_ids: Collection[int] | None = None,
) -> list[WebhookEndpoint]:
    """The endpoints that may hear about this match: those of the
    application that submitted it, while it may read it. No query for a
    match an Account submitted."""
    if match.submitted_by_application_id is None:
        return []
    found = _endpoints(
        event_type,
        Scope.MATCHES_READ,
        Q(application_id=match.submitted_by_application_id),
        endpoint_ids,
    )
    if not found or not _readable(found[0].application, match):
        return []
    return found


def event_still_allowed(event: WebhookEvent) -> bool:
    """Whether the event's own endpoint may still have it."""
    endpoint_ids = [event.endpoint_id]
    if event.is_test:
        return in_sandbox() and bool(
            _endpoints(
                WebhookEventType(event.event_type),
                Scope.WEBHOOKS_MANAGE,
                Q(),
                endpoint_ids,
            )
        )
    if event.player_id is not None:
        return bool(rating_recipients(event.player_id, endpoint_ids=endpoint_ids))
    assert event.match is not None  # noqa: S101 - for mypy: webhooks_event_type_fits_links
    return bool(
        match_recipients(
            WebhookEventType(event.event_type), event.match, endpoint_ids=endpoint_ids
        )
    )
