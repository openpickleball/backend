"""The match notice digest: one email per Account (#37, ADR 0127).

The notice callbacks and batch tasks in ``apps.matches.notices`` store a
``NoticeDigestEntry`` per Account, kind, and match in place of an email.
The hourly ``send_notice_digests`` task (``apps.matches.tasks``, email
queue) runs ``send_notice_digests`` here:

- One run at a time: a cache lock (``LOCK_KEY``, taken with
  ``cache.add``) that outlives the task's hard time limit. A run that
  cannot take it returns at once.
- Accounts go in the order of their oldest entry, then row id. An
  Account's entries are listed in row id order, the order they were
  stored.
- Each entry is checked again against the rule that made it (the match
  is still in the state the notice is about, and the recipient is still
  one the same permission rule allows; a dispute notice goes only to the
  team that did not open the current dispute; a recorded notice only
  while the player has ``recorded_match_emails`` on, read once per Account
  and run, and a void notice only while no recorded notice of a match that
  replaced the voided one waits to be sent too, #303); a stale one is
  dropped without email, in the transaction that queues the Account's
  email, or alone when nothing can be sent. An inactive Account's entries
  are all dropped. These are the only drops: each run counts them by category in
  ``DigestRun`` and logs them at INFO, with counts only. When checking or
  building one entry fails, the Account's other entries still go out,
  and that entry stays for the next run.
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
  transaction, under the Account's share lock and then the entries' row
  locks in row id order (every delete here takes the same two), so a retried or redelivered run never sends the same entries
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

# Named as its own export so tests can wrap it to watch the lock order.
from apps.accounts.locks import hold_active_account as hold_active_account
from apps.emails import budget
from apps.emails.services import queue_email
from apps.matches.emails import (
    DISPUTE_NOTICE,
    HOLD_NOTICE,
    NOTICE_DIGEST,
    RECORDED_NOTICE,
    TEMPLATE_PREFIX,
    VOID_DISPUTE_NOTICE,
    VOID_NOTICE,
    DigestLine,
    render_confirmation_request,
    render_dispute_notice,
    render_hold_notice,
    render_notice_digest,
    render_recorded_notice,
    render_void_dispute_notice,
    render_void_notice,
)
from apps.matches.models import (
    MatchConfirmation,
    MatchParticipant,
    MatchStatus,
    NoticeDigestEntry,
    NoticeKind,
    VoidDispute,
)
from apps.matches.notices import _side_vouched
from apps.matches.permissions import (
    participant_player,
    settles_dispute,
    settles_void_dispute,
    vouch_level,
)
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
    ``dropped_inactive``, an inactive Account's), and Accounts with an
    entry that could not be checked, built, or sent, which waits for the
    next run (``failed``, one per Account however many entries). ``busy``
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
            try:
                outcome = _send_one(account_id)
            except SoftTimeLimitExceeded:
                raise
            except budget.BudgetUnavailable:
                # The budget logged the cache error. Not a deferral for the
                # budget, so the once-a-day deferral note stays unused.
                deferred = len(account_ids) - index
                break
            # The broad catch is safe: whatever failed for this Account
            # (a database error reading or dropping its entries) rolled
            # back, its entries stay, and the run goes on to the next
            # Account. Only the class is logged, since an error's text can
            # quote an address.
            except Exception as exc:
                logger.warning(
                    "Could not send the notice digest for account %s (%s).",
                    account_id,
                    type(exc).__name__,
                )
                failed += 1
                continue
            stale += outcome.stale
            inactive += outcome.inactive
            failed += outcome.failed
            if outcome.deferred:
                deferred = len(account_ids) - index
                budget.note_deferred(deferred)
                break
            sent += outcome.sent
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
    """One Account's result. ``failed`` is 1 when any of its entries could
    not be checked, built, or sent, so a run counts Accounts."""

    sent: int = 0
    stale: int = 0
    inactive: int = 0
    failed: int = 0
    deferred: bool = False


def _send_one(account_id: int) -> _Outcome:
    """Send one Account's digest, or drop or leave its entries.

    Only an inactive Account's entries and stale ones (the notice no
    longer holds, or ``_told_otherwise``) are dropped, and only while their revision is the one
    read here. Stale entries go in the transaction that queues the email,
    or alone when nothing can be sent, so every drop that commits is
    counted. An entry that cannot be checked or built is logged by row
    id and class and stays for the next run; the rest still go out.
    Entries are read in row id order, the order they were stored, since
    the wall clock can step back. Raises ``budget.BudgetUnavailable``
    when the budget cannot be read.
    """
    entries = list(
        NoticeDigestEntry.objects.filter(account_id=account_id)
        .select_related("match")
        .order_by("pk")
    )
    account = get_user_model().objects.filter(pk=account_id).first()
    if account is None or not account.is_active:
        return _Outcome(inactive=_drop(entries))
    # Read once, so a change during the run cannot drop both the void notice
    # of a replaced match and the recorded notice of the match that did.
    recorded_on = _recorded_emails_on(account_id)
    stale: list[NoticeDigestEntry] = []
    valid: list[NoticeDigestEntry] = []
    broken: list[NoticeDigestEntry] = []
    for entry in entries:
        try:
            holds = _still_true(entry, account) and not _told_otherwise(
                entry, entries, recorded_on=recorded_on
            )
        except SoftTimeLimitExceeded:
            raise
        # The broad catch is safe: nothing was written, and the entry
        # stays for the next run.
        except Exception as exc:
            _entry_failed(account_id, entry, exc)
            broken.append(entry)
            continue
        (valid if holds else stale).append(entry)
    built = _build(account, valid, broken)
    failed = 1 if broken else 0
    if built is None:
        return _Outcome(stale=_drop(stale), failed=failed)
    message, template, sendable = built
    committed = [False]
    day: date | None = None
    try:
        day = budget.reserve_digest_send()
        if day is None:
            return _Outcome(failed=failed, deferred=True)
        dropped = _queue(account_id, sendable, stale, message, template, committed)
    except _Taken:
        _give_back(day, committed)
        return _Outcome(failed=failed)
    except (SoftTimeLimitExceeded, budget.BudgetUnavailable):
        _give_back(day, committed)
        raise
    # The broad catch is safe for the same reasons: the transaction rolled
    # back and every entry stays.
    except Exception as exc:
        _give_back(day, committed)
        logger.warning(
            "Could not send the notice digest for account %s (%s).",
            account_id,
            type(exc).__name__,
        )
        return _Outcome(failed=1)
    return _Outcome(sent=1, stale=dropped, failed=failed)


def _give_back(day: date | None, committed: list[bool]) -> None:
    """Give back a reservation whose email was not queued. Once the queue
    transaction committed, the send counts and is kept."""
    if day is not None and not committed[0]:
        budget.release_digest_send(day)


def _entry_failed(account_id: int, entry: NoticeDigestEntry, exc: Exception) -> None:
    logger.warning(
        "Could not build the notice digest for account %s, entry %s (%s).",
        account_id,
        entry.pk,
        type(exc).__name__,
    )


def _build(
    account: "_User", valid: list[NoticeDigestEntry], broken: list[NoticeDigestEntry]
) -> tuple[EmailMultiAlternatives, str, list[NoticeDigestEntry]] | None:
    """The email for the valid entries, its template, and the entries it
    lists; None when none can be built. When the whole email fails, each
    entry is tried alone, and only the ones that fail alone are left out
    (added to ``broken``, and logged)."""
    if not valid:
        return None
    try:
        message, template = _render(account, valid)
    except SoftTimeLimitExceeded:
        raise
    # The broad catch is safe: rendering writes nothing.
    except Exception:
        good = []
        for entry in valid:
            try:
                _render(account, [entry])
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                _entry_failed(account.pk, entry, exc)
                broken.append(entry)
            else:
                good.append(entry)
        if not good:
            return None
        try:
            message, template = _render(account, good)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            for entry in good:
                _entry_failed(account.pk, entry, exc)
            broken.extend(good)
            return None
        valid = good
    return message, template, valid


def _queue(
    account_id: int,
    entries: list[NoticeDigestEntry],
    stale: list[NoticeDigestEntry],
    message: EmailMultiAlternatives,
    template: str,
    committed: list[bool],
) -> int:
    """Queue the email and delete the entries it lists and the stale ones,
    in one transaction; returns how many stale entries went. An entry
    stored again since it was read (a new revision) stays for the next
    run. ``committed[0]`` is set as the transaction's last step."""
    pks = [entry.pk for entry in entries]
    with transaction.atomic():
        if not hold_active_account(account_id):
            raise _Taken
        current = _lock(pks + [entry.pk for entry in stale])
        if not set(pks) <= set(current):
            raise _Taken
        queue_email(message, template=template, counted=False)
        unchanged = [e.pk for e in entries if current[e.pk] == e.revision]
        NoticeDigestEntry.objects.filter(pk__in=unchanged).delete()
        same = [e.pk for e in stale if current.get(e.pk) == e.revision]
        dropped, _ = NoticeDigestEntry.objects.filter(pk__in=same).delete()
        committed[0] = True
    return dropped


def _lock(pks: list[int]) -> dict[int, int]:
    """Lock the entries in row id order, as ``notices._store`` does, and
    return each one's revision."""
    locked = (
        NoticeDigestEntry.objects.select_for_update()
        .filter(pk__in=pks)
        .order_by("pk")
        .only("pk", "revision")
    )
    return {entry.pk: entry.revision for entry in locked}


def _drop(entries: list[NoticeDigestEntry]) -> int:
    """Delete one Account's stale entries, or an inactive Account's, whose
    revision is still the one read; returns how many went. The Account's
    row is locked first, as Account deletion and ``_store`` do; whether
    it is active does not matter here."""
    if not entries:
        return 0
    with transaction.atomic():
        hold_active_account(entries[0].account_id)
        current = _lock([entry.pk for entry in entries])
        same = [e.pk for e in entries if current.get(e.pk) == e.revision]
        deleted, _ = NoticeDigestEntry.objects.filter(pk__in=same).delete()
    return deleted


def _dispute_ends_on(entry: NoticeDigestEntry) -> date | None:
    from apps.matches.workflow import dispute_started_at

    started = dispute_started_at(entry.match)
    if started is None:
        return None
    days = settings.MATCH_DISPUTE_EXPIRY_DAYS
    return (started.astimezone(UTC) + timedelta(days=days)).date()


def _void_dispute_ends_on(entry: NoticeDigestEntry) -> date | None:
    """The day the open dispute of the match's void ends on its own (#586),
    None when no dispute of it is open."""
    from apps.matches.workflow import void_dispute_ends_on

    opened_at = (
        VoidDispute.objects.filter(match_id=entry.match_id, outcome="")
        .order_by("pk")
        .values_list("created_at", flat=True)
        .first()
    )
    return None if opened_at is None else void_dispute_ends_on(opened_at)


def _disputer_team(entry: NoticeDigestEntry) -> str | None:
    """The team of the player who opened the match's current dispute, the
    team ``send_dispute_notices`` leaves out, also after that player
    withdrew; with no opening row (rows written outside the services), the
    first open dispute's team."""
    from apps.matches.workflow import _dispute_period

    period = _dispute_period(entry.match)
    if period.opening_pk is not None:
        player_id = (
            MatchConfirmation.objects.filter(pk=period.opening_pk)
            .values_list("player_id", flat=True)
            .get()
        )
    elif period.open_disputes:
        player_id = period.open_disputes[0].player_id
    else:
        return None
    team: str = (
        MatchParticipant.objects.filter(match_id=entry.match_id, player_id=player_id)
        .values_list("team", flat=True)
        .get()
    )
    return team


def _recorded_emails_on(account_id: int) -> bool:
    """Whether the Account's player has the recorded match emails on (#303).
    False for an Account with no Player, which gets no such notice."""
    return Player.objects.filter(
        account_id=account_id, recorded_match_emails=True
    ).exists()


def _told_otherwise(
    entry: NoticeDigestEntry, entries: list[NoticeDigestEntry], *, recorded_on: bool
) -> bool:
    """True when the player's setting (#303) or another of the Account's
    waiting ``entries`` makes this one unwanted.

    A recorded notice is, while the player has its email off: this drops
    the entries already waiting when they turn it off, and one stored
    while they did. A void notice is, when a match that replaced the
    voided one (#586) tells the player itself: the email is on, and that
    match's recorded notice waits too. The setting alone is not enough,
    since it may have been off when the new match was recorded. A recorded
    notice that went out in an earlier run no longer waits, so the void is
    told then, rather than risk telling neither.
    """
    if entry.kind == NoticeKind.MATCH_RECORDED:
        return not recorded_on
    if entry.kind == NoticeKind.MATCH_VOIDED:
        return recorded_on and any(
            other.kind == NoticeKind.MATCH_RECORDED
            and other.match.corrects_id == entry.match_id
            for other in entries
        )
    return False


def _still_true(entry: NoticeDigestEntry, account: "_User") -> bool:
    """True while the notice still holds, by the rule that made it. Whether
    the player still wants it is ``_told_otherwise``'s."""
    # workflow imports notices, which this module's callers import.
    from apps.matches.workflow import _open_holds_of, awaiting_confirmation

    match = entry.match
    match entry.kind:
        case NoticeKind.MATCH_CONFIRMATION_REQUESTED:
            # As awaiting_confirmation: no player on the recipient's team
            # has confirmed it yet.
            player = participant_player(account, match)
            return (
                match.status == MatchStatus.PENDING
                and (match.organizer_trial or match.application_trial)
                and player is not None
                and awaiting_confirmation(player).filter(pk=match.pk).exists()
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
            # As the hold notice: the recipient's side still has an open
            # hold on the match to vouch on.
            holds = list(_open_holds_of(match))
            return (
                match.status != MatchStatus.VOIDED
                and bool(holds)
                and vouch_level(account, match) is not None
                and not all(
                    _side_vouched(flag, match, entry.team or None) for flag in holds
                )
            )
        case NoticeKind.MATCH_VOIDED:
            return (
                match.status == MatchStatus.VOIDED
                and MatchParticipant.objects.filter(
                    player__account_id=entry.account_id, match_id=match.pk
                ).exists()
            )
        case NoticeKind.MATCH_VOID_DISPUTED:
            if _void_dispute_ends_on(entry) is None:
                return False
            if entry.team:
                # As send_void_dispute_notices: a player who has not
                # disputed the void.
                player = participant_player(account, match)
                return (
                    player is not None
                    and not VoidDispute.objects.filter(
                        match_id=match.pk, player_id=player.pk
                    ).exists()
                )
            return settles_void_dispute(account, match)
    return False


def _line(entry: NoticeDigestEntry) -> DigestLine:
    ends_on = entry.ends_on
    if entry.kind == NoticeKind.MATCH_DISPUTED:
        ends_on = _dispute_ends_on(entry)
    elif entry.kind == NoticeKind.MATCH_VOID_DISPUTED:
        ends_on = _void_dispute_ends_on(entry)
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
    if entry.kind == NoticeKind.MATCH_VOID_DISPUTED:
        message = render_void_dispute_notice(
            account,
            line.match,
            team=line.team,
            ends_on=line.ends_on,
        )
        return message, VOID_DISPUTE_NOTICE
    message = render_hold_notice(
        account,
        line.match,
        team=line.team,
        ends_on=line.ends_on,
    )
    return message, HOLD_NOTICE
