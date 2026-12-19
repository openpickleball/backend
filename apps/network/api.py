"""The public network stats (#580, ADR 0143).

``GET /api/v1/status/network`` (``get_network_status``), mounted next to
the other public status operations: no sign-in, only the per client IP
throttle. It reads the one stored ``NetworkSnapshot`` row and counts
nothing. The 200 and the 304 carry ``Cache-Control: public, max-age=300``
(``private`` when middleware adds a cookie, ``config.cookie_cache``) and
a strong ETag; no other answer does.
"""

import hashlib
from typing import Final

from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.utils.cache import get_conditional_response, patch_cache_control
from ninja import Router
from ninja.errors import HttpError

from apps.network.models import COUNT_FIELDS, SNAPSHOT_PK, NetworkSnapshot
from apps.network.schemas import NetworkCountOut, NetworkStatusOut
from apps.ratings.schemas import DEMONSTRATION_RATINGS
from config.api_errors import ErrorResponse
from config.throttling import ClientIPThrottle

CACHE_SECONDS: Final = 300
NOT_READY_MESSAGE: Final = "The network stats are not ready yet."

# Public: no sign-in, throttled per client IP only.
router = Router(tags=["status"])


def _status_out(snapshot: NetworkSnapshot) -> NetworkStatusOut:
    counts: dict[str, int | None] = {
        name: getattr(snapshot, name) for name in COUNT_FIELDS
    }
    return NetworkStatusOut(
        generated_at=snapshot.generated_at,
        demonstration=DEMONSTRATION_RATINGS,
        last_replay_as_of=snapshot.last_replay_as_of,
        last_replay_config_version=snapshot.last_replay_config_version or None,
        last_replay_config_fingerprint=(
            snapshot.last_replay_config_fingerprint or None
        ),
        **{
            name: NetworkCountOut(count=count, below_threshold=count is None)
            for name, count in counts.items()
        },
    )


@router.get(
    "/network",
    response={200: NetworkStatusOut, 304: None, 503: ErrorResponse},
    auth=None,
    throttle=ClientIPThrottle("status_network"),
    operation_id="get_network_status",
)
def get_network_status(
    request: HttpRequest, response: HttpResponse
) -> NetworkStatusOut | HttpResponseBase:
    """How much OPEN is used: matches, rated players, organizers, and partners.

    Public: no sign-in. Every count covers all of OPEN and is rounded down
    to the nearest 10; a count under 10 is null with ``below_threshold``
    true, which also covers zero. Show it as "fewer than 10". The last
    replay's as-of date, config version, and config fingerprint are as
    stored. OPEN counts about every 15 minutes, and the answer may be
    cached for five minutes: send its ETag back in ``If-None-Match`` to
    get 304 until OPEN counts again. 503 before the first count.
    """
    snapshot = NetworkSnapshot.objects.filter(pk=SNAPSHOT_PK).first()
    if snapshot is None:
        raise HttpError(503, NOT_READY_MESSAGE)
    body = _status_out(snapshot)
    etag = f'"{hashlib.sha256(body.model_dump_json().encode()).hexdigest()}"'
    # On the 200 (the temporal response) and the 304 copied from it only: a
    # 429 or an error answer must never be cached publicly.
    response["ETag"] = etag
    patch_cache_control(response, public=True, max_age=CACHE_SECONDS)
    # If-None-Match only: for other conditional headers Django may answer an
    # empty 412, which this operation does not declare.
    if "If-None-Match" in request.headers:
        conditional = get_conditional_response(request, etag=etag, response=response)
        if conditional is not None and conditional.status_code == 304:
            return conditional
    return body
