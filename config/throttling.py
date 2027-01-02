"""Fixed-window throttles for the OPEN API (issue #34, ADR 0030).

ninja's built-in throttles are not used: ``AuthRateThrottle`` keys on a hash
of ``str(request.auth)``, the Account's email, and their read and write of
a count is not atomic. These throttles count instead with ``cache.add``
then ``cache.incr`` in the default cache. The increment itself is atomic
on the Redis and local memory caches (Redis INCR), so concurrent requests
on several web instances and workers never lose a count. Django's Redis
``incr`` checks that the key exists before its INCR, so an eviction in
between creates the counter again with no expiry; ``_count`` sets the
expiry again whenever a count is 1.

Each request is counted against a list of windows (a minute and a day; a
throttle can add a window for some requests, as player search does for a
search with a region, #384).
Each window is a fixed window: one counter per scope, window name, bucket,
and window index (``int(now // period)``), kept until its window ends
plus a margin. Windows are checked in order, and a later window counts the
request only when every earlier one allowed it, so a burst the minute
limit refuses does not use up the day. Fixed windows allow a burst of up
to twice a limit across a window edge. Accepted.

- ``AccountThrottle`` keys by the signed-in Account's primary key, never
  its email. A request with no Account is not counted (ninja checks auth
  first, so a 401 never reaches a throttle). ``account_throttle`` is the
  one instance every first-party router shares.
- ``ClientIPThrottle`` keys by the client IP from the request header named
  by the ``CLIENT_IP_HEADER`` setting, and nothing else: never
  ``X-Forwarded-For``, ``Forwarded``, or ``REMOTE_ADDR`` (``REMOTE_ADDR``
  is the proxy). A missing or invalid value, a comma list included, falls
  into one shared bucket. An IPv4-mapped IPv6 address counts as its IPv4
  address, and other IPv6 addresses count by their /64 prefix, so a client
  cannot rotate addresses within its /64 to escape the limit. App
  Platform replaces a ``do-connecting-ip`` header the client sent: the
  check passed on production (#62).
  The OAuth token, revoke, and authorize endpoints' throttle
  (``apps.partners.views``, ADR 0068) already keys on ``client_ip_bucket``, so it relies on the
  same header. So does the rating card's
  (``apps.embed.views.CardThrottle``, #96, ADR 0140).
- ``PartnerThrottle`` keys a partner operation's request by its Partner
  Application's primary key (``request.auth.application_id``, #119), so
  every token of one application shares one budget and two applications
  never share one. Its own bucket never reads the token's pk, an
  Account, or an email. A request on an operation whose auth list also
  takes ``account_auth``, authenticated by an Account, is passed to
  ``account_throttle``, so it spends that Account's one budget. Any other
  auth, and a token without an application, is counted in
  ``FALLBACK_BUCKET``. ``partner_throttle`` is the one instance every
  partner operation shares. django-oauth-toolkit 3.4.1 has no ninja
  throttle (its ``contrib.ninja`` holds only the auth class), so this
  one is OPEN's; revisit when a release adds one.
- ``AssistantPlayerThrottle`` and ``AssistantThrottle``
  (``apps.partners.throttles``, #943) limit an AI assistant at the token
  endpoint: each of its players, and all of them together. Their caller
  gives the bucket (``allow_bucket``), not the request. So does that of
  ``TokenExchangeThrottle`` (``apps.partners.exchange_view``, #945), which
  limits the MCP server's token exchanges for each player.
- ``AppOrAssistantThrottle`` (``apps.partners.throttles``, #946) is the one
  throttle of an operation that takes an AI assistant's API token beside the
  session. It counts the token in ``AssistantReadThrottle``, by the player's
  Account, and the session in the throttle it is given.

Rates are read from settings on every request, so ``override_settings``
and a changed environment take effect at once.

ninja builds one throttle list per operation and shares it across requests
and threads, so nothing about a request is stored on ``self``. What
``wait()`` needs (the latest end of the refusing window and of any later
window already full) is kept in a ``threading.local``: ninja calls
``wait()``, with no request, right after ``allow_request`` returns False,
on the same thread. ninja asks every
throttle on an operation, so an operation has exactly one throttle.

A refusal is counted by the throttle's scope, for the staff Security tab
(``config/security_counts.py``, #816). A new scope goes in its list.
"""

import ipaddress
import math
import threading
import time
from collections.abc import Callable

from django.conf import settings
from django.core.cache import cache as default_cache
from django.http import HttpRequest
from ninja.throttling import BaseThrottle

from config import security_counts
from config.security_counts import Kind

MINUTE = 60
DAY = 24 * 60 * 60
# Extra seconds a counter outlives the end of its window, so it is never
# dropped while its window is still open.
THROTTLE_TIMEOUT_MARGIN = 60
# The one bucket for every request without a valid client IP.
FALLBACK_BUCKET = "unknown"
_IPV6_PREFIX = 64

Windows = tuple[tuple[str, int, int], ...]


class FixedWindowThrottle(BaseThrottle):
    """A throttle that counts each request in fixed windows.

    A subclass gives ``bucket``, what a request is counted under (None
    to not count it), and ``limits``, the (name, limit, period in seconds)
    windows, checked in order. One whose windows depend on the request
    overrides ``limits_for`` too.
    """

    cache = default_cache
    # A plain function, so tests can replace the clock.
    timer: Callable[[], float] = staticmethod(time.time)

    def __init__(self, scope: str) -> None:
        self.scope = scope
        self._refused = threading.local()

    def bucket(self, request: HttpRequest) -> str | None:
        raise NotImplementedError

    def limits(self) -> Windows:
        raise NotImplementedError

    def limits_for(self, request: HttpRequest) -> Windows:
        """The windows ``request`` counts in: ``limits()`` for every request.

        Override it when some requests count in a window the others do not.
        """
        return self.limits()

    def _count(self, key: str, timeout: int) -> int:
        """Add one to a window's counter and return the new count.

        ``timeout`` is the seconds until the window ends, plus
        ``THROTTLE_TIMEOUT_MARGIN``.

        If the counter expires or is evicted between ``add`` and ``incr``
        (``incr`` raises ``ValueError``), try once more, then allow the
        request (count 0) rather than fail it. Django's Redis cache runs
        ``incr`` as EXISTS then INCR, so an eviction between those two
        creates the counter again at 1 with no expiry. A count of 1 sets
        the expiry again with ``touch``, so every counter has an expiry.
        """
        for _ in range(2):
            self.cache.add(key, 0, timeout)
            try:
                count = int(self.cache.incr(key))
            except ValueError:
                continue
            if count == 1:
                self.cache.touch(key, timeout)
            return count
        return 0

    def allow_request(self, request: HttpRequest) -> bool:
        return self._allow(self.bucket(request), self.limits_for(request))

    def allow_bucket(self, bucket: str) -> bool:
        """``allow_request`` for a caller that has no request to read the
        bucket from, or has read it already (#943)."""
        return self._allow(bucket, self.limits())

    def count_request(self, request: HttpRequest) -> None:
        """Count ``request`` and nothing else (#943): it is answered
        already, so a full window refuses and reports nothing."""
        self._add(self.bucket(request), self.limits_for(request))

    def check_cache(self, request: HttpRequest) -> None:
        """Read one counter of ``request``, so that a cache that cannot
        count fails now, before the caller queries the database (#943)."""
        bucket = self.bucket(request)
        for name, _limit, period in self.limits_for(request)[:1]:
            self.cache.get(self._key(name, str(bucket), int(self.timer() // period)))

    def _allow(self, bucket: str | None, windows: Windows) -> bool:
        self._refused.retry_after = self._add(bucket, windows)
        if self._refused.retry_after is None:
            return True
        security_counts.note(Kind.RATE_LIMITED, self.scope)
        return False

    def _add(self, bucket: str | None, windows: Windows) -> float | None:
        """Count one request in each window until one is full. The seconds
        until it may be tried again, or None when none is full."""
        if bucket is None:
            return None
        now = self.timer()
        for index, (name, limit, period) in enumerate(windows):
            window = int(now // period)
            key = self._key(name, bucket, window)
            end = float((window + 1) * period)
            timeout = math.ceil(end - now) + THROTTLE_TIMEOUT_MARGIN
            if self._count(key, timeout) > limit:
                end = max(end, self._full_window_end(windows[index + 1 :], bucket, now))
                return max(1.0, end - now)
        return None

    def _key(self, name: str, bucket: str, window: int) -> str:
        return f"throttle:{self.scope}:{name}:{bucket}:{window}"

    def _full_window_end(self, windows: Windows, bucket: str, now: float) -> float:
        """The latest end of the windows already full, or 0 when none is.

        A later window is only read, never counted, so a request an earlier
        window refuses does not use it up. A request stays refused until
        every full window has ended, so ``Retry-After`` waits for them too.
        """
        latest = 0.0
        for name, limit, period in windows:
            window = int(now // period)
            count = self.cache.get(self._key(name, bucket, window), 0)
            if isinstance(count, int) and count >= limit:
                latest = max(latest, float((window + 1) * period))
        return latest

    def wait(self) -> float | None:
        retry_after: float | None = getattr(self._refused, "retry_after", None)
        return retry_after


def account_bucket(request: HttpRequest) -> str | None:
    """The signed-in Account's primary key, or None when there is none."""
    account_pk = getattr(getattr(request, "auth", None), "pk", None)
    return None if account_pk is None else str(account_pk)


class AccountThrottle(FixedWindowThrottle):
    """Per-Account limits from ``API_ACCOUNT_THROTTLE_PER_MINUTE`` and
    ``API_ACCOUNT_THROTTLE_PER_DAY``."""

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.API_ACCOUNT_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.API_ACCOUNT_THROTTLE_PER_DAY, DAY),
        )


ClientAddress = ipaddress.IPv4Address | ipaddress.IPv6Network


def client_ip(request: HttpRequest) -> ClientAddress | None:
    """The client IP from ``CLIENT_IP_HEADER`` only, or None.

    None for a missing or invalid value, a comma list included. An
    IPv4-mapped IPv6 address is its IPv4 address; any other IPv6 address
    is its /64 network. ``X-Forwarded-For``, ``Forwarded``, and
    ``REMOTE_ADDR`` are never read. The API throttles and allauth's rate
    limits and user sessions (``AccountAdapter.get_client_ip``) both use
    this, so they always agree (#100).
    """
    meta_key = "HTTP_" + settings.CLIENT_IP_HEADER.upper().replace("-", "_")
    value = request.META.get(meta_key)
    if not isinstance(value, str):
        return None
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        prefix = int(address) >> (128 - _IPV6_PREFIX) << (128 - _IPV6_PREFIX)
        return ipaddress.IPv6Network((prefix, _IPV6_PREFIX))
    return address


def client_ip_bucket(request: HttpRequest) -> str:
    """The client IP bucket for a request, from ``CLIENT_IP_HEADER`` only."""
    address = client_ip(request)
    return FALLBACK_BUCKET if address is None else str(address)


class ClientIPThrottle(FixedWindowThrottle):
    """Per client IP limits from ``API_CLIENT_IP_THROTTLE_PER_MINUTE`` and
    ``API_CLIENT_IP_THROTTLE_PER_DAY``, for public operations."""

    def bucket(self, request: HttpRequest) -> str | None:
        return client_ip_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.API_CLIENT_IP_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.API_CLIENT_IP_THROTTLE_PER_DAY, DAY),
        )


# The throttle every first-party router that needs sign-in shares.
account_throttle = AccountThrottle("account")


def partner_bucket(request: HttpRequest) -> str | None:
    """The Partner Application's primary key, or None when the request's
    auth is not an access token.

    A token without an application (``PartnerAuth`` refuses one) is
    counted in ``FALLBACK_BUCKET``, never left uncounted.
    """
    # Imported here: config.throttling loads before the app registry.
    from oauth2_provider.models import get_access_token_model

    auth = getattr(request, "auth", None)
    if not isinstance(auth, get_access_token_model()):
        return None
    application_id = auth.application_id
    return FALLBACK_BUCKET if application_id is None else str(application_id)


class PartnerThrottle(FixedWindowThrottle):
    """Per Partner Application limits from ``API_PARTNER_THROTTLE_PER_MINUTE``
    and ``API_PARTNER_THROTTLE_PER_DAY``, for partner operations (#119).

    A request authenticated by an Account (on an operation that also
    takes ``account_auth``) goes to ``account_throttle`` instead, and
    ``wait()`` then answers with its wait. Which one decided is kept in
    the same ``threading.local``. Any other auth is counted here in
    ``FALLBACK_BUCKET``, never left uncounted or keyed by its pk.
    """

    def __init__(self, scope: str, account: FixedWindowThrottle) -> None:
        super().__init__(scope)
        self.account = account

    def bucket(self, request: HttpRequest) -> str | None:
        bucket = partner_bucket(request)
        return FALLBACK_BUCKET if bucket is None else bucket

    def limits(self) -> Windows:
        return (
            ("minute", settings.API_PARTNER_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.API_PARTNER_THROTTLE_PER_DAY, DAY),
        )

    def allow_request(self, request: HttpRequest) -> bool:
        # Imported here: config.throttling loads before the app registry.
        from django.contrib.auth import get_user_model

        self._refused.by_account = False
        if isinstance(getattr(request, "auth", None), get_user_model()):
            self._refused.by_account = True
            return self.account.allow_request(request)
        return super().allow_request(request)

    def wait(self) -> float | None:
        if getattr(self._refused, "by_account", False):
            return self.account.wait()
        return super().wait()


# The throttle every partner operation (``PartnerAuth``) shares.
partner_throttle = PartnerThrottle("partner", account_throttle)
