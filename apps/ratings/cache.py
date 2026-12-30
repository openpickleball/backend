"""Cached read responses, cleared by scope after commit (issue #54, ADR 0108).

A cached response is stored in the default cache (Valkey, decision Q11)
under a key built from:

- a namespace and a format version (``KEY_VERSION``), so a deploy that
  changes a response's shape or who sees what never reads an older
  entry;
- the viewer class (``variant``), which the caller decides live on every
  request from the same rules the uncached read applies, so one viewer
  class's answer is never served to another;
- the current generation token of every scope the response depends on,
  such as one player (``player_scope``), or every stored percentile
  (``PERCENTILES_SCOPE``, #57, ADR 0109), which the percentile refresh
  clears when it changes any.

Clearing a scope (``invalidate_scope``) deletes its generation token. The
next read makes a new random token, so every entry built under the old
one is never read again and expires on its own. A reader takes the
tokens before it reads the database, so a read that saw the old rows
before a change committed can only store them under a token the change
has already dropped: it can never put a stale answer back for later
readers. Clearing runs after the change commits
(``invalidate_on_commit``), so a reader can never see the new token
while the change is still invisible to it.

A cache error while clearing is logged by class only and swallowed, so a
committed change never reports a failure and the transaction's other
on_commit callbacks still run. The entry then expires on its own
(``RESPONSE_SECONDS``). Reads do not catch cache errors: every operation
that reads here also counts its throttle in the same cache.

Only cache a response after the read's visibility checks have passed,
and pass every input that changes the response, other than the scoped
rows, in ``variant``.
"""

import logging
import secrets
from collections.abc import Callable, Sequence
from functools import partial
from typing import Final

from django.core.cache import cache
from django.db import transaction
from pydantic import BaseModel, ValidationError
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

# Bump when a cached response's shape changes, or the rules that decide
# what a viewer class sees in it (``rating_out``, ``SHARED_KEYS``), or the
# percentile rules that decide what a cached answer holds
# (``percentile_population``, ``with_shown_percentile``), so old entries
# are never read after the deploy. 2: the items carry ``reliability_level``
# (#488). 3: the lookup's items carry ``percentile`` (#57). 4: the items
# no longer carry ``imported_reliability`` (#746). 5: the community charts
# carry ``rating_format`` and the band ends (#723). 6: they carry the note,
# the size, the median, and the middle half (#733). 7: the lookup's
# items carry ``reliability_path`` (#567). 8: a rating is sent as its shown
# rating (#863).
KEY_VERSION: Final = 8
# How long a cached response lives. Clearing is the main way an entry
# goes stale; this bounds an entry whose clear failed. The public rating
# card's max-age is the same number (ADR 0140), though it is never cached
# here.
RESPONSE_SECONDS: Final = 300
# A generation token outlives every entry built under it, so a token
# that expires only orphans entries that already expired.
GENERATION_SECONDS: Final = 24 * 60 * 60


# Every stored percentile (#57, ADR 0109): a refresh can move any player's
# value, so it clears this one scope instead of one per player.
PERCENTILES_SCOPE: Final = "ratings:percentiles"


def player_scope(code: str) -> str:
    """The scope of everything cached about one player, by OPEN Code."""
    return f"player:{code}"


def _generation_key(scope: str) -> str:
    return f"cache-generation:{scope}"


def _new_token() -> str:
    return secrets.token_hex(8)


def _generations(scopes: Sequence[str]) -> list[str]:
    """The current token of each scope, making one where none is stored."""
    keys = [_generation_key(scope) for scope in scopes]
    found = cache.get_many(keys)
    tokens = []
    for key in keys:
        token = found.get(key)
        if not isinstance(token, str):
            token = cache.get_or_set(key, _new_token, GENERATION_SECONDS)
        tokens.append(str(token))
    return tokens


def cached_schema[S: BaseModel](
    *,
    namespace: str,
    scopes: Sequence[str],
    variant: str,
    schema: type[S],
    build: Callable[[], S],
) -> S:
    """``build()``'s response, from the cache when an entry is stored.

    ``scopes`` are the scopes the response depends on, and ``variant``
    names everything else that changes it (the viewer class). The entry
    holds the response's JSON form, and a hit is validated back into
    ``schema``, so a hit answers exactly as a miss does. An entry that no
    longer validates is treated as a miss. ``namespace`` and ``variant``
    must be non-empty and hold no ``:`` or ``=``, and ``scopes`` must be
    non-empty, each scope non-empty with no ``=``, so
    no two calls build the same key from different parts; otherwise it
    raises ``ValueError``.
    """
    if any(not part or ":" in part or "=" in part for part in (namespace, variant)):
        raise ValueError("A namespace or variant must not be empty or hold ':' or '='.")
    if not scopes or any(not scope or "=" in scope for scope in scopes):
        raise ValueError("A scope must not be empty or hold '='.")
    tokens = _generations(scopes)
    parts = [f"{scope}={token}" for scope, token in zip(scopes, tokens, strict=True)]
    key = ":".join(("cached", namespace, f"v{KEY_VERSION}", variant, *parts))
    stored = cache.get(key)
    if stored is not None:
        try:
            return schema.model_validate(stored)
        except ValidationError:
            pass
    response = build()
    cache.set(key, response.model_dump(mode="json"), RESPONSE_SECONDS)
    return response


def invalidate_scope(scope: str) -> None:
    """Drop ``scope``'s generation token, so its entries are never read.

    Logs a cache error by class only and returns.
    """
    try:
        cache.delete(_generation_key(scope))
    except RedisError as error:
        logger.warning("Could not clear a cached scope: %s.", type(error).__name__)


def invalidate_on_commit(scope: str) -> None:
    """Clear ``scope`` after the current transaction commits.

    Outside a transaction it clears at once. A rolled back transaction
    clears nothing, which is safe: nothing changed.
    """
    transaction.on_commit(partial(invalidate_scope, scope))
