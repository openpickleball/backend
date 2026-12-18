"""The public rating card, framed by any website (issue #96, ADR 0140).

``GET /embed/v1/players/{code}/card?theme=&size=`` is the one place a rating
is shown without sign-in, and only for a player ``public_card_shown``
allows: an adult with an active Account who turned ``public_card`` on.
Anyone else, an unknown or malformed code, and a player with no singles or
doubles rating get one neutral card, with the same status and headers, so
the answer never says why.

The page is plain HTML from Django, with no script. It reads and sets no
cookie (``apps.embed.middleware``), and there is no JSON form of it and no
CORS header. It is the one route any site may frame: its own policy
replaces the site's, and it has no ``X-Frame-Options``. It only shows
values the engine gave and the backend stored, formatted for reading: no
rating is computed here (hard rule 2).
"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from functools import wraps
from typing import Final

from csp.constants import NONE, SELF
from csp.decorators import csp, csp_exempt
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_safe

from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.public_card import public_card_shown
from apps.public_ids.codes import CodeType, normalize
from apps.ratings.cache import RESPONSE_SECONDS
from apps.ratings.models import RatingState
from apps.ratings.reliability import ReliabilityLevel
from apps.ratings.schemas import rating_out
from apps.ratings.stats import SHARED_KEYS
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    client_ip_bucket,
)

# Any site may frame the card: it shows only what the player made public,
# and has no form, script, or cookie to misuse. Nothing else is allowed but
# OPEN's own stylesheet and images.
CARD_POLICY: Final = {
    "default-src": [NONE],
    "style-src": [SELF],
    "img-src": [SELF],
    "base-uri": [NONE],
    "form-action": [NONE],
    "frame-ancestors": ["*"],
}


class Theme(StrEnum):
    AUTO = "auto"
    LIGHT = "light"
    DARK = "dark"


class Size(StrEnum):
    COMPACT = "compact"
    FULL = "full"


class CardThrottle(FixedWindowThrottle):
    """Per client IP limits from ``EMBED_CARD_THROTTLE_PER_MINUTE`` and
    ``EMBED_CARD_THROTTLE_PER_DAY``: one page can hold many cards."""

    def bucket(self, request: HttpRequest) -> str | None:
        return client_ip_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.EMBED_CARD_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.EMBED_CARD_THROTTLE_PER_DAY, DAY),
        )


card_throttle = CardThrottle("embed_card")

_LEVEL_WORDS: Final = {
    ReliabilityLevel.NEW: "New",
    ReliabilityLevel.BUILDING: "Building",
    ReliabilityLevel.RELIABLE: "Reliable",
}


@dataclass(frozen=True)
class CardRating:
    """One rating as the card shows it: text, ready to print."""

    name: str
    rating: str
    reliability: int
    level: str
    provisional: bool
    demonstration: bool
    updated_at: datetime


def _card_rating(state: RatingState) -> CardRating:
    out = rating_out(state, own=False)
    return CardRating(
        name=str(RatingFormat(state.rating_format).label),
        rating=f"{out.rating:.2f}",
        # Down, so 59.6 never reads as 60 next to Building.
        reliability=math.floor(out.reliability),
        level=_LEVEL_WORDS[out.reliability_level],
        provisional=out.provisional or not out.established,
        demonstration=out.demonstration,
        updated_at=out.updated_at.astimezone(UTC),
    )


def _shown_player(raw_code: str) -> Player | None:
    """The player whose card may be shown, or None for anyone else.

    An unknown code and a player who did not turn the card on run the same
    one query.
    """
    code = normalize(raw_code, CodeType.PLAYER)
    if code is None:
        return None
    player = (
        Player.objects.select_related("account", "privacy")
        .only(
            "public_code",
            "birth_year",
            "birth_month",
            "account__is_active",
            "privacy__public_card",
        )
        .filter(public_code=code, privacy__public_card=True, account__is_active=True)
        .first()
    )
    if player is None or not public_card_shown(player):
        return None
    return player


def _card_ratings(player: Player) -> list[CardRating]:
    """The singles and doubles ratings, in that order. A doubles category
    names the gender division (ADR 0024), so it is never read."""
    states = {
        state.rating_format: state
        for state in RatingState.objects.filter(
            player=player, rating_format__in=SHARED_KEYS
        )
    }
    return [_card_rating(states[key]) for key in SHARED_KEYS if key in states]


def _choice[T: StrEnum](value: str | None, options: type[T], default: T) -> T:
    """``value`` as one of ``options``, or ``default``, so a typo in an
    embed never breaks it."""
    try:
        return options(value or "")
    except ValueError:
        return default


def _render(request: HttpRequest, raw_code: str | None) -> HttpResponse:
    """The card for ``raw_code``, or the neutral card for None.

    Rendered without the request, so no context processor touches a user,
    a session, or a CSRF token.
    """
    player = None if raw_code is None else _shown_player(raw_code)
    ratings = [] if player is None else _card_ratings(player)
    context: dict[str, object] = {
        "theme": _choice(request.GET.get("theme"), Theme, Theme.AUTO),
        "size": _choice(request.GET.get("size"), Size, Size.COMPACT),
        "ratings": ratings,
    }
    if player is not None and ratings:
        code = str(player.public_code)
        context["code"] = code
        context["profile_url"] = f"{settings.OPEN_PUBLIC_PROFILE_URL}{code}"
        context["updated_at"] = max(rating.updated_at for rating in ratings)
    return HttpResponse(render_to_string("embed/card.html", context))


type _CardView = Callable[[HttpRequest, str], HttpResponse]


def _card_headers(view: _CardView) -> _CardView:
    """Headers of every card, the throttled one included."""

    @wraps(view)
    def wrapped(request: HttpRequest, code: str) -> HttpResponse:
        response = view(request, code)
        response["Referrer-Policy"] = "no-referrer"
        # A player's card is for the page that holds it, not a search result.
        response["X-Robots-Tag"] = "noindex"
        return response

    return wrapped


def _throttled(view: _CardView) -> _CardView:
    """Over the limit: the neutral card, as a 429 no cache keeps."""

    @wraps(view)
    def wrapped(request: HttpRequest, code: str) -> HttpResponse:
        if card_throttle.allow_request(request):
            return view(request, code)
        response = _render(request, None)
        response.status_code = 429
        response["Retry-After"] = str(max(1, math.ceil(card_throttle.wait() or 1)))
        response["Cache-Control"] = "no-store"
        return response

    return wrapped


# Read-only and cookie-free, so there is nothing for a CSRF check to protect;
# with it, a POST would be a 403 before the 405.
@csrf_exempt
@require_safe
@csp(CARD_POLICY)
# Always enforced, so a report-only copy of the site's policy would only
# report the framing the card allows. django-csp types a view as taking the
# request only.
@csp_exempt(REPORT_ONLY=True)  # type: ignore[arg-type]
@xframe_options_exempt
@_card_headers
@_throttled
def rating_card(request: HttpRequest, code: str) -> HttpResponse:
    """A player's public rating card, or the neutral card."""
    response = _render(request, code)
    response["Cache-Control"] = f"public, max-age={RESPONSE_SECONDS}"
    return response
