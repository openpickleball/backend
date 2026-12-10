"""The match notice digest: one email per Account (#37, ADR 0127).

The notice callbacks and batch tasks in ``apps.matches.notices`` store a
``NoticeDigestEntry`` per Account, kind, and match in place of an email.
The hourly ``send_notice_digests`` task (``apps.matches.tasks``, email
queue) runs ``send_notice_digests`` here:

- One run at a time: a cache lock (``LOCK_KEY``, taken with
  ``cache.add``) that outlives the task's hard time limit. A run that
  cannot take it returns at once.
- Accounts go in the order of their oldest entry, then row id.
- Each entry is checked again against the rule that made it (the match
  is still in the state the notice is about, and the recipient is still
  one the same permission rule allows; a dispute notice goes only to the
  team that did not open the current dispute); a stale one is dropped
  without email. An inactive Account's entries are all dropped. These are
  the only drops: each run counts them by category in ``DigestRun`` and
  logs them at INFO, with counts only. When checking or building one
  Account's email fails, its other entries stay for the next run.
- The email is the notice's own one when the Account has only one kind
  of notice that email can list (a confirmation request or recorded
  notice lists many matches; a dispute, hold, or void notice one), else
  the notice digest (``render_notice_digest``).
- Before each email, a send is reserved from the daily budget
  (``apps.emails.budget.reserve_digest_send``). Once the day's digest
  share is used, the run stops, logs the deferral once a day, and every
  remaining entry waits for a run after the UTC day changes. Nothing is
  dropped for the budget.
- The email is queued (``queue_email(counted=False)``, the reservation
  already counted it) and the Account's entries are deleted in one
  transaction, under the Account's share lock and the entries' row
  locks, so a retried or redelivered run never sends the same entries
  twice. Entries another run took meanwhile, a failed queue, and the
  soft time limit give the reservation back.

Log lines hold row ids, counts, and error classes only.
"""

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, timedelta
from typing import TYPE_CHECKING

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Min
from redis.exceptions import RedisError

from apps.accounts.locks import hold_active_account
from apps.emails import budget
from apps.emails.services import queue_email
from apps.matches.emails import (
    DISPUTE_NOTICE,
    HOLD_NOTICE,
    NOTICE_DIGEST,
    RECORDED_NOTICE,
    TEMPLATE_PREFIX,
    VOID_NOTICE,
    DigestLine,
    render_confirmation_request,
    render_dispute_notice,
    render_hold_notice,
    render_notice_digest,
    render_recorded_notice,
    render_void_notice,
)
from apps.matches.models import (
    MatchParticipant,
    MatchStatus,
    NoticeDigestEntry,
    NoticeKind,
)
from apps.matches.permissions import participant_player, settles_dispute, vouch_level
from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)

LOCK_KEY = "matches:notice_digest:lock"
SOFT_TIME_LIMIT = 540
TIME_LIMIT = 600
# Longer than the hard limit, so a run killed at its limit cannot leave a
# lock another run still trusts; it expires on its own.
LOCK_SECONDS = TIME_LIMIT + 120

_CACHE_ERRORS = (RedisError, OSError)


@dataclass(frozen=True)
class DigestRun:
    """What one run did, in counts only: Accounts emailed, Accounts left
    waiting for the budget, entries dropped (``dropped``, the sum of
    ``dropped_stale``, notices that no longer hold, and
    ``dropped_inactive``, an inactive Account's), and Accounts whose email
    failed and whose entries wait for the next run (``failed``). ``busy``
    when another run held the lock."""

    sent: int = 0
    deferred: int = 0
    dropped: int = 0
    dropped_stale: int = 0
    dropped_inactive: int = 0
    failed: int = 0
    busy: bool = False


class _Taken(Exception):
    """The Account's entries changed under the run (another run sent
    them, or the Account was deleted): leave them."""


def send_notice_digests() -> DigestRun:
    """Send each Account with waiting notices one email, within the
    budget. Safe to run twice and from two workers at once."""
    token = uuid.uuid4().hex
    try:
        locked = cache.add(LOCK_KEY, token, LOCK_SECONDS)
    except _CACHE_ERRORS as exc:
        # Without the cache there is no lock and no budget: wait.
        logger.warning("Notice digest lock failed (%s).", type(exc).__name__)
        return DigestRun(busy=True)
    if not locked:
        return DigestRun(busy=True)
    try:
        return _run()
    finally:
        _release(token)


def _release(token: str) -> None:
    try:
        if cache.get(LOCK_KEY) == token:
            cache.delete(LOCK_KEY)
    except _CACHE_ERRORS as exc:
        logger.warning("Notice digest lock release failed (%s).", type(exc).__name__)


def _run() -> DigestRun:
    account_ids = list(
        NoticeDigestEntry.objects.values("account_id")
        .annotate(oldest=Min("created_at"))
        .order_by("oldest", "account_id")
        .values_list("account_id", flat=True)
    )
    sent = stale = inactive = failed = deferred = 0
    try:
        for index, account_id in enumerate(account_ids):
            outcome = _send_one(account_id)
            stale += outcome.stale
            inactive += outcome.inactive
            if outcome.deferred:
                deferred = len(account_ids) - index
                budget.note_deferred(deferred)
                break
            sent += outcome.sent
            failed += outcome.failed
    finally:
        # Every dropped entry is counted and logged, with counts only.
        if stale or inactive:
            logger.info(
                "Notice digest dropped %s stale entries and %s entries of "
                "inactive accounts.",
                stale,
                inactive,
            )
    return DigestRun(
        sent=sent,
        deferred=deferred,
        dropped=stale + inactive,
        dropped_stale=stale,
        dropped_inactive=inactive,
        failed=failed,
    )


@dataclass(frozen=True)
class _Outcome:
    sent: int = 0
    stale: int = 0
    inactive: int = 0
    failed: int = 0
    deferred: bool = False


def _send_one(account_id: int) -> _Outcome:
    """Send one Account's digest, or drop or leave its entries.

    Only an inactive Account's entries and stale ones (the notice no
    longer holds) are dropped. When checking or building the email fails,
    the stale entries found so far are dropped and the rest stay for the
    next run.
    """
    entries = list(
        NoticeDigestEntry.objects.filter(account_id=account_id)
        .select_related("match")
        .order_by("created_at", "pk")
    )
    account = get_user_model().objects.filter(pk=account_id).first()
    if account is None or not account.is_active:
        return _Outcome(inactive=_drop(entries))
    stale: list[NoticeDigestEntry] = []
    try:
        valid: list[NoticeDigestEntry] = []
        for entry in entries:
            (valid if _still_true(entry, account) else stale).append(entry)
        if not valid:
            return _Outcome(stale=_drop(stale))
        message, template = _render(account, valid)
    except SoftTimeLimitExceeded:
        raise
    # The broad catch is safe: nothing was written, the entries that may
    # still be sent stay for the next run, and one Account's failure never
    # stops the others. Only the class is logged, since an error's text
    # can quote an address.
    except Exception as exc:
        logger.warning(
            "Could not build the notice digest for account %s (%s).",
            account_id,
            type(exc).__name__,
        )
        return _Outcome(stale=_drop(stale), failed=1)
    if not budget.reserve_digest_send():
        return _Outcome(deferred=True)
    try:
        _queue(account_id, [entry.pk for entry in entries], message, template)
    except _Taken:
        budget.release_digest_send()
        return _Outcome()
    except SoftTimeLimitExceeded:
        budget.release_digest_send()
        raise
    # The broad catch is safe for the same reasons: the transaction rolled
    # back and every entry stays.
    except Exception as exc:
        budget.release_digest_send()
        logger.warning(
            "Could not send the notice digest for account %s (%s).",
            account_id,
            type(exc).__name__,
        )
        return _Outcome(failed=1)
    return _Outcome(sent=1, stale=len(stale))


def _queue(
    account_id: int, pks: list[int], message: EmailMultiAlternatives, template: str
) -> None:
    with transaction.atomic():
        if not hold_active_account(account_id):
            raise _Taken
        locked = set(
            NoticeDigestEntry.objects.select_for_update()
            .filter(pk__in=pks)
            .values_list("pk", flat=True)
        )
        if locked != set(pks):
            raise _Taken
        queue_email(message, template=template, counted=False)
        NoticeDigestEntry.objects.filter(pk__in=pks).delete()


def _drop(entries: list[NoticeDigestEntry]) -> int:
    """Delete stale or inactive Accounts' entries; returns how many went."""
    if not entries:
        return 0
    deleted, _ = NoticeDigestEntry.objects.filter(
        pk__in=[entry.pk for entry in entries]
    ).delete()
    return deleted


def _dispute_ends_on(entry: NoticeDigestEntry) -> date | None:
    from apps.matches.workflow import dispute_started_at

    started = dispute_started_at(entry.match)
    if started is None:
        return None
    days = settings.MATCH_DISPUTE_EXPIRY_DAYS
    return (started.astimezone(UTC) + timedelta(days=days)).date()


def _disputer_team(entry: NoticeDigestEntry) -> str | None:
    """The team of the player who opened the match's current dispute, the
    team ``send_dispute_notices`` leaves out; with no opening row (rows
    written outside the services), the first open dispute's team."""
    from apps.matches.workflow import _dispute_period

    period = _dispute_period(entry.match)
    opening = next(
        (row for row in period.open_disputes if row.pk == period.opening_pk),
        period.open_disputes[0] if period.open_disputes else None,
    )
    if opening is None:
        return None
    team: str = (
        MatchParticipant.objects.filter(
            match_id=entry.match_id, player_id=opening.player_id
        )
        .values_list("team", flat=True)
        .get()
    )
    return team


def _still_true(entry: NoticeDigestEntry, account: "_User") -> bool:
    """True while the notice still holds, by the rule that made it."""
    # workflow imports notices, which this module's callers import.
    from apps.matches.workflow import _open_holds_of

    match = entry.match
    match entry.kind:
        case NoticeKind.MATCH_CONFIRMATION_REQUESTED:
            return (
                match.status == MatchStatus.PENDING
                and match.organizer_trial
                and participant_player(account, match) is not None
            )
        case NoticeKind.MATCH_RECORDED:
            return (
                match.status in (MatchStatus.CONFIRMED, MatchStatus.DISPUTED)
                and participant_player(account, match) is not None
            )
        case NoticeKind.MATCH_DISPUTED:
            if match.status != MatchStatus.DISPUTED or _dispute_ends_on(entry) is None:
                return False
            if entry.team:
                # As send_dispute_notices: a player on the team that did
                # not open the current dispute.
                player = participant_player(account, match)
                return (
                    player is not None
                    and entry.team != _disputer_team(entry)
                    and MatchParticipant.objects.filter(
                        match_id=match.pk, player_id=player.pk, team=entry.team
                    ).exists()
                )
            return settles_dispute(account, match)
        case NoticeKind.MATCH_HELD:
            return (
                match.status != MatchStatus.VOIDED
                and _open_holds_of(match).exists()
                and vouch_level(account, match) is not None
            )
        case NoticeKind.MATCH_VOIDED:
            return (
                match.status == MatchStatus.VOIDED
                and MatchParticipant.objects.filter(
                    match_id=match.pk, player__account_id=entry.account_id
                ).exists()
            )
    return False


def _line(entry: NoticeDigestEntry) -> DigestLine:
    ends_on = entry.ends_on
    if entry.kind == NoticeKind.MATCH_DISPUTED:
        ends_on = _dispute_ends_on(entry)
    return DigestLine(entry.match, entry.team or None, ends_on)


# The kinds whose own email lists several matches.
_LISTS_MANY = {
    NoticeKind.MATCH_CONFIRMATION_REQUESTED: (
        render_confirmation_request,
        TEMPLATE_PREFIX,
    ),
    NoticeKind.MATCH_RECORDED: (render_recorded_notice, RECORDED_NOTICE),
}


def _render(
    account: "_User", entries: list[NoticeDigestEntry]
) -> tuple[EmailMultiAlternatives, str]:
    """The email for the Account's valid entries, and its template prefix."""
    by_kind: dict[str, list[NoticeDigestEntry]] = defaultdict(list)
    for entry in entries:
        by_kind[entry.kind].append(entry)
    if len(by_kind) == 1:
        [(kind, listed)] = by_kind.items()
        if kind in _LISTS_MANY:
            render, template = _LISTS_MANY[NoticeKind(kind)]
            player = Player.objects.select_related("account").get(
                account_id=entries[0].account_id
            )
            return render(player, [entry.match for entry in listed]), template
        if len(listed) == 1:
            return _render_single(account, listed[0])
    sections = {
        kind: [_line(entry) for entry in listed] for kind, listed in by_kind.items()
    }
    return render_notice_digest(account, sections), NOTICE_DIGEST


def _render_single(
    account: "_User", entry: NoticeDigestEntry
) -> tuple[EmailMultiAlternatives, str]:
    line = _line(entry)
    if entry.kind == NoticeKind.MATCH_VOIDED:
        return (
            render_void_notice(account, line.match, team=line.team),
            VOID_NOTICE,
        )
    if line.ends_on is None:
        raise ValueError("A dispute or hold notice needs its end date.")
    if entry.kind == NoticeKind.MATCH_DISPUTED:
        message = render_dispute_notice(
            account,
            line.match,
            team=line.team,
            ends_on=line.ends_on,
        )
        return message, DISPUTE_NOTICE
    message = render_hold_notice(
        account,
        line.match,
        team=line.team,
        ends_on=line.ends_on,
    )
    return message, HOLD_NOTICE
