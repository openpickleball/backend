"""The public rating card, framed by any website (issue #96, ADR 0140).

``GET /embed/v1/players/{code}/card?theme=&size=`` is the one place a rating
is shown without sign-in, and only for a player ``public_card_shown``
allows: an adult with an active Account who turned ``public_card`` on.
Anyone else, and an unknown or malformed code, gets one neutral card, with
the same status and headers, so the answer never says why.

The card looks like the OPEN app's own ratings card (the frontend's
``ratings-card.svelte`` and ``reliability-meter``): the same tiles in the
same order, words, ring, and colors. Change them together.

The page is plain HTML from Django, with no script. It reads and sets no
cookie (``apps.embed.middleware``), and there is no JSON form of it and no
CORS header. It is the one route any site may frame: its own policy
replaces the site's, and it has no ``X-Frame-Options``. It only shows
values the engine gave and the backend stored, formatted for reading: no
rating is computed here (hard rule 2).

``GET /embed/v1/card.js`` is the script behind ``<open-rating-card>`` (issue
#121). It puts that same card in a frame on a website's page, and draws
nothing itself.
"""

import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from functools import wraps
from pathlib import Path
from typing import Final

from csp.constants import NONE, SELF
from csp.decorators import csp, csp_exempt
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string
from django.utils.cache import get_conditional_response, patch_cache_control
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
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    client_ip_bucket,
)

# Any site may frame the card: it shows only what the player made public,
# and has no form, script, or cookie to misuse. Nothing else is allowed but
# OPEN's own stylesheet, images, and fonts.
CARD_POLICY: Final = {
    "default-src": [NONE],
    "style-src": [SELF],
    "img-src": [SELF],
    "font-src": [SELF],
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

# Doubles, then singles, as in the app. No doubles category is ever here:
# it names the gender division (ADR 0024).
_TILES: Final = (RatingFormat.DOUBLES, RatingFormat.SINGLES)

_LEVEL_WORDS: Final = {
    ReliabilityLevel.NEW: "New",
    ReliabilityLevel.BUILDING: "Building",
    ReliabilityLevel.RELIABLE: "Reliable",
}
# How many of the ring's parts a level fills, as in the app.
_LEVEL_PARTS: Final = {
    ReliabilityLevel.NEW: 1,
    ReliabilityLevel.BUILDING: 2,
    ReliabilityLevel.RELIABLE: 3,
}
# The app's ring: three equal parts of a circle of radius 8 in a 20 by 20
# box, clockwise from the top, 30 degrees apart.
_RING: Final = (
    "M12.071 2.273A8 8 0 0 1 17.727 12.071",
    "M15.657 15.657A8 8 0 0 1 4.343 15.657",
    "M2.273 12.071A8 8 0 0 1 7.929 2.273",
)


@dataclass(frozen=True)
class CardRating:
    """One rating as the card shows it: text, ready to print."""

    rating: str
    level: str
    # The ring's parts: the path, and whether the level fills it.
    ring: tuple[tuple[str, bool], ...]
    provisional: bool
    demonstration: bool
    updated_at: datetime


@dataclass(frozen=True)
class Tile:
    name: str
    rating: CardRating | None


def _two_decimals(value: float) -> str:
    """``value`` as the app's ``toFixed(2)`` shows it: an exact tie goes up.

    Decimal takes the float's exact value, as ``toFixed`` does. Never pass it
    ``str(value)``: 4.005 is stored as slightly less, and shows as 4.00.
    """
    return str(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _card_rating(state: RatingState) -> CardRating:
    out = rating_out(state, own=False)
    filled = _LEVEL_PARTS[out.reliability_level]
    return CardRating(
        rating=_two_decimals(out.rating),
        # The stored level only, as in the app: no reliability number.
        level=_LEVEL_WORDS[out.reliability_level],
        ring=tuple((path, part < filled) for part, path in enumerate(_RING)),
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


def _tiles(player: Player) -> list[Tile]:
    """Doubles always has a tile, singles only with a rating: the app's rule."""
    ratings = {
        state.rating_format: _card_rating(state)
        for state in RatingState.objects.filter(player=player, rating_format__in=_TILES)
    }
    return [
        Tile(name=str(one.label), rating=ratings.get(one))
        for one in _TILES
        if one == RatingFormat.DOUBLES or one in ratings
    ]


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
    context: dict[str, object] = {
        "theme": _choice(request.GET.get("theme"), Theme, Theme.AUTO),
        "size": _choice(request.GET.get("size"), Size, Size.COMPACT),
    }
    player = None if raw_code is None else _shown_player(raw_code)
    if player is not None:
        code = str(player.public_code)
        tiles = _tiles(player)
        ratings = [tile.rating for tile in tiles if tile.rating is not None]
        context |= {
            "code": code,
            "profile_url": f"{settings.OPEN_PUBLIC_PROFILE_URL}{code}",
            "tiles": tiles,
            "demonstration": any(rating.demonstration for rating in ratings),
            "updated_at": max((r.updated_at for r in ratings), default=None),
        }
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
    # Private: a shared cache would go on showing the card to new visitors
    # after the player turned it off.
    response["Cache-Control"] = f"private, max-age={RESPONSE_SECONDS}"
    return response


# Beside this module, not under static/: it has one address, with no hash, so
# a website's page never has to change.
CARD_SCRIPT: Final = Path(__file__).with_name("card.js").read_bytes()
_CARD_SCRIPT_ETAG: Final = f'"{hashlib.sha256(CARD_SCRIPT).hexdigest()}"'
_CARD_SCRIPT_SECONDS: Final = 3600


# Public, unlike a card: the same bytes for everyone, with nothing of a player.
@csrf_exempt
@require_safe
def card_script(request: HttpRequest) -> HttpResponse:
    """The script that defines ``<open-rating-card>``."""
    response = HttpResponse(CARD_SCRIPT, content_type="text/javascript; charset=utf-8")
    response["ETag"] = _CARD_SCRIPT_ETAG
    patch_cache_control(response, public=True, max_age=_CARD_SCRIPT_SECONDS)
    # A 304 keeps these headers. A 412 gets none, so no cache keeps it.
    conditional = get_conditional_response(
        request, etag=_CARD_SCRIPT_ETAG, response=response
    )
    return response if conditional is None else conditional
