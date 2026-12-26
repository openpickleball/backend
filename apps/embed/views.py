"""The rating card, framed by the sites of an app the player linked (issue
#96, ADR 0140; issue #717, ADR 0149).

``GET /embed/v2/cards/{token}?theme=&size=`` is the one place a rating is
shown without an OPEN sign-in, and only for a player ``card_player``
(``apps.embed.cards``) allows on this application's card. Anyone else gets
one neutral card, with the same status, body, and queries, and the same
headers for every token of one application, so the answer never says why.
Only the application's own ``card_origins`` may frame it.

``GET /embed/v1/players/{code}/card`` is the first version, whose address
named only a player. It is the neutral card for every code, for the pages
that still use it.

The card looks like the OPEN app's own ratings card (the frontend's
``ratings-card.svelte`` and ``reliability-meter``): the same tiles in the
same order, words, ring, and colors. Change them together.

The page is plain HTML from Django, with no script. It reads and sets no
cookie (``apps.embed.middleware``), and there is no JSON form of it and no
CORS header. The two cards are the only routes a site may frame: their own
policy replaces the site's, and they have no ``X-Frame-Options``. It only
shows
values the engine gave and the backend stored, formatted for reading: no
rating is computed here (hard rule 2).

``GET /embed/v1/card.js`` is the script behind ``<open-rating-card>`` (issue
#121). It puts that same card in a frame on a website's page, and draws
nothing itself.
"""

import hashlib
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from functools import wraps
from pathlib import Path
from typing import Concatenate, Final

from csp.constants import NONE, SELF
from csp.decorators import csp, csp_exempt
from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.template.loader import render_to_string
from django.utils.cache import (
    get_conditional_response,
    patch_cache_control,
    patch_vary_headers,
)
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_safe

from apps.embed.cards import (
    SignedCard,
    card_application,
    card_player,
    read_card_token,
)
from apps.matches.models import RatingFormat
from apps.partners.models import PartnerApplication
from apps.partners.registration import card_origin
from apps.players.models import Player
from apps.ratings.cache import RESPONSE_SECONDS
from apps.ratings.display import LEVEL_WORDS, two_decimals
from apps.ratings.models import RatingState
from apps.ratings.reliability import ReliabilityLevel
from apps.ratings.schemas import DEMONSTRATION_RATINGS, rating_out
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    client_ip_bucket,
)

# Any site may frame the v1 card: it shows nothing of anyone, and has no
# form, script, or cookie to misuse. Nothing else is allowed but OPEN's own
# stylesheet, images, and fonts. A v2 card names its own sites instead
# (``_linked_policy``).
CARD_POLICY: Final[Mapping[str, list[str]]] = {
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


def _card_rating(state: RatingState) -> CardRating:
    out = rating_out(state, own=False)
    filled = _LEVEL_PARTS[out.reliability_level]
    return CardRating(
        rating=two_decimals(out.rating),
        # The stored level only, as in the app: no reliability number.
        level=LEVEL_WORDS[out.reliability_level],
        ring=tuple((path, part < filled) for part, path in enumerate(_RING)),
        provisional=out.provisional or not out.established,
        demonstration=out.demonstration,
        updated_at=out.updated_at.astimezone(UTC),
    )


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


def _pilot_words() -> bool:
    """Whether the label says "pilot rating" (#858). Read on each request."""
    return DEMONSTRATION_RATINGS and settings.PILOT_OPEN


def _render(request: HttpRequest, player: Player | None) -> HttpResponse:
    """The card of ``player``, or the neutral card for None.

    Rendered without the request, so no context processor touches a user,
    a session, or a CSRF token.
    """
    context: dict[str, object] = {
        "theme": _choice(request.GET.get("theme"), Theme, Theme.AUTO),
        "size": _choice(request.GET.get("size"), Size, Size.COMPACT),
        # Which words the label uses (#858). Also in the neutral card's title,
        # so it must not depend on the player.
        "pilot_open": _pilot_words(),
    }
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


type _CardView[**P] = Callable[Concatenate[HttpRequest, P], HttpResponse]


def _card_headers[**P](view: _CardView[P]) -> _CardView[P]:
    """Headers of every card, the throttled one included."""

    @wraps(view)
    def wrapped(
        request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs
    ) -> HttpResponse:
        response = view(request, *args, **kwargs)
        response["Referrer-Policy"] = "no-referrer"
        # A player's card is for the page that holds it, not a search result.
        response["X-Robots-Tag"] = "noindex"
        return response

    return wrapped


def _throttled[**P](view: _CardView[P]) -> _CardView[P]:
    """Over the limit: the neutral card, as a 429 no cache keeps. Both
    versions of the card count toward one budget."""

    @wraps(view)
    def wrapped(
        request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs
    ) -> HttpResponse:
        if card_throttle.allow_request(request):
            return view(request, *args, **kwargs)
        response = _render(request, None)
        response.status_code = 429
        response["Retry-After"] = str(max(1, math.ceil(card_throttle.wait() or 1)))
        response["Cache-Control"] = "no-store"
        return response

    return wrapped


def _card(request: HttpRequest, player: Player | None) -> HttpResponse:
    response = _render(request, player)
    # Private: a shared cache would go on showing the card to new visitors
    # after the player removed the app.
    response["Cache-Control"] = f"private, max-age={RESPONSE_SECONDS}"
    return response


# Read-only and cookie-free, so there is nothing for a CSRF check to protect;
# with it, a POST would be a 403 before the 405.
@csrf_exempt
@require_safe
@csp(dict(CARD_POLICY))
# Always enforced, so a report-only copy of the site's policy would only
# report the framing the card allows. django-csp types a view as taking the
# request only.
@csp_exempt(REPORT_ONLY=True)  # type: ignore[arg-type]
@xframe_options_exempt
@_card_headers
@_throttled
def rating_card(request: HttpRequest, code: str) -> HttpResponse:
    """The neutral card, whatever ``code`` is. Its address names only a
    player, so OPEN cannot tell whether the player linked the site that
    shows it (ADR 0149)."""
    return _card(request, None)


def _linked_policy(application: PartnerApplication | None) -> dict[str, list[str]]:
    """The policy of an application's cards: only its own sites may frame
    them, or none. Every origin is checked again on its way into the
    header."""
    stored = [] if application is None else application.card_origin_list
    origins = [origin for origin in stored if card_origin(origin) == origin]
    return {**CARD_POLICY, "frame-ancestors": origins or [NONE]}


@csrf_exempt
@require_safe
@csp_exempt(REPORT_ONLY=True)  # type: ignore[arg-type]
@xframe_options_exempt
def linked_rating_card(request: HttpRequest, token: str) -> HttpResponseBase:
    """An application's rating card of a player who linked it, or the
    neutral card.

    The framing depends only on the token's signature and its application,
    never on the player or why the card is neutral, and is the same over the
    limit.
    """
    card = read_card_token(token)
    application = None if card is None else card_application(card.client_id)
    response = _linked_card(request, card, application)
    patch_vary_headers(response, ["Sec-Fetch-Dest"])
    # What django-csp's own decorator does, with a policy known only now.
    return csp(_linked_policy(application))(lambda _: response)(request)


@_card_headers
@_throttled
def _linked_card(
    request: HttpRequest,
    card: SignedCard | None,
    application: PartnerApplication | None,
) -> HttpResponse:
    if card is None or application is None:
        return _card(request, None)
    dest = request.headers.get("Sec-Fetch-Dest")
    return _card(request, card_player(card, application, fetch_dest=dest))


# Beside this module, not under static/: each has one address, with no hash,
# so a website's page never has to change.
_CARD_SCRIPT_SECONDS: Final = 3600


# The name card_v2.js gives the frame, which a screen reader reads out, and
# the one it has while PILOT_OPEN is on (#858).
_FRAME_TITLE: Final = b'frame.title = "OPEN rating";'
_PILOT_FRAME_TITLE: Final = b'frame.title = "Pilot rating from OPEN";'


def _script(name: str) -> bytes:
    return Path(__file__).with_name(name).read_bytes()


def _with_etag(content: bytes) -> tuple[bytes, str]:
    return content, f'"{hashlib.sha256(content).hexdigest()}"'


def _pilot_script(content: bytes) -> bytes:
    """The script with the pilot's frame title and no other change."""
    if content.count(_FRAME_TITLE) != 1:
        raise RuntimeError("card_v2.js must set its frame title exactly once.")
    return content.replace(_FRAME_TITLE, _PILOT_FRAME_TITLE)


_CARD_SCRIPT: Final = _with_etag(_script("card.js"))
_LINKED_CARD_SCRIPT: Final = _with_etag(_script("card_v2.js"))
_PILOT_CARD_SCRIPT: Final = _with_etag(_pilot_script(_script("card_v2.js")))


# Public, unlike a card: the same bytes for everyone, with nothing of a player.
@csrf_exempt
@require_safe
def card_script(request: HttpRequest) -> HttpResponse:
    """The first script, for the v1 card. Only its heights may change, with
    the second script's."""
    return _script_response(request, *_CARD_SCRIPT)


@csrf_exempt
@require_safe
def linked_card_script(request: HttpRequest) -> HttpResponse:
    """The script that defines ``<open-rating-card>`` for a signed card. In
    the pilot it differs only in the frame's title."""
    if _pilot_words():
        return _script_response(request, *_PILOT_CARD_SCRIPT)
    return _script_response(request, *_LINKED_CARD_SCRIPT)


def _script_response(request: HttpRequest, content: bytes, etag: str) -> HttpResponse:
    response = HttpResponse(content, content_type="text/javascript; charset=utf-8")
    response["ETag"] = etag
    patch_cache_control(response, public=True, max_age=_CARD_SCRIPT_SECONDS)
    # A 304 keeps these headers. A 412 gets none, so no cache keeps it.
    conditional = get_conditional_response(request, etag=etag, response=response)
    return response if conditional is None else conditional
