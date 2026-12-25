"""Dispute, hold, and recorded match notices: tell the Accounts that can
act on a match (#272, #208).

``dispute_match`` calls ``schedule_dispute_notices`` when a match becomes
disputed. A change after which an open possible duplicate flag asks a match
to be vouched for, and did not before, calls ``schedule_hold_notices`` once,
with every such match and flag (``counting.send_day_changes``): a new match
or a correction, or a player's report that is confirmed, or whose last twin
is voided or corrected (#712).
Each registers a ``transaction.on_commit`` callback in the change's
transaction, so nothing is queued when the change rolls back. The
callback reads the match again and stores one digest entry per match
per recipient (see Digest below).

Recipients come from the rules that decide who may act, never a rule of
their own:

- A dispute: every active Account whose Player is on the other team from
  the disputing player, and, for an Event match, each member of the
  Event's Organizer that ``permissions.settles_dispute`` allows.
- A hold: for each match the change began a hold on, every active
  Account that ``permissions.vouch_level`` allows (an Event match's
  Organizer members, the players of a self-reported, trial, or direct
  match, nobody for a Club-only match with no Event that no app sent
  directly). They get one notice for the match, however many holds
  the change began on it. A voided match, or one that none of those flags
  still holds, gets nothing, and neither does a player's
  report that is not confirmed, or is told again by a trusted match: no
  hold is what keeps it from counting (``models.asking_flag_q``, ADR
  0148). Two reports hold each other at once, so both are told. The rest
  is per side (the players of one team, or the Organizer): a side that has
  vouched on every flag this change began is not told, and neither is one
  that still owes a vouch on an older hold of that match. Older means that
  the flag began to ask before this change was made (``_asked_at``), not
  when its hold period began, which can move later. That side was told
  when the older hold began, and the vouch it owes covers the new flag
  too. A side that has vouched on every older hold is told, since the new
  flag needs its new vouch.

Recorded match notices (#208, ADR 0041) tell the players of a match a
trusted submitter recorded, which counts without their confirmation, so
they can dispute a wrong one. A player's report that a duplicate confirmed
is told too, and OPEN rates it only once a player on each team confirms it
(ADR 0024), which its email says:

- ``insert_draft`` (so ``record_match`` and ``edit_match``) calls
  ``schedule_recorded_notice`` when it writes a confirmed match with an
  Event, or a confirmed direct match (#557), and no Submission Batch. The callback reads the match again and
  sends nothing once it is neither confirmed nor disputed.
- ``record_match``'s duplicate path calls it too when the Organizer's
  exact duplicate, or a direct submission's (#558), confirms a pending
  self-submission, since the other team never confirmed it.
- A batch path calls ``schedule_batch_notices`` once, when the batch is
  done, which stores a digest entry for each player's matches in it that
  are confirmed or disputed when the task runs and either have an Event
  or are direct matches recorded out of their application's trial
  (#557: a direct trial match counts on its players' confirmations, or on
  a release, which tells them itself); the digest sends the player one
  email for them.
  For a CSV upload that is when its Results File stops processing, or,
  when a bulk void stopped it, after that bulk void, for the matches it
  left counting. The ``send_batch_notices`` task in
  ``apps.matches.tasks`` stores them.

Trial matches (#371, ADR 0064): a match recorded while its Organizer, or a
direct match's application (#557, ADR 0128), is in its trial, and a direct match
recorded as a trial match after it (#558), is pending and counts only once a player on each team
confirms it, so its players get the match confirmation request
(``render_confirmation_request``) in place of the recorded notice:

- ``insert_draft`` calls ``schedule_trial_notice`` for a pending trial
  match with no Submission Batch. The callback reads the match again and
  stores nothing once it is no longer pending.
- ``send_batch_notices`` also stores a confirmation request entry for
  each player of the batch's trial matches that are still pending.
- A moderator's bulk release (#371) tells the players of the matches it
  released that they count: a recorded notice entry per match with no
  batch, and, for batched matches, ``send_release_notices`` stores one
  recorded notice entry per player and match that run released. It
  stores no confirmation request.

Recipients are the players ``permissions.participant_player`` allows to
dispute the match: each participant whose Account is active. A player who
turned off ``Player.recorded_match_emails`` (#303) gets the in-app
notification and no digest entry, on every path above: ``_player_notice``
decides it, for recorded notices only. Every other notice here is stored
whatever the setting.

Void notices (#566, ADR 0126): when a member of the Event's verified
Organizer voids a match (``workflow.void_match`` with ``as_organizer=True``,
or ``resolve_dispute`` with outcome voided by an Account), the service
calls ``schedule_void_notice`` in the void's transaction. The callback
reads the match again, sends nothing unless it is voided, and stores one
void notice and one ``match_voided`` notification for each participant
whose Account is active. A member's correction
(``edit_match`` with ``as_organizer=True``, or one settling a dispute)
sends it only to the old match's players the correction dropped. A
partner application's void or correction sends none. The void of a whole
results upload (#761) schedules none for its matches: once its run has
finished, ``send_bulk_void_notices`` stores each player's entries for the
matches the run voided, with one push, so the digest sends one email.

Void dispute notices (#586, ADR 0131): when a player's dispute of an
Organizer's void opens a case, ``dispute_void`` calls
``schedule_void_dispute_notices``. It tells each member who may settle it
and each other player, once per case: a player who joins an open case, or
withdraws, tells nobody. A void a member upholds is told again, with the
void notice, to the players whose dispute was open (``uphold_void``). A
match that replaces the void is told like any match an Organizer records.

Digest (#37, ADR 0127): no notice queues an email of its own. Each
recipient's notice is stored as one ``NoticeDigestEntry`` per match it
lists (the Account, the kind, the match, the recipient's team, and a
hold's end date), under the Account's share lock, and an inactive
Account gets none. The hourly ``send_notice_digests`` task
(``apps.matches.digest``) sends each Account one email for everything
still true, within the daily send budget. The recipient checks below
run when the entry is stored, and the digest checks again what can
change.

In-app notifications (#369, ADR 0075): each recipient whose notice is
stored also gets one notification per match it lists at once
(``apps.notifications.services.notify``), with the kind of the notice,
and all the notifications one callback or batch task made go to one
``send_push`` task. A recorded notice whose player turned its email off
(#303) is not stored and still gets its notifications. A notice that
failed to store makes no notification, and a failed notification never
stops the notice.

A failure while building or queuing notices is logged with the match's
(or the batch's) row id and the error class only (Celery's soft time
limit is raised again, so a task out of time stops), and never fails the change, which has
already committed. It is caught per recipient and per held match, so one
failed notice never drops the others.
"""

import logging
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.accounts.locks import hold_active_account
from apps.accounts.mfa import accounts_with_mfa
from apps.clubs.models import OrganizerMember, not_held
from apps.events.models import Event
from apps.matches.models import (
    BulkVoidRun,
    Match,
    MatchFlag,
    MatchParticipant,
    MatchStatus,
    MatchVouch,
    NoticeDigestEntry,
    NoticeKind,
    VoidDispute,
    direct_match_q,
)
from apps.matches.permissions import (
    direct_app_vouch_q,
    participant_player,
    settles_dispute,
    settles_void_dispute,
    vouch_level,
)
from apps.notifications import services as notification_services
from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)


def schedule_dispute_notices(match: Match, disputer_team: str) -> None:
    """Queue the dispute notices for ``match`` once the transaction commits."""
    transaction.on_commit(partial(send_dispute_notices, match.pk, disputer_team))


class HoldAsk(NamedTuple):
    """An open possible duplicate flag that asks the side of match
    ``match_pk`` to vouch (``models.asking_flag_q``)."""

    match_pk: int
    flag_pk: int


def schedule_hold_notices(began: Collection[HoldAsk]) -> None:
    """Queue the hold notices of one change once its transaction commits.

    ``began`` holds every ask that the change began: those of a new match's
    flags, and those of a player's report that was confirmed or whose last
    twin is gone (#712). Call it once for the change, with all of them, so
    that each recipient gets one notice for each match. Only
    ``counting.send_day_changes`` does.
    """
    if began:
        # The newest match first: for a new match, its own notice.
        asks = tuple(sorted(began, key=lambda ask: (-ask.match_pk, ask.flag_pk)))
        transaction.on_commit(partial(send_hold_notices, asks, timezone.now()))


def schedule_recorded_notice(match: Match) -> None:
    """Queue the recorded match notices for ``match`` once the transaction
    commits (#208)."""
    transaction.on_commit(partial(send_recorded_notice, match.pk))


def schedule_trial_notice(match: Match) -> None:
    """Queue the confirmation request for the trial ``match``'s players
    once the transaction commits (#371)."""
    transaction.on_commit(partial(send_trial_notice, match.pk))


def schedule_void_notice(
    match: Match, *, player_ids: Collection[int] | None = None
) -> None:
    """Queue the void notice for ``match``'s players once the transaction
    commits (#566): every participant, or only the Players in
    ``player_ids`` (a correction's dropped players)."""
    only = None if player_ids is None else sorted(player_ids)
    transaction.on_commit(partial(send_void_notice, match.pk, player_ids=only))


def schedule_void_dispute_notices(match: Match) -> None:
    """Queue the void dispute notices for ``match`` once the transaction
    commits (#586)."""
    transaction.on_commit(partial(send_void_dispute_notices, match.pk))


def schedule_release_notices(match_ids: list[int]) -> None:
    """Queue the ``send_release_notices`` task for the batched trial
    matches one bulk release confirmed (#371), once the transaction
    commits, or at once outside one.

    The task stores a recorded match notice digest entry for each of
    their players and those matches only (#37). Row ids only go to the
    broker.
    """
    transaction.on_commit(partial(_enqueue_release_notices, list(match_ids)))


def _enqueue_release_notices(match_ids: list[int]) -> None:
    """Queue the task. A broker error is logged by class only, and the
    run's notices are lost (ADR 0041)."""
    from apps.matches.tasks import send_release_notices as task

    try:
        task.delay(match_ids)
    except (OperationalError, OSError) as exc:
        logger.error("Could not queue release notices (%s).", type(exc).__name__)


def schedule_bulk_void_notices(run_id: int) -> None:
    """Queue the ``send_bulk_void_notices`` task for the Organizer's bulk
    void run ``run_id`` (#761), once the transaction commits.

    The transaction is the one that finishes the run, so the players hear
    once, and never about a run still going. The run's row id only goes to
    the broker.
    """
    transaction.on_commit(partial(_enqueue_bulk_void_notices, run_id))


def _enqueue_bulk_void_notices(run_id: int) -> None:
    """Queue the task. A broker error is logged by run id and class only,
    and the run's notices are lost (ADR 0041)."""
    from apps.matches.tasks import send_bulk_void_notices as task

    try:
        task.delay(run_id)
    except (OperationalError, OSError) as exc:
        logger.error(
            "Could not queue void notices for bulk void run %s (%s).",
            run_id,
            type(exc).__name__,
        )


def schedule_batch_notices(batch_id: int) -> None:
    """Queue the ``send_batch_notices`` task for the Submission Batch
    ``batch_id`` once the transaction commits (#208).

    The task stores the recorded match notice digest entries of each
    player (#37), sent as one email per player. It runs on its
    own, with its own time limits, so a large batch never shares the time
    of the task that finished it. Outside a transaction it is queued at
    once.
    """
    transaction.on_commit(partial(_enqueue_batch_notices, batch_id))


def _enqueue_batch_notices(batch_id: int) -> None:
    """Queue the task. A broker error is logged by id and class only, and
    the batch's notices are lost (ADR 0041)."""
    from apps.matches.tasks import send_batch_notices as task

    try:
        task.delay(batch_id)
    except (OperationalError, OSError) as exc:
        logger.error(
            "Could not queue notices for submission batch %s (%s).",
            batch_id,
            type(exc).__name__,
        )


def _failed(match_pk: int, exc: Exception, *, what: str = "match") -> int:
    logger.warning(
        "Could not queue notices for %s %s (%s).", what, match_pk, type(exc).__name__
    )
    return 0


@dataclass(frozen=True)
class _Notice:
    """One recipient's notice: what their digest entries and in-app
    notifications point at.

    ``teams`` maps a match's row id to the recipient's team in it, and is
    empty for a member of the Event's Organizer. ``ends_on`` is a hold's
    end date, None for every other kind. ``email`` is False when the
    recipient turned this email off (#303): notifications only.
    """

    account: "_User"
    kind: str
    matches: list[Match]
    teams: dict[int, str]
    ends_on: date | None = None
    email: bool = True


def _one(
    kind: str,
    account: "_User",
    match: Match,
    team: str | None,
    ends_on: date | None = None,
) -> _Notice:
    """A notice about one match."""
    teams = {} if team is None else {match.pk: team}
    return _Notice(account, kind, [match], teams, ends_on)


def _queue_one(
    match_pk: int,
    build: Callable[[], _Notice | None],
    made: list[int],
    *,
    what: str = "match",
) -> bool:
    """Build and store one recipient's notice; True when one was stored.

    ``build`` returns None when the recipient gets no notice. A failure is
    logged by ``_failed`` and does not stop the other recipients. Once
    the notice is stored for the digest, the recipient's notifications
    are made and their row ids added to ``made``. A notice whose email the
    recipient turned off (#303) is not stored, so it is not counted, and
    makes its notifications all the same (none for an inactive Account,
    which ``notify`` checks itself).
    """
    # The broad catch is safe: the change has committed, and one
    # recipient's notice is never worth dropping the others' over. Only
    # the class is logged, since an error's text can quote an address.
    try:
        notice = build()
        if notice is None or (notice.email and not _store(notice)):
            return False
    except SoftTimeLimitExceeded:
        # The task's time is up: stop, rather than log every recipient
        # left as a failure until the hard limit.
        raise
    except Exception as exc:
        _failed(match_pk, exc, what=what)
        return False
    _notify(notice, made, match_pk, what=what)
    return notice.email


def _store(notice: _Notice) -> bool:
    """Store the notice's digest entries, one per match (#37, ADR 0127).
    False when the Account is no longer active.

    Under the Account's share lock (the lock order of Account deletion,
    which deletes the entries), then the rows already waiting, locked in
    row id order in one statement, as the digest locks them. A notice
    already waiting is kept once, with its revision raised, so a digest
    run that read the row before leaves it for the next run; a hold keeps
    the later of its end dates.
    """
    with transaction.atomic():
        if not hold_active_account(notice.account.pk):
            return False
        match_ids = [match.pk for match in notice.matches]
        waiting = {
            entry.match_id: entry
            for entry in NoticeDigestEntry.objects.select_for_update()
            .filter(
                account_id=notice.account.pk,
                kind=notice.kind,
                match_id__in=match_ids,
            )
            .order_by("pk")
        }
        for match_id in match_ids:
            entry = waiting.get(match_id)
            if entry is None:
                entry, created = NoticeDigestEntry.objects.get_or_create(
                    account_id=notice.account.pk,
                    kind=notice.kind,
                    match_id=match_id,
                    defaults={
                        "team": notice.teams.get(match_id, ""),
                        "ends_on": notice.ends_on,
                    },
                )
                if created:
                    continue
            if notice.ends_on is not None and (
                entry.ends_on is None or notice.ends_on > entry.ends_on
            ):
                entry.ends_on = notice.ends_on
            entry.revision = F("revision") + 1
            entry.save(update_fields=["ends_on", "revision"])
    return True


def _notify(notice: _Notice, made: list[int], log_pk: int, *, what: str) -> None:
    """Make the recipient's notifications. A failure is logged by row id
    and class only, after the notice is stored, so it never stops it."""
    # The broad catch is safe for the same reasons as in _queue_one.
    try:
        made += notification_services.notify(
            notice.account, notice.kind, matches=notice.matches
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning(
            "Could not make notifications for %s %s (%s).",
            what,
            log_pk,
            type(exc).__name__,
        )


def send_dispute_notices(match_pk: int, disputer_team: str) -> int:
    """Store the dispute notices for match ``match_pk`` for the digest
    (#37). Returns how many.

    Runs after the dispute committed, so it reads the match again and
    stores nothing when it is no longer disputed.
    """
    # The broad catch is safe: the dispute has committed, and a notice is
    # never worth failing the caller over. Only the class is logged, since
    # an error's text can quote an address.
    made: list[int] = []
    try:
        return _send_dispute_notices(match_pk, disputer_team, made)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(match_pk, exc)
    finally:
        notification_services.queue_push(made)


def send_hold_notices(began: Sequence[HoldAsk], at: datetime) -> int:
    """Queue the hold notices of the change made ``at`` that time: for each
    match in ``began``, one to each recipient whose side owes a vouch that no
    older hold of it asks for already. Returns how many."""
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    made: list[int] = []
    try:
        return _send_hold_notices(began, at, made)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(began[0].match_pk, exc)
    finally:
        notification_services.queue_push(made)


def send_void_notice(
    match_pk: int, *, player_ids: Collection[int] | None = None
) -> int:
    """Store the void notice for match ``match_pk``'s players (#566), or
    only those whose Player is in ``player_ids``, for the digest (#37).
    Returns how many.

    Runs after the void committed, so it reads the match again and stores
    nothing when it is gone or not voided. One notice per active Account.
    """
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    made: list[int] = []
    try:
        match = Match.objects.filter(pk=match_pk, status=MatchStatus.VOIDED).first()
        if match is None:
            return 0
        seen: set[int] = set()
        count = 0
        for participant in _participants(match):
            if player_ids is not None and participant.player_id not in player_ids:
                continue
            account = participant.player.account
            if account.pk in seen or not account.is_active:
                continue
            seen.add(account.pk)
            count += _queue_one(
                match.pk,
                partial(
                    _one, NoticeKind.MATCH_VOIDED, account, match, participant.team
                ),
                made,
            )
        return count
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(match_pk, exc)
    finally:
        notification_services.queue_push(made)


def send_void_dispute_notices(match_pk: int) -> int:
    """Store the notices that a player disputed the void of match
    ``match_pk`` (#586), for the digest (#37). Returns how many.

    For each member who may settle it (``settles_void_dispute``), and each
    participant whose Account is active and who has not disputed the void.
    Runs after the dispute committed, so it stores nothing once no dispute
    of the void is open.
    """
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    made: list[int] = []
    try:
        return _send_void_dispute_notices(match_pk, made)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(match_pk, exc)
    finally:
        notification_services.queue_push(made)


def _send_void_dispute_notices(match_pk: int, made: list[int]) -> int:
    match = Match.objects.filter(pk=match_pk, status=MatchStatus.VOIDED).first()
    if match is None:
        return 0
    rows = list(
        VoidDispute.objects.filter(match=match).values_list("player_id", "outcome")
    )
    if not any(outcome == "" for _, outcome in rows):
        return 0
    disputed = {player_id for player_id, _ in rows}
    seen: set[int] = set()
    count = 0
    for participant in _participants(match):
        account = participant.player.account
        if account.pk in seen:
            continue
        # A member who plays never settles it, so is told only as a player.
        seen.add(account.pk)
        if participant.player_id in disputed or not account.is_active:
            continue
        count += _queue_one(
            match.pk,
            partial(
                _one, NoticeKind.MATCH_VOID_DISPUTED, account, match, participant.team
            ),
            made,
        )
    for member in _organizer_members(match):
        if member.pk in seen:
            continue
        count += _queue_one(
            match.pk,
            partial(_organizer_void_dispute_notice, member, match),
            made,
        )
    return count


def _organizer_void_dispute_notice(member: "_User", match: Match) -> _Notice | None:
    if not settles_void_dispute(member, match):
        return None
    return _one(NoticeKind.MATCH_VOID_DISPUTED, member, match, None)


def _organizer_members(match: Match) -> list["_User"]:
    """The active member Accounts of the match's Event's Organizer, by id,
    that have a method and no New Member Hold in force: Organizer
    authority needs both (ADR 0043, #232)."""
    if match.event_id is None:
        return []
    organizer_id = (
        Event.objects.filter(pk=match.event_id)
        .values_list("organizer_id", flat=True)
        .get()
    )
    return list(
        get_user_model()
        .objects.filter(
            is_active=True,
            pk__in=OrganizerMember.objects.filter(
                not_held(), organizer_id=organizer_id
            ).values("account_id"),
        )
        .filter(pk__in=accounts_with_mfa())
        .order_by("pk")
    )


def _participants(match: Match) -> list[MatchParticipant]:
    return list(
        MatchParticipant.objects.filter(match_id=match.pk)
        .select_related("player__account")
        .order_by("pk")
    )


def _send_dispute_notices(match_pk: int, disputer_team: str, made: list[int]) -> int:
    # workflow imports this module, so its helpers are imported here.
    from apps.matches.workflow import dispute_started_at

    match = Match.objects.filter(pk=match_pk).first()
    if match is None or match.status != MatchStatus.DISPUTED:
        return 0
    if dispute_started_at(match) is None:
        return 0
    # The dispute's end date is worked out again when the digest is sent.
    seen: set[int] = set()
    count = 0
    for participant in _participants(match):
        account = participant.player.account
        if participant.team == disputer_team or not account.is_active:
            continue
        if account.pk in seen:
            continue
        seen.add(account.pk)
        count += _queue_one(
            match.pk,
            partial(_one, NoticeKind.MATCH_DISPUTED, account, match, participant.team),
            made,
        )
    for member in _organizer_members(match):
        if member.pk in seen:
            continue
        seen.add(member.pk)
        count += _queue_one(
            match.pk,
            partial(_organizer_dispute_notice, member, match),
            made,
        )
    return count


def _organizer_dispute_notice(member: "_User", match: Match) -> _Notice | None:
    if not settles_dispute(member, match):
        return None
    return _one(NoticeKind.MATCH_DISPUTED, member, match, None)


def _send_hold_notices(
    began: Sequence[HoldAsk], change_at: datetime, made: list[int]
) -> int:
    targets: dict[int, set[int]] = {}
    for ask in began:
        targets.setdefault(ask.match_pk, set()).add(ask.flag_pk)
    count = 0
    for target_pk, flag_pks in targets.items():
        # The broad catch is safe for the same reasons as in _queue_one:
        # one held match's failure never drops the other held matches.
        try:
            count += _send_hold_target(target_pk, flag_pks, change_at, made)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            _failed(target_pk, exc)
    return count


def _asked_at(flag: MatchFlag) -> datetime:
    """When ``flag``, which asks its sides to vouch now, last began to
    (``models.asking_flag_q``).

    That is when it was made. Later for a flag of a player's report: when
    its last twin was voided, and, beside a trusted match, when the report
    was confirmed. Each of those ended a time in which the flag asked
    nobody, so the answer does not change while the flag asks. The hold
    period can begin later still (``workflow.hold_started_at``): that says
    when the hold ends, never who was told first.
    """
    from apps.matches.workflow import _became, _sides, _voided_twins

    sides = _sides(flag)
    reports = [side for side in sides if side.is_player_report]
    began = [
        _became(twin, MatchStatus.VOIDED)
        for report in reports
        for twin in _voided_twins(report)
    ]
    if len(reports) == 1:
        began.append(_became(reports[0], MatchStatus.CONFIRMED))
    return max([flag.created_at, *(at for at in began if at is not None)])


def _send_hold_target(
    target_pk: int, flag_pks: set[int], change_at: datetime, made: list[int]
) -> int:
    """The hold notices for one match that the flags ``flag_pks``, and maybe
    others, ask to vouch. The change made at ``change_at`` began the asks of
    ``flag_pks``, and this call speaks for it."""
    from apps.matches.workflow import flags_asking, hold_started_at

    match = Match.objects.filter(pk=target_pk).first()
    if match is None or match.status == MatchStatus.VOIDED:
        return 0
    asking = list(flags_asking(match).select_related("match", "duplicate_of"))
    ours = [flag for flag in asking if flag.pk in flag_pks]
    if not ours:
        return 0
    # Only a flag that asked before this change can have told a side that
    # owes a vouch. One that began to ask later has its own callback, which
    # skips this match because of ours. The changes to one lineup and date
    # wait for each other, so on one host their times have one order, and
    # ``change_at`` is fixed with the change: of the callbacks that run
    # late, the first change's tells. The times come from the clock of each
    # host (web or worker), so clocks that differ by more than the time
    # between two changes can leave a hold untold.
    older = [
        flag
        for flag in asking
        if flag.pk not in flag_pks and _asked_at(flag) < change_at
    ]
    # A report confirmed long after the flag was made may hold a match whose
    # period is already over: never name a day in the past (#712).
    ends_on = max(
        _ends_on(
            max(hold_started_at(flag) or flag.created_at for flag in ours),
            settings.MATCH_DUPLICATE_HOLD_DAYS,
        ),
        _ends_on(timezone.now(), 0),
    )
    return _send_holds_for(match, ends_on, ours, older, made)


def _send_holds_for(
    match: Match,
    ends_on: date,
    ours: list[MatchFlag],
    older: list[MatchFlag],
    made: list[int],
) -> int:
    """One hold notice to each Account that may vouch for ``match`` and
    whose side owes a vouch on one of ``ours``, the flags of this change, but
    on none of the ``older`` ones."""
    teams: dict[int, str] = {}
    candidates: list[_User] = []
    for participant in _participants(match):
        account = participant.player.account
        teams.setdefault(account.pk, participant.team)
        candidates.append(account)
    candidates += _organizer_members(match)
    seen: set[int] = set()
    count = 0
    for account in candidates:
        if account.pk in seen or not account.is_active:
            continue
        seen.add(account.pk)
        count += _queue_one(
            match.pk,
            partial(
                _hold_notice,
                account,
                match,
                teams.get(account.pk),
                ends_on,
                ours,
                older,
            ),
            made,
        )
    return count


def _hold_notice(
    account: "_User",
    match: Match,
    team: str | None,
    ends_on: date,
    ours: list[MatchFlag],
    older: list[MatchFlag],
) -> _Notice | None:
    if vouch_level(account, match) is None:
        return None
    if not _side_owes_vouch(ours, match, team):
        # It vouched before the flag began to ask, as for a trusted match
        # beside a report that was not confirmed yet. A flag of a later
        # change has its own callback, which tells this side.
        return None
    if _side_owes_vouch(older, match, team):
        # The recipient's side still owes a vouch on an older open hold of
        # this match, so it was told when that hold began, and the vouch
        # it owes covers this flag too: vouch_for_match covers every open
        # flag that holds the match. Telling it again for every new near
        # duplicate would grow with the square of the submissions. A side
        # that has vouched on every older hold must be told, since this
        # flag needs its new vouch.
        return None
    return _one(NoticeKind.MATCH_HELD, account, match, team, ends_on)


def _side_owes_vouch(
    flags: Iterable[MatchFlag], match: Match, team: str | None
) -> bool:
    """True when the recipient's side has not vouched for ``match`` on every
    one of ``flags``. The digest asks it of every flag that asks the match
    when it sends."""
    return any(not _side_vouched(flag, match, team) for flag in flags)


def _side_vouched(flag: MatchFlag, match: Match, team: str | None) -> bool:
    """True when the recipient's side has vouched for ``match`` on ``flag``.

    For an Event match the side is its Organizer: any vouch row on the
    flag for the match (only the Organizer's actors write one). For a
    self-reported match, a trial match (#371), or a direct match (#555) it
    is the recipient's team: a vouch from an Account whose Player plays on
    that team in the match. The vouch of the app that submitted a direct
    match covers both teams (``direct_app_vouch_q``, #558).
    """
    vouches = MatchVouch.objects.filter(flag=flag, match_id=match.pk)
    if match.event_id is not None and not match.organizer_trial:
        return vouches.exists()
    if vouches.filter(direct_app_vouch_q()).exists():
        return True
    if team is None:
        return False
    teammates = MatchParticipant.objects.filter(match_id=match.pk, team=team).values(
        "player__account_id"
    )
    return vouches.filter(account_id__in=teammates).exists()


_RECORDED_STATUSES = (MatchStatus.CONFIRMED, MatchStatus.DISPUTED)
# A trial match of either kind (#371, #557): its players confirm it.
_TRIAL = Q(organizer_trial=True) | Q(application_trial=True)


def send_recorded_notice(match_pk: int) -> int:
    """Queue the recorded match notices for match ``match_pk``. Returns how
    many.

    Runs after the match committed, so it reads the match again and sends
    nothing when it is gone, or no longer confirmed or disputed.
    """
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    made: list[int] = []
    try:
        matches = list(Match.objects.filter(pk=match_pk, status__in=_RECORDED_STATUSES))
        return _send_recorded(matches, match_pk, made, what="match")
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(match_pk, exc)
    finally:
        notification_services.queue_push(made)


def send_trial_notice(match_pk: int) -> int:
    """Queue the confirmation request for the trial match ``match_pk``'s
    players (#371). Returns how many.

    Runs after the match committed, so it reads the match again and sends
    nothing when it is gone, no longer pending, or not a trial match.
    """
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    made: list[int] = []
    try:
        matches = list(
            Match.objects.filter(_TRIAL, pk=match_pk, status=MatchStatus.PENDING)
        )
        return _send_trial(matches, match_pk, made, what="match")
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(match_pk, exc)
    finally:
        notification_services.queue_push(made)


def send_batch_notices(batch_id: int) -> int:
    """Queue one recorded match notice per player for the Submission Batch
    ``batch_id``, listing each of their matches in it that a trusted
    submitter recorded (an Event match, or a direct match out of its
    application's trial, #557) and that is confirmed or disputed, in the
    batch's order, and one confirmation request per player listing their
    trial matches in it that are still pending (#371). Returns how many."""
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    made: list[int] = []
    try:
        in_batch = Match.objects.filter(submission_batch_id=batch_id).order_by(
            "sequence", "pk"
        )
        # A direct trial match (#557) gets no recorded notice here: its
        # players confirmed it themselves, or the release that confirmed
        # it told them.
        recorded = list(
            in_batch.filter(
                Q(event__isnull=False)
                | (direct_match_q() & Q(application_trial=False)),
                status__in=_RECORDED_STATUSES,
            )
        )
        trial = list(in_batch.filter(_TRIAL, status=MatchStatus.PENDING))
        return _send_recorded(recorded, batch_id, made, what="submission batch") + (
            _send_trial(trial, batch_id, made, what="submission batch")
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(batch_id, exc, what="submission batch")
    finally:
        notification_services.queue_push(made)


def send_release_notices(match_ids: list[int]) -> int:
    """Queue one recorded match notice per player listing the matches of
    ``match_ids`` (one bulk release's batched matches, #371) that are
    still confirmed or disputed, in row order. Returns how many."""
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    log_pk = min(match_ids, default=0)
    made: list[int] = []
    try:
        matches = list(
            Match.objects.filter(
                pk__in=match_ids, status__in=_RECORDED_STATUSES
            ).order_by("pk")
        )
        return _send_recorded(matches, log_pk, made, what="release")
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(log_pk, exc, what="release")
    finally:
        notification_services.queue_push(made)


def send_bulk_void_notices(run_id: int) -> int:
    """Queue one void notice per player listing their matches that the
    Organizer's bulk void run ``run_id`` voided (#761), in the order of the
    file. Returns how many."""
    # The broad catch is safe for the same reasons as in
    # send_dispute_notices.
    made: list[int] = []
    try:
        run = BulkVoidRun.objects.only("notice_match_ids").get(pk=run_id)
        matches = list(
            Match.objects.filter(
                pk__in=run.notice_match_ids, status=MatchStatus.VOIDED
            ).order_by("sequence", "pk")
        )
        return _send_per_player(
            matches, run_id, made, what="bulk void run", kind=NoticeKind.MATCH_VOIDED
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        return _failed(run_id, exc, what="bulk void run")
    finally:
        notification_services.queue_push(made)


def _send_recorded(
    matches: list[Match], log_pk: int, made: list[int], *, what: str
) -> int:
    """One recorded notice per participating Player listing their ``matches``."""
    return _send_per_player(
        matches, log_pk, made, what=what, kind=NoticeKind.MATCH_RECORDED
    )


def _send_trial(
    matches: list[Match], log_pk: int, made: list[int], *, what: str
) -> int:
    """One confirmation request per participating Player listing their
    pending trial ``matches`` (#371)."""
    return _send_per_player(
        matches,
        log_pk,
        made,
        what=what,
        kind=NoticeKind.MATCH_CONFIRMATION_REQUESTED,
    )


def _send_per_player(
    matches: list[Match],
    log_pk: int,
    made: list[int],
    *,
    what: str,
    kind: str,
) -> int:
    """One notice per participating Player listing their ``matches``."""
    order = {match.pk: index for index, match in enumerate(matches)}
    by_pk = {match.pk: match for match in matches}
    players: dict[int, tuple[Player, list[Match], dict[int, str]]] = {}
    participants = MatchParticipant.objects.filter(
        match_id__in=list(by_pk)
    ).select_related("player__account")
    for participant in sorted(participants, key=lambda p: (order[p.match_id], p.pk)):
        player = participant.player
        _player, listed, teams = players.setdefault(player.pk, (player, [], {}))
        listed.append(by_pk[participant.match_id])
        teams[participant.match_id] = participant.team
    count = 0
    for player, listed, teams in players.values():
        count += _queue_one(
            log_pk,
            partial(_player_notice, kind, player, listed, teams),
            made,
            what=what,
        )
    return count


def _player_notice(
    kind: str, player: Player, matches: list[Match], teams: dict[int, str]
) -> _Notice | None:
    """The player's notice, listing only the matches they may confirm or
    dispute: a recorded notice, a trial match's confirmation request
    (#371), or the void notice of a whole upload (#761). Only a recorded notice follows the player's
    ``recorded_match_emails`` (#303)."""
    if not player.account.is_active:
        return None
    mine = [match for match in matches if participant_player(player.account, match)]
    if not mine:
        return None
    email = kind != NoticeKind.MATCH_RECORDED or player.recorded_match_emails
    return _Notice(player.account, kind, mine, teams, email=email)


def _ends_on(start: datetime, days: int) -> date:
    """The UTC date ``days`` days after ``start``."""
    return (start.astimezone(UTC) + timedelta(days=days)).date()
