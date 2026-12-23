"""The rating card addresses (issue #717, ADR 0149), mounted at
``/api/v1/rating-cards``.

``create_rating_cards`` signs card addresses for a Partner Application's
server. It reads nothing about any player, so its answer cannot say whether
an OPEN Code exists or who linked the application: the card decides that,
each time it loads (``apps.embed.cards.card_player``).
"""

import time
from datetime import UTC, datetime

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from ninja import Router
from ninja.errors import HttpError

from apps.embed.cards import RATING_CARD_URL_SECONDS, card_token
from apps.embed.schemas import RatingCardOut, RatingCardsIn, RatingCardsOut
from apps.partners.auth import PartnerAuth, partner_application
from apps.partners.scopes import Scope
from config.api_errors import ErrorResponse
from config.throttling import partner_throttle

CLIENT_CREDENTIALS_ONLY = (
    "Use a client credentials token from your server, not a player's token."
)

router = Router(tags=["partner"])


@router.post(
    "",
    response={200: RatingCardsOut, 403: ErrorResponse},
    auth=PartnerAuth(scopes=[Scope.RATINGS_READ]),
    throttle=partner_throttle,
    operation_id="create_rating_cards",
)
def create_rating_cards(
    request: HttpRequest, response: HttpResponse, payload: RatingCardsIn
) -> RatingCardsOut:
    """Card addresses for up to 100 players, to show their rating cards on
    your website.

    Call it from your server with a client credentials token that has
    `ratings:read`, and put each `url` in an iframe, or each `card` in the
    `<open-rating-card>` element. An address works for one hour, so ask again
    when you build the page. Browsers show the card only on the sites in your
    application's `card_origins`.

    Every well-formed OPEN Code gets an address, whether or not a player has
    it: the answer never says who linked your application. The card shows a
    rating only while the player has your application linked with
    `ratings:read`. Otherwise it says "Rating not available".

    A malformed code is a 422 on its field. A player's token gets a 403.
    """
    if request.auth.user_id is not None:  # type: ignore[attr-defined]
        raise HttpError(403, CLIENT_CREDENTIALS_ONLY)
    client_id = partner_application(request).client_id
    # Read before signing, in whole seconds like the signature, so the time
    # given is never later than the real one.
    expires = int(time.time()) + RATING_CARD_URL_SECONDS
    response["Cache-Control"] = "no-store"
    return RatingCardsOut(
        expires_at=datetime.fromtimestamp(expires, UTC),
        cards=[_card(request, client_id, code) for code in payload.players],
    )


def _card(request: HttpRequest, client_id: str, code: str) -> RatingCardOut:
    token = card_token(client_id, code)
    path = reverse("linked_rating_card", args=[token])
    origin: str = settings.BACKEND_URL
    url = f"{origin}{path}" if origin else request.build_absolute_uri(path)
    return RatingCardOut(player=code, card=token, url=url)
