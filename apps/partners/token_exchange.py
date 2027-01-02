"""The token exchange of OPEN's own MCP server (issue #945, ADR 0159, ADR
0189). Security-sensitive (CLAUDE.md, hard rule 8).

An AI assistant holds a player's token that is good for the MCP server and
nothing else. For each request the server trades it here for an API token of
its own:

- ``exchange`` needs both the server's secret (``live_secret``) and the
  player's token. Neither alone gives anything.
- An API token lives ``API_TOKEN_SECONDS`` (60), or until the player's token
  or the server's secret ends, if that is sooner. Nothing makes one longer,
  and it has no refresh token.
- An API token is never more than the player's token it came from.
  ``find_api_token`` checks that one again by the same rule (``_allowed``),
  and that the server's secret still works, each time. So whatever ends one
  of them ends the API token at once: the player removing the assistant, a
  change of password, a first two-factor method, the end of the connection's
  90 days (#944, ADR 0191), a refresh, a suspension, Account deletion, or
  ``revoke_secrets``.

**Races.** ``exchange`` locks the Account ``FOR NO KEY UPDATE``, then the
application ``FOR KEY SHARE``, then the player's token ``FOR UPDATE``, the
order of a refresh (``apps.partners.oauth``), and decides on what it reads
after that. A removal, suspension, deletion, or change of password that
commits first is seen here. One that comes later ends the player's token, and
the API token with it.

The exchanges of one player wait for each other at the Account, where they
hold nothing yet. Never weaken that lock to the ``FOR KEY SHARE`` of a
refresh: they would hold the Account together while they wait for the token,
so a steady stream of them would keep a removal or a change of password
waiting until it fails.

Raw tokens and secrets are never stored, logged, or put in an exception. A
hash here is one SHA-256: each value is 256 random bits, so a slow password
hash would protect nothing more, and it would run on every request.
"""

import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final

from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.accounts.agreements import agreements_pending
from apps.accounts.mfa import mfa_status
from apps.accounts.social_adapter import lock_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.partners.models import API_TOKEN_SECONDS, AssistantApiToken, McpServerSecret
from apps.partners.oauth import _assistant_client, _is_assistant_scope, _stored
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.players.sharing import shared_with_partners

# The most rows one transaction of the daily cleanup deletes.
CLEANUP_BATCH: Final = 1000
# How long the secret before still works after a rotation: time to deploy
# the new one. Fixed, never a setting.
SECRET_OVERLAP: Final = timedelta(hours=1)

_TOKEN_BYTES: Final = 32
# What ``secrets.token_urlsafe(_TOKEN_BYTES)`` gives: 43 characters of the
# URL-safe base64 alphabet.
_RAW_SECRET: Final = re.compile(r"[A-Za-z0-9_-]{43}")
# Serializes changes of the secrets: two rotations at once would otherwise
# both see the same current one.
_LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"apps.partners.token_exchange.secrets").digest()[:8],
    signed=True,
)
# What a player's token brings along, read in the same query.
_OWNERS: Final = ("user__player", "application")


class BadPlayerToken(Exception):
    """The player's token may not be exchanged, whatever the reason."""


class ExpiredPlayerToken(BadPlayerToken):
    """The token is past its time, and nothing else is wrong with it.
    Ordinary: the assistant refreshes it next. Only for the counts, never for
    the answer."""


class BadServerSecret(Exception):
    """The server's secret ended while the exchange ran."""


class HoldReason(StrEnum):
    MFA = "mfa_required"
    AGREEMENTS = "agreements_required"


class Held(Exception):
    """The token is good, but its player has to do something in OPEN first."""

    def __init__(self, reason: HoldReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Exchanged:
    """The raw API token, which exists only here, and its whole seconds."""

    access_token: str = field(repr=False)
    expires_in: int


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()


def _secret_is_live(now: datetime, prefix: str = "") -> Q:
    return Q(**{f"{prefix}ends_at__isnull": True}) | Q(**{f"{prefix}ends_at__gt": now})


def live_secret(raw: str) -> McpServerSecret | None:
    """The stored secret ``raw`` is, while it works: the current one, or the
    one before it during the overlap. Anything that no ``rotate_secret`` could
    have made costs no query: any stranger can send it."""
    if not _RAW_SECRET.fullmatch(raw):
        return None
    return McpServerSecret.objects.filter(
        _secret_is_live(timezone.now()), secret_hash=_hash(raw)
    ).first()


def _allowed(token: Any) -> bool:
    """Whether a player's token may reach OPEN through the MCP server while it
    lives: for ``players:read`` and this server only, from an approved
    assistant, for an active Account that could link one (ADR 0159). The one
    rule for the exchange and for ``find_api_token``, which both check its
    time too."""
    account, application = token.user, token.application
    if account is None or application is None or not account.is_active:
        return False
    player = getattr(account, "player", None)
    return (
        _is_assistant_scope(token.scope)
        and token.resource == [ASSISTANT_RESOURCE]
        and _assistant_client(application)
        and player is not None
        and shared_with_partners(player)
    )


def _player_tokens() -> Any:
    return get_access_token_model().objects.select_related(*_OWNERS)


def _check(token: Any, now: datetime) -> None:
    """Raise unless ``token`` may be exchanged now."""
    if token is None or not _allowed(token):
        raise BadPlayerToken
    if token.expires <= now:
        raise ExpiredPlayerToken


def exchange(
    raw_token: str, secret: McpServerSecret, count: Callable[[int], object]
) -> Exchanged:
    """An API token for the player and assistant of ``raw_token``.

    ``secret`` comes from ``live_secret``. ``count`` gets the Account's id
    once the token has proved good, and may raise to refuse: that is the
    player's limit. It runs before any lock, because it waits on Valkey.
    Raises ``BadPlayerToken``, ``Held``, or ``BadServerSecret``.
    """
    token = _player_tokens().filter(token_checksum=_hash(raw_token)).first()
    _check(token, timezone.now())
    count(token.user_id)
    with transaction.atomic():
        lock_account(token.user_id)
        if not _stored(token.application):
            raise BadPlayerToken
        # Read again under the locks: nothing read before them counts.
        token = (
            _player_tokens().select_for_update(of=("self",)).filter(pk=token.pk).first()
        )
        now = timezone.now()
        _check(token, now)
        server = McpServerSecret.objects.filter(
            _secret_is_live(now), pk=secret.pk
        ).first()
        if server is None:
            raise BadServerSecret
        _refuse_held(token.user)
        raw = secrets.token_urlsafe(_TOKEN_BYTES)
        # Nothing it comes from ends sooner than the answer says.
        expires_at = min(now + timedelta(seconds=API_TOKEN_SECONDS), token.expires)
        if server.ends_at is not None:
            expires_at = min(expires_at, server.ends_at)
        AssistantApiToken.objects.create(
            token_hash=_hash(raw),
            player_token=token,
            server_secret=server,
            created_at=now,
            expires_at=expires_at,
        )
    return Exchanged(raw, int((expires_at - now).total_seconds()))


def _refuse_held(account: Any) -> None:
    """The holds of the app (``config.auth.require_mfa``), in its order. A
    token has no session, so an Account that has two-factor passes."""
    status = mfa_status(account, hold=agreements_pending())
    if status.required and not status.enrolled:
        raise Held(HoldReason.MFA)
    if status.held:
        raise Held(HoldReason.AGREEMENTS)


def find_api_token(raw: str) -> AssistantApiToken | None:
    """The live API token ``raw`` is, with its player's token, Account,
    Player, and application loaded, or None. The only way to read one: a row
    alone says nothing, because what it came from may have ended."""
    now = timezone.now()
    found = (
        AssistantApiToken.objects.filter(
            _secret_is_live(now, "server_secret__"),
            token_hash=_hash(raw),
            expires_at__gt=now,
        )
        .select_related(*(f"player_token__{owner}" for owner in _OWNERS))
        .first()
    )
    if found is None:
        return None
    token = found.player_token
    if token.expires <= now or not _allowed(token):
        return None
    return found


def delete_expired_api_tokens() -> None:
    """Delete every expired row (the daily token cleanup), ``CLEANUP_BATCH``
    in each transaction. A row somebody else holds is left for the next run,
    so this never waits for a removal that deletes the same rows, and it ends
    when no other row is left."""
    now = timezone.now()
    while _delete_expired_batch(now):
        pass


def _delete_expired_batch(now: datetime) -> bool:
    """Delete some expired rows. False when it found none it could lock."""
    with transaction.atomic():
        expired = list(
            AssistantApiToken.objects.select_for_update(skip_locked=True)
            .filter(expires_at__lte=now)
            .values_list("pk", flat=True)[:CLEANUP_BATCH]
        )
        AssistantApiToken.objects.filter(pk__in=expired).delete()
    return bool(expired)


# The server's secret


def _lock_secrets() -> tuple[datetime, list[McpServerSecret]]:
    """The time, and every secret that works then, the newest first. Call it
    in a transaction: no other change of a secret runs until it ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK_KEY])
    # After the wait, so a rotation never counts from before the last one.
    now = timezone.now()
    live = McpServerSecret.objects.filter(_secret_is_live(now))
    return now, list(live.order_by("-pk"))


def _end(secret: McpServerSecret, at: datetime) -> None:
    secret.ends_at = at
    secret.save(update_fields=["ends_at"])


@dataclass(frozen=True, slots=True)
class Rotated:
    """The new raw secret, the only time anybody sees it, and whether one in
    its overlap ended early for it: the server may still be using that one."""

    raw: str = field(repr=False)
    older_ended: bool


def rotate_secret(*, overlap: bool = True) -> Rotated:
    """Make a new secret.

    The current one works for ``SECRET_OVERLAP`` more, or ends now without
    ``overlap``. An older one that still worked ends now.
    """
    raw = secrets.token_urlsafe(_TOKEN_BYTES)
    with transaction.atomic():
        now, live = _lock_secrets()
        older_ended = any(secret.ends_at is not None for secret in live)
        older_ends_at: datetime | None = None
        for secret in live:
            if overlap and secret.ends_at is None:
                older_ends_at = now + SECRET_OVERLAP
                _end(secret, older_ends_at)
            else:
                _end(secret, now)
        new = McpServerSecret.objects.create(secret_hash=_hash(raw), created_at=now)
        # No key names a secret: record_event would redact its value.
        record_event(
            action=AuditAction.MCP_SECRET_ROTATE,
            target=new,
            after={
                "older_ends_at": DjangoJSONEncoder().default(older_ends_at)
                if older_ends_at
                else None
            },
        )
    return Rotated(raw, older_ended)


def revoke_secrets() -> int:
    """End every secret now, and so every API token. Returns how many
    secrets ended. No exchange works until the next ``rotate_secret``."""
    with transaction.atomic():
        now, live = _lock_secrets()
        for secret in live:
            _end(secret, now)
        if live:
            record_event(
                action=AuditAction.MCP_SECRET_REVOKE,
                target=live[0],
                after={"ended": len(live)},
            )
    return len(live)


def secret_times() -> list[tuple[datetime, datetime | None]]:
    """When each secret that works was made and ends, the newest first."""
    return list(
        McpServerSecret.objects.filter(_secret_is_live(timezone.now()))
        .order_by("-pk")
        .values_list("created_at", "ends_at")
    )
