"""Rating Notices: one daily email about a player's rating changes (#58,
ADR 0145).

``note_rating_change()`` runs inside every rating change, from the
``rating_changed`` receiver, and marks the player's ``RatingNotice`` when
the change is one to tell them about: an official rating (singles or
doubles) whose number of matches changed, or a first rating. A doubles
category never is, since it can reveal a gender division (ADR 0024).

``send_rating_notices()`` runs once a day (``apps.ratings.tasks``, ``email``
queue) and sends each waiting player one email, with the rating before the
first change and after the last. It reads the stored history and the
current rating, and checks the player's setting and login address again.
Each email reserves a send as a match notice digest does
(``budget.reserve_digest_send``), so account emails never wait for it.

Nothing is stored or sent while ``RATING_CHANGE_EMAILS_ENABLED`` is off:
the Privacy Policy must list the email first. Nothing here computes a
rating (hard rule 2). Log lines hold row ids, counts, and error classes
only.

Lock order: a rating change holds the Player, then takes the notice row.
The sender takes the Account, then the notice row, and no Player or rating
row after it. It skips a notice that is held, so it never holds an Account
while it waits for a replay. Account deletion takes the Account, the
Player, then the notice row.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date
from enum import StrEnum
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.accounts.addresses import has_verified_login_address
from apps.accounts.deleted import is_deleted_email
from apps.accounts.locks import hold_active_account
from apps.emails import budget
from apps.emails.rendering import render_email
from apps.emails.services import queue_email
from apps.matches.emails import settings_url
from apps.matches.models import OFFICIAL_RATING_FORMATS, OfficialRatingFormat
from apps.players.models import Player
from apps.ratings.display import LEVEL_WORDS, two_decimals
from apps.ratings.models import (
    RatingChangeKind,
    RatingHistory,
    RatingNotice,
    RatingState,
)
from apps.ratings.schemas import DEMONSTRATION_RATINGS, rating_out

logger = logging.getLogger(__name__)

TEMPLATE_PREFIX: Final = "ratings/email/rating_change"

# Each official rating's marker on RatingNotice, in the order the email
# lists them.
_MARKERS: Final = {
    OfficialRatingFormat.DOUBLES.value: "doubles_since",
    OfficialRatingFormat.SINGLES.value: "singles_since",
}
# A replay under another one of these moves everyone's rating.
_RULES: Final = ("engine_version", "spec_version", "parameter_fingerprint")


def note_rating_change(
    history: RatingHistory, previous: RatingState | None, state: RatingState | None
) -> None:
    """Mark ``history``'s player's notice when the change calls for an email.

    Called in the rating change's transaction, with ``rating_changed``'s
    values. The work runs in a savepoint and a failure is logged by the
    player's row id and the error class, so it never undoes or fails the
    rating change. Only the task's soft time limit passes through. The
    checks that need no query come first, so a replay that changed no
    player's matches runs none for this.
    """
    if not settings.RATING_CHANGE_EMAILS_ENABLED:
        return
    if history.rating_format not in OFFICIAL_RATING_FORMATS or state is None:
        return
    if previous is not None and not _from_own_matches(history, previous, state):
        return
    try:
        with transaction.atomic():
            _mark(history)
    except SoftTimeLimitExceeded:
        raise
    # The broad catch is safe: the savepoint rolled back, and the rating
    # change matters more than an email about it.
    except Exception as exc:
        logger.warning(
            "Could not store the rating notice for player %s (%s).",
            history.player_id,
            type(exc).__name__,
        )


def _from_own_matches(
    history: RatingHistory, previous: RatingState, state: RatingState
) -> bool:
    """Whether the player's own matches changed the rating.

    A replay also moves ratings because time passed or other players'
    matches changed, and then the number of matches stays the same. A
    replay under other rules moves everyone's, so it never counts. That
    includes the first replay after an engine release, so a match first
    rated by it makes no email (ADR 0161). A live update is not held to
    that: it always comes from the player's own match.

    An accepted limit: one replay that drops one of the player's matches
    and counts another, as after a corrected score, leaves the number the
    same, so it sends no email. The player sees the new rating in the app.
    """
    if previous.matches_played == state.matches_played:
        return False
    return history.kind != RatingChangeKind.REPLAY or all(
        getattr(previous, name) == getattr(state, name) for name in _RULES
    )


def _mark(history: RatingHistory) -> None:
    """Set the rating's marker to ``history`` unless an earlier one waits.

    The notice row is locked even when its marker is set already. The
    sender clears the markers under the same lock: while this change holds
    it the sender leaves the notice for its next run, and while the sender
    holds it this change waits and marks the notice again.
    """
    wanted = Player.objects.filter(
        pk=history.player_id, rating_change_emails=True, account__is_active=True
    )
    if not wanted.exists():
        return
    notice, _ = RatingNotice.objects.select_for_update().get_or_create(
        player_id=history.player_id
    )
    marker = _MARKERS[history.rating_format]
    if getattr(notice, f"{marker}_id") is not None:
        return
    setattr(notice, marker, history)
    if notice.waiting_since is None:
        notice.waiting_since = timezone.now()
    notice.save(update_fields=[marker, "waiting_since"])


@dataclass(frozen=True)
class RatingNoticeRun:
    """What one run did, in counts of players only: emailed (``sent``),
    cleared with no email (``dropped``), left for another day by the budget
    (``deferred``), left for the next run because a rating change or
    another run held the notice (``busy``), and left because of an error
    (``failed``)."""

    sent: int = 0
    dropped: int = 0
    deferred: int = 0
    busy: int = 0
    failed: int = 0


class _Outcome(StrEnum):
    SENT = "sent"
    DROPPED = "dropped"
    DEFERRED = "deferred"
    BUSY = "busy"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class RatingLine:
    """One rating as the email shows it: text, ready to print."""

    name: str
    change: str
    reliability: str
    provisional: bool


def _today() -> date:
    """Today's date in UTC: the day an email counts for."""
    return timezone.now().astimezone(UTC).date()


def send_rating_notices() -> RatingNoticeRun:
    """Send each waiting player one email, within the budget's digest share.

    Players go in the order they began to wait. Safe to run twice and from
    two workers at once: each player is checked again under the notice
    row's lock. Once the share is used up, or the budget cannot be read,
    the run stops and the rest wait for another day. With the flag off it
    sends nothing and forgets what waits, so old news does not go out when
    the flag comes back on.
    """
    if not settings.RATING_CHANGE_EMAILS_ENABLED:
        forgotten = RatingNotice.objects.filter(waiting_since__isnull=False).update(
            singles_since=None, doubles_since=None, waiting_since=None
        )
        return RatingNoticeRun(dropped=forgotten)
    waiting = _waiting()
    counts = dict.fromkeys(_Outcome, 0)
    failed = deferred = 0
    for index, (player_id, account_id) in enumerate(waiting):
        try:
            outcome = _send_one(player_id, account_id)
        except SoftTimeLimitExceeded:
            raise
        except budget.BudgetUnavailable:
            # The budget logged the cache error. This is not a deferral for
            # the budget, so the once-a-day note stays unused.
            deferred = len(waiting) - index
            break
        # The broad catch is safe: the player's transaction rolled back, so
        # the notice waits for the next run. Only the class is logged, since
        # an error's text can quote an address.
        except Exception as exc:
            logger.warning(
                "Could not send the rating notice for player %s (%s).",
                player_id,
                type(exc).__name__,
            )
            failed += 1
            continue
        if outcome == _Outcome.DEFERRED:
            deferred = len(waiting) - index
            budget.note_deferred(deferred, kind="rating_changes")
            break
        counts[outcome] += 1
    return RatingNoticeRun(
        sent=counts[_Outcome.SENT],
        dropped=counts[_Outcome.DROPPED],
        deferred=deferred,
        busy=counts[_Outcome.BUSY],
        failed=failed,
    )


def _due() -> QuerySet[RatingNotice]:
    """The notices that wait and had no email today."""
    return RatingNotice.objects.filter(waiting_since__isnull=False).filter(
        Q(sent_on__isnull=True) | Q(sent_on__lt=_today())
    )


def _waiting() -> list[tuple[int, int]]:
    """The player and Account row ids to go through, oldest wait first."""
    return list(
        _due()
        .order_by("waiting_since", "pk")
        .values_list("player_id", "player__account_id")
    )


def _send_one(player_id: int, account_id: int) -> _Outcome:
    """Send one player's email, or clear or leave the notice.

    Takes the Account, then the notice row, and no Player or rating row
    lock after it: a rating change holds the Player while it waits for the
    notice. It never waits for the notice itself: a replay can hold one for
    minutes, and the Account held meanwhile would hang the player's email,
    MFA, and passkey requests. A held notice is left as it is. The send is
    reserved last and given back when the transaction does not commit.
    """
    committed = False
    reserved: date | None = None
    try:
        with transaction.atomic():
            active = hold_active_account(account_id)
            notice = (
                _due()
                .select_for_update(skip_locked=True)
                .filter(player_id=player_id)
                .first()
            )
            if notice is None:
                # Held by another transaction if a plain read still finds
                # it. If not, another run was here first, or the Account
                # was deleted.
                held = _due().filter(player_id=player_id).exists()
                return _Outcome.BUSY if held else _Outcome.SKIPPED
            message = _message(notice) if active else None
            if message is None:
                _clear(notice)
                return _Outcome.DROPPED
            reserved = budget.reserve_digest_send()
            if reserved is None:
                return _Outcome.DEFERRED
            queue_email(message, template=TEMPLATE_PREFIX, counted=False)
            notice.sent_on = _today()
            _clear(notice)
            committed = True
        return _Outcome.SENT
    finally:
        if reserved is not None and not committed:
            budget.release_digest_send(reserved)


def _clear(notice: RatingNotice) -> None:
    notice.singles_since = None
    notice.doubles_since = None
    notice.waiting_since = None
    notice.save(
        update_fields=["singles_since", "doubles_since", "waiting_since", "sent_on"]
    )


def _message(notice: RatingNotice) -> EmailMultiAlternatives | None:
    """The player's email, or None when they should get none now: they
    turned it off, their login address is a deletion's placeholder or not
    verified, or no change shows at two decimals."""
    player = (
        Player.objects.select_related("account")
        .only("public_code", "rating_change_emails", "account__email")
        .get(pk=notice.player_id)
    )
    account = player.account
    if (
        not player.rating_change_emails
        or is_deleted_email(account.email)
        or not has_verified_login_address(account)
    ):
        return None
    lines = _lines(notice)
    if not lines:
        return None
    return render_email(
        TEMPLATE_PREFIX,
        account.email,
        {
            "lines": lines,
            "demonstration": DEMONSTRATION_RATINGS,
            # Which words the label uses (#858).
            "pilot_open": DEMONSTRATION_RATINGS and settings.PILOT_OPEN,
            "url": f"{settings.FRONTEND_URL}/players/{player.public_code}",
            "settings_url": settings_url(),
        },
    )


def _lines(notice: RatingNotice) -> list[RatingLine]:
    """Each waiting rating whose change shows, doubles first as on the card."""
    states = {
        state.rating_format: state
        for state in RatingState.objects.filter(
            player_id=notice.player_id, rating_format__in=_MARKERS
        )
    }
    lines = []
    for rating_format, marker in _MARKERS.items():
        since: int | None = getattr(notice, f"{marker}_id")
        state = states.get(rating_format)
        if since is None or state is None:
            continue
        change = _change(notice.player_id, rating_format, since, state)
        if change is None:
            continue
        shown = rating_out(state, own=True)
        lines.append(
            RatingLine(
                name=str(OfficialRatingFormat(rating_format).label),
                change=change,
                reliability=LEVEL_WORDS[shown.reliability_level],
                # As on the rating card.
                provisional=shown.provisional or not shown.established,
            )
        )
    return lines


def _change(
    player_id: int, rating_format: str, since: int, state: RatingState
) -> str | None:
    """The rating before history row ``since`` and the rating now, as text;
    None when the two look the same."""
    before = (
        RatingHistory.objects.filter(
            player_id=player_id, rating_format=rating_format, pk__lt=since
        )
        .order_by("-pk")
        .first()
    )
    now = two_decimals(state.rating)
    if before is None:
        return f"First rating: {now}"
    if before.kind == RatingChangeKind.REMOVED:
        # A replay took the rating away and it is back: not a first one.
        return f"Now {now}"
    was = two_decimals(before.rating)
    return None if was == now else f"{was} to {now}"
