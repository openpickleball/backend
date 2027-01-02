"""What OPEN refuses, counted by the hour (#816, ADR 0165).

Failed sign-ins and two-factor codes, requests over a limit, partner tokens,
outbound requests, and admin visits that were refused. Each is a total, split
at most by a reason from the lists below (OD2). Never an address, an IP
address, an Account, an application, a path, a user agent, or a hash of one
(OD3, OD4).

**Counting comes after the answer.** The code that refuses calls ``note()``,
which only adds to a counter in this thread's memory. The write happens on
Django's ``request_finished``, after the server sent the last byte. So neither
the write nor a Valkey that hangs shows in an answer, or in how long it takes:
that could tell whether an address has an Account. A Celery task writes after
its end. ``begin()`` and ``finish()`` are called by the signal receivers in
``apps/operations/apps.py`` and ``config/celery.py``. Elsewhere, such as in a
management command, ``note()`` writes at once.

**One hash for each hour,** because these counts are hourly at the finest
(OD8). It expires at a time that the hour alone decides. A time to live that
starts again at each write would show to the second when somebody last failed
to sign in. The readiness check adds a ``ticks`` field to the same hash every
few seconds, which says that counting worked (OD23), and hides when a refusal
was last written.
"""

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded
from django.http import HttpRequest, HttpResponseBase

from config import counters

logger = logging.getLogger(__name__)


class Kind(StrEnum):
    FAILED_SIGN_INS = "failed_sign_ins"
    FAILED_SECOND_FACTORS = "failed_second_factors"
    RATE_LIMITED = "rate_limited"
    PARTNER_TOKENS = "partner_tokens"
    TOKEN_EXCHANGES = "token_exchanges"  # noqa: S105 - a count's name
    EXCHANGE_CALLERS = "exchange_callers"
    API_TOKENS = "api_tokens"
    OUTBOUND = "outbound"
    ADMIN_VISITS = "admin_visits"


OTHER: Final = "other"
# The labels of each kind. They are stored, so a renamed one starts again.
REASONS: Final[Mapping[Kind, tuple[str, ...]]] = {
    Kind.FAILED_SIGN_INS: (),
    Kind.FAILED_SECOND_FACTORS: (),
    Kind.RATE_LIMITED: (
        # allauth's limits: ACCOUNT_RATE_LIMITS and MFA_RATE_LIMITS.
        "login",
        "login_failed",
        "signup",
        "reset_password",
        "reset_password_from_key",
        "confirm_email",
        "reauthenticate",
        "change_password",
        "manage_email",
        "change_sign_in_method",
        "provider_callback",
        "webauthn_login",
        # The scope of each throttle of the API (config/throttling.py).
        "account",
        "partner",
        "oauth",
        "oauth_assistant",
        "oauth_assistant_player",
        "token_exchange",
        "token_exchange_client",
        "embed_card",
        "status_email",
        "status_webhooks",
        "status_network",
        "status_ratings",
        "list_listed_organizers",
        "assistant_reads",
        "player_search",
        "assistant_search",
        "rankings",
        "rating-simulation",
        "data_export",
        "linked_apps",
        "linked_app_removal",
        "profile_picture",
        "picture_report",
        "club_members",
        "club_invite",
        "club_report",
        "club_picture",
        "club_picture_report",
        "organizer_invite",
        "organizer_report",
        "organizer_verification_request",
        "account_verification_request",
        "organizer_verification_check",
        "account_verification_check",
        "webhook_url_check",
        OTHER,
    ),
    Kind.PARTNER_TOKENS: (
        # An access token (apps/partners/auth.py).
        "invalid_token",
        "not_approved",
        "account_or_client",
        "insufficient_scope",
        # The errors of the token and revoke endpoints (RFC 6749, section
        # 5.2, RFC 7009, section 2.2.1, and RFC 8707, section 2).
        "invalid_client",
        "invalid_grant",
        "invalid_request",
        "invalid_scope",
        "invalid_target",
        "unauthorized_client",
        "unsupported_grant_type",
        OTHER,
    ),
    # The MCP server's token exchange (apps/partners/exchange_view.py, #945):
    # failures of a caller with the server's secret. A hold, a limit, and a
    # player's token that only expired are none.
    Kind.TOKEN_EXCHANGES: (
        "invalid_request",
        "invalid_subject_token",
        "unsupported_grant_type",
        OTHER,
    ),
    # Calls there without the secret. Any stranger can send them, so they are
    # a kind of their own: they never hide or excuse the failures above.
    Kind.EXCHANGE_CALLERS: (),
    # Bearer tokens that an operation for AI assistants refused
    # (apps/partners/assistant_auth.py, #946). Any stranger can send those too.
    Kind.API_TOKENS: (),
    # RefusalReason of apps/outbound_http/client.py, which imports this
    # module. A test compares them.
    Kind.OUTBOUND: (
        "syntax",
        "scheme",
        "credentials",
        "port",
        "host",
        "ip_literal_form",
        "address",
        "dns",
        OTHER,
    ),
    Kind.ADMIN_VISITS: ("not_staff", "no_second_factor", "no_permission", OTHER),
}
TICKS: Final = "ticks"
HOUR_SECONDS: Final = 60 * 60

_time = time.time


class _Noted(threading.local):
    """What this thread noted, or None outside a request and a task."""

    fields: Counter[str] | None = None


_noted = _Noted()


def forget() -> None:
    """Be outside a request again. For tests."""
    _noted.fields = None


# Noting


def note(kind: Kind, reason: str = "") -> None:
    """Count one refusal. It changes nothing for the caller: it raises no
    error of its own, and in a request or a task it waits for nothing."""
    field = str(kind)
    if reasons := REASONS[kind]:
        field = f"{kind}:{reason if reason in reasons else OTHER}"
    _add(field)


def mark() -> None:
    """Note that this process counts, so a quiet hour is zero and not a gap."""
    _add(TICKS)


def _add(field: str) -> None:
    if _noted.fields is None:
        _write(Counter([field]))
    else:
        _noted.fields[field] += 1


def is_noted(kind: Kind) -> bool:
    """Whether this request or task has noted a refusal of ``kind``."""
    prefix = f"{kind}:" if REASONS[kind] else kind
    return any(field.startswith(prefix) for field in _noted.fields or ())


# Writing


def begin() -> None:
    """A request or a task starts. What an earlier one left is dropped."""
    _noted.fields = Counter()


def finish() -> None:
    """It has ended: write what it noted, if anything."""
    fields, _noted.fields = _noted.fields, None
    if fields:
        _write(fields)


def _hour(at: float) -> int:
    return int(at // HOUR_SECONDS * HOUR_SECONDS)


def _key(at: float) -> str:
    return f"open-counters:security:{_hour(at)}"


def _write(fields: Counter[str]) -> None:
    try:
        now = _time()
        key = _key(now)
        counters.write(
            [
                *(("HINCRBY", key, field, count) for field, count in fields.items()),
                # Not when this write was: see the top of this module.
                ("EXPIREAT", key, _hour(now) + HOUR_SECONDS + counters.KEEP_SECONDS),
            ]
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # Counting must never change the work.
        logger.warning("A refusal was not counted: %s", type(exc).__name__)


def read_hour(start: float) -> dict[str, int]:
    """What the hour from ``start`` counted. Empty when nothing was counting.
    Raises when Valkey fails."""
    [found] = counters.read([("HGETALL", _key(start))])
    return {name: int(count) for name, count in found.items()}


# allauth's own limits

# The limit behind a 429 at each of allauth's paths that has one, by the names
# in ACCOUNT_RATE_LIMITS and MFA_RATE_LIMITS. A path with two limits has one
# name for both. A test drives each limit.
_ALLAUTH_LIMITS: Final = {
    "auth/login": "login",
    "auth/signup": "signup",
    "auth/signup/age-check": "signup",
    "auth/signup/password-check": "signup",
    "auth/provider/signup": "signup",
    "auth/password/request": "reset_password",
    "auth/password/reset": "reset_password_from_key",
    "auth/email/verify/resend": "confirm_email",
    "auth/reauthenticate": "reauthenticate",
    "auth/webauthn/login": "webauthn_login",
    "account/password/change": "change_password",
    "account/email": "manage_email",
    "account/authenticators/totp": "change_sign_in_method",
    "account/authenticators/webauthn": "change_sign_in_method",
    "account/authenticators/recovery-codes": "change_sign_in_method",
    "account/providers": "change_sign_in_method",
}
_ALLAUTH_PREFIXES: Final = ("/_allauth/browser/v1/", "/_allauth/app/v1/")


class SecurityCountsMiddleware:
    """Counts a 429 of allauth's own limits, by the name of the limit.

    allauth has no hook for a refusal. The failed sign-in lockout notes itself
    (``apps/accounts/lockout.py``), so a request that has noted a limit is
    left alone. The answer never changes.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        if response.status_code == 429 and not is_noted(Kind.RATE_LIMITED):
            for prefix in _ALLAUTH_PREFIXES:
                if request.path_info.startswith(prefix):
                    path = request.path_info.removeprefix(prefix)
                    note(Kind.RATE_LIMITED, _ALLAUTH_LIMITS.get(path, OTHER))
        return response
