"""The match confirmation workflow: every change to a Match after it is created.

Score confirmation is a security-sensitive area (CLAUDE.md, hard rule 8),
and the ledger is append-only (hard rule 3). These services are the only
code that changes a Match's status, and nothing changes any other field
of a Match: an edit voids the old match and creates a corrected one.

States and transitions:

- ``confirm_match``: a participant records their confirmation. A pending
  match becomes confirmed once at least one player of each team has
  confirmed it. A member (either role) of the match's Event's verified
  Organizer, or an approved application that Organizer owns or granted an
  Organizer Application Grant, confirms a pending match alone.
- ``dispute_match``: a participant disputes a pending or confirmed match,
  which becomes disputed. After commit, the other team's players and, for
  an Event match, its verified Organizer's members get a dispute notice
  (``apps.matches.notices``, #272).
- ``withdraw_dispute``: a participant withdraws their open dispute (#267).
  Once no dispute is open, the match goes back to confirmed when it was
  confirmed as the dispute began, else to pending. A voided match refuses
  it.
- ``resolve_dispute``: the match's Event's verified Organizer
  (``settles_dispute``: a member whose Player is not in the match's
  correction chain, or the approved application that submitted the match
  and still acts for that Organizer, ADR 0034) resolves a disputed match
  as confirmed or voided, with a required reason. The application that
  submitted a direct match resolves it as voided only, out of its trial
  (``settles_direct_dispute``, #558).
- ``edit_match``: an actor ``can_change_match`` allows voids a match and
  creates its correction (``corrects`` links it to the old one) in one
  transaction, through the creation core ``record_match`` uses:
  validation, model rules, locks, duplicate checks, and flags. Only the
  Event's verified Organizer settling the dispute, with a required
  reason, edits a disputed match with an Event. An application corrects
  none of its direct matches in its trial, and out of it also a disputed
  one, with a reason (#558). On the player path
  (``as_player=True``, #267) a participant corrects a pending or disputed
  self-reported match (no Event, no Club) with the same teams; the
  correction is always pending, with the corrector's confirmation, and
  the corrector's Account is its submitter (the maintainer's decision on
  #267). Every other edit keeps the old match's submitter (ADR 0013).
  On the Organizer's route (``as_organizer=True``, #566) a member
  ``manages_event_matches`` allows corrects a pending, confirmed, or
  disputed match of its Event, always with a reason.
- ``void_match`` (#33): an actor ``can_void_match`` allows (the approved
  application that submitted the match while the Event's verified
  Organizer owns or granted it, or a member of that Organizer whose
  Player is not in the match's correction chain, or the application that
  submitted a direct match, out of its trial, #558) voids a pending or
  confirmed match, with no reason. A disputed match goes through
  ``resolve_dispute`` with outcome voided, under its rules. The partner
  DELETE calls it. On the Organizer's route (``as_organizer=True``, #566)
  a member ``manages_event_matches`` allows voids a match of its Event,
  and a reason is required for every status. On that route a member may
  correct or void a match they play in, except one with a dispute, open
  or settled (#596, ADR 0130).
- ``dispute_void`` and ``withdraw_void_dispute`` (#586, ADR 0131): a
  player of a match its Event's Organizer voided itself disputes that
  void, for 30 days, and withdraws that dispute. The match stays voided:
  the dispute is a ``VoidDispute`` row beside it.
- ``uphold_void``, ``restore_voided_match``, and
  ``correct_voided_match`` (#586): a member ``settles_void_dispute``
  allows settles every open dispute of a void, with a required reason.
  The void stands, or a new confirmed match that ``corrects`` the voided
  one is recorded: a copy, or a corrected result. No voided match ever
  changes.
- ``expire_unconfirmed_matches``: voids pending matches older than
  ``MATCH_CONFIRMATION_EXPIRY_DAYS`` (30 by default).
- ``expire_disputes_and_holds``: voids a disputed match whose first open
  dispute is older than ``MATCH_DISPUTE_EXPIRY_DAYS``, and the newer match
  of a possible duplicate flag open for longer than
  ``MATCH_DUPLICATE_HOLD_DAYS`` whose earlier match is confirmed. A
  correction keeps its original's place in that order while its chain
  keeps the same teams and date, and a trusted match takes the place of a
  confirmed player's report it repeats. Such a report is voided itself
  once the trusted match counts (#712, ADR 0148). That ends the flag's hold on the
  earlier match, which counts again unless another open flag still holds
  it (ADR 0034). It also closes a dispute of an Organizer's void that
  nobody settled in ``MATCH_DISPUTE_EXPIRY_DAYS``; that void stands
  (#586).
- ``vouch_for_match``: an actor says a match held by a possible duplicate
  flag is not a duplicate (ADR 0034, #270), at the match's own level
  (``vouch_level``): an Event match by its Event's verified Organizer, a
  self-reported match by one player of each team, and a direct match by
  one player of each team or its own application (#558). Each vouch is a
  ``MatchVouch`` row with a ``match.vouch`` Audit Event. A flag whose two
  matches are both vouched for is resolved as approved. It changes no
  Match: a resolved flag stops holding its matches from counting. Nobody
  vouches on the flag between a player's report and a trusted match with
  the same scores: the two are one match (ADR 0148).
- ``void_submission_batch``: a moderator voids every match of one
  Submission Batch (an upload), found by the batch link, each in its own
  transaction with its own ``match.void`` Audit Event, and one
  ``match.bulk_void`` Audit Event for the run.
- ``void_submitter_matches``: the same for every match one submitter (an
  Account or a Partner Application) recorded on or after a date.
  Each run is a stored ``BulkVoidRun`` (#542, ADR 0125):
  ``start_submission_batch_void`` and ``start_submitter_void`` check and
  store it, and ``run_bulk_void`` voids its matches, resuming where it
  stopped. The match admin queues ``apps.matches.tasks.run_bulk_void``.
- ``start_revocation_void`` (#559, ADR 0128): stores such a run for the
  trial matches of an application a moderator is revoking. It voids the
  ones still waiting for confirmation: the pending ones, and the disputed
  ones that were pending when their dispute began. A confirmed one stays,
  and one on hold still counts when its hold ends.
- ``start_results_file_void`` (#761): stores such a run for a member of
  an Event's Organizer that voids every match of one of its results
  files. No moderator rule applies: each match goes through
  ``void_match`` as the Organizer, under all its rules.
- ``release_submission_batch``, ``release_organizer_matches`` (#371,
  ADR 0064), and ``release_application_matches`` (#557, ADR 0128): a
  moderator confirms the pending trial matches of one Submission Batch,
  of one Organizer's Events, or of one Partner Application's direct
  matches, the last two recorded on or after a date, each in its own
  transaction with its own ``match.confirm`` Audit
  Event (``after.rule = "trial_release"``) and one ``match.bulk_release``
  Audit Event for the run. A moderator who played in a match, who is a
  member of its Organizer or of its application's owning Organizer, or
  who owns the application never releases it. An application's trial
  match recorded after its trial (a correction, or a repeat of a result
  that rests on its players, #558) is never released: its players decide.

Moderators do not review single matches (#273, ADR 0034): they never
confirm, resolve, edit, or void one match, and no flag is resolved by a
moderator. Their only match actions are the bulk void and the bulk
release of trial matches (#371), which apply
``apps.matches.permissions.moderates`` to each match: a match whose
correction chain holds the moderator's own Player is refused, and so is
a match an open flag links to such a match when voiding it would end
that hold (#326). The one exception is a revocation's run (#559), which
asks neither: its voids follow from the revocation, not from a
moderator's judgment of a match.

Each service checks permission first and raises ``MatchActionDenied``
(fixed text) before it reveals anything about the match. It then locks
the match row and checks its state, raising ``MatchStateError`` (fixed
text) for a change the state does not allow. Every transition writes one
Audit Event in its transaction; a repeated action that changes nothing
writes none. The exception is the bulk services (``void_submission_batch``,
``void_submitter_matches``), which record one ``match.bulk_void`` every
run, even a rerun that voids nothing, as an Organizer's run does. They
void each match in its own transaction, so never call them inside an outer ``transaction.atomic()``:
that would hold every match's lineup lock until it ends. Signals
(``apps.matches.signals``) are sent inside the transaction, after the rows
and the Audit Event.

Lock order: every service takes advisory locks before the row lock, as
``record_match`` does, so no two paths wait on each other in opposite
orders. Each takes the match's lineup lock (``record_match``'s key for its
players and date), so whether flag-linked matches count, which decides
hold and release signals, is read and changed one transaction at a time.
``edit_match`` also takes the external id lock and the new lineup's lock.
``edit_match`` and ``void_match`` take the acting Account and the Event
row's share lock before the advisory locks, and the Organizer row's share
lock after the row lock.
The void dispute services follow the same orders: ``restore_voided_match``
and ``correct_voided_match`` take ``edit_match``'s, ``uphold_void`` takes
``resolve_dispute``'s, and ``VoidDispute`` rows are always locked last.
``confirm_match`` of an application's trial match takes the acting Account
first and the application row last (#559).
Expiry only tries the lineup lock and skips a match it cannot get.
"""

import logging
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from time import monotonic
from typing import TYPE_CHECKING, Any, cast

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, models, transaction
from django.db.models import (
    BigIntegerField,
    BooleanField,
    Case,
    CharField,
    DateTimeField,
    Exists,
    ExpressionWrapper,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.expressions import RawSQL
from django.db.models.functions import Cast
from django.utils import timezone
from oauth2_provider.models import get_application_model

from apps.accounts.mfa import accounts_with_mfa
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event, snapshot
from apps.clubs.models import OrganizerMember, not_held
from apps.matches.counting import (
    counting,
    day_before,
    linked,
    send_count_changes,
    send_day_changes,
)
from apps.matches.models import (
    BulkVoidRun,
    BulkVoidScope,
    ConfirmationDecision,
    FlagReason,
    FlagResolution,
    Match,
    MatchConfirmation,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    MatchType,
    MatchVouch,
    ResultsFile,
    SubmissionBatch,
    Team,
    VoidDispute,
    VoidDisputeOutcome,
    asking_flag_q,
    direct_match_q,
    flagged_by,
    holding_flag_q,
    holding_flags,
    open_duplicate_flags,
    twin_flag_q,
)
from apps.matches.notices import (
    schedule_batch_notices,
    schedule_bulk_void_notices,
    schedule_dispute_notices,
    schedule_recorded_notice,
    schedule_release_notices,
    schedule_void_dispute_notices,
    schedule_void_notice,
)
from apps.matches.permissions import (
    ORGANIZER_VOID_RULE,
    Actor,
    MatchActionDenied,
    MatchPermissionDenied,
    MatchSubmission,
    OrganizerChangeRefusal,
    can_change_match,
    can_confirm_as_organizer,
    can_correct_as_player,
    can_create_match,
    can_manage_events,
    can_void_match,
    change_window_closed,
    corrects_as_player,
    direct_app_vouch_q,
    in_direct_trial,
    is_moderator,
    manages_event_matches,
    moderates,
    organizer_change_refusal,
    organizer_void_events,
    organizer_voided_at,
    participant_player,
    settles_direct_dispute,
    settles_dispute,
    settles_void_dispute,
    void_disputable_until,
    vouch_level,
)
from apps.matches.repeats import (
    SENT_SEPARATELY_RULE,
    VOUCHED_RULE,
    Claim,
    plan_correction,
    plan_restore,
    restated_flags,
    same_day_chain,
    same_day_matches,
    stored_lineup,
)
from apps.matches.services import (
    REPEAT_RULE,
    DuplicateMatchError,
    MatchDraft,
    advisory_lock,
    audit_actor,
    check_external_id,
    claim_lineup_lock_key,
    draft_match,
    duplicate_error,
    earliest_played_on,
    hold_direct_authority,
    hold_event,
    hold_organizer_trial,
    hold_revocation,
    hold_submitting_account,
    insert_draft,
    keep_rating_format,
    lock_draft,
    near_duplicates,
    refuse_inactive_players,
    repeats_unsettled,
    share_lock_event,
    stored_lineup_lock_key,
    try_advisory_lock,
)
from apps.matches.signals import (
    MatchChange,
    match_changed,
    match_confirmed,
    match_corrected,
    match_teams_confirmed,
    match_voided,
)
from apps.players.models import Player
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.clubs.models import Organizer
    from apps.partners.models import PartnerApplication

logger = logging.getLogger(__name__)

_RESOLUTIONS = frozenset({MatchStatus.CONFIRMED, MatchStatus.VOIDED})


class MatchStateError(ValueError):
    """The match's status does not allow this change. Fixed text, and one
    code (the API's 409 ``conflict``, kept stable, ADR 0102) whatever the
    status."""

    message = "This match cannot make this change in its current status."
    code = ConflictCode.CONFLICT

    def __init__(self) -> None:
        super().__init__(self.message)


class ExpiryFailed(RuntimeError):
    """Some matches could not be expired. ``failed`` is how many.

    The message gives only the count.
    """

    def __init__(self, failed: int) -> None:
        self.failed = failed
        super().__init__(f"{failed} matches could not be expired.")


def _lock_row(match: Match) -> Match:
    """The match's row, locked until the transaction ends."""
    return Match.objects.select_for_update().get(pk=match.pk)


def _lock(match: Match) -> Match:
    """Take the match's lineup lock, then its row lock, and return the row.

    The lineup lock is the one ``record_match`` takes for this lineup and
    date, so whether flag-linked matches count (they share it) is read and
    changed by one transaction at a time. A match's lineup never changes,
    so the key can be read before the lock.
    """
    advisory_lock(stored_lineup_lock_key(match))
    return _lock_row(match)


def _set_status(match: Match, status: MatchStatus) -> dict[str, object]:
    """Save a new status on a locked match. Returns the snapshot before."""
    before = snapshot(match, ["status"])
    match.status = status
    match.save(update_fields=["status"])
    return before


def _saved(match: Match) -> None:
    if match.pk is None:
        raise MatchActionDenied


def _both_teams_confirmed(match: Match) -> bool:
    confirmed_players = MatchConfirmation.objects.filter(
        match=match, decision=ConfirmationDecision.CONFIRM
    ).values("player_id")
    teams = set(
        MatchParticipant.objects.filter(
            match=match, player_id__in=confirmed_players
        ).values_list("team", flat=True)
    )
    return teams >= {Team.A, Team.B}


def awaiting_confirmation(player: Player | int) -> QuerySet[Match]:
    """The matches waiting for ``player``'s team to confirm them. Read only.

    A Match is listed when ``player`` played in it, no player on
    ``player``'s team has confirmed it, and it is pending, or it is a
    confirmed self-reported match (#647, ADR 0024). A pending match needs
    one confirmation from each team (``_both_teams_confirmed``), so once a
    teammate confirms, the team is done and the match is not listed. A
    match the other team alone confirmed is listed. ``record_match`` itself
    records no confirmation, so a match it created is listed for its
    submitter too, but ``create_match`` confirms for the submitter's team
    in the same transaction (#197), so a match submitted there is not.

    A trusted submitter's exact duplicate confirms a pending self-reported
    match without the players (``record_match``), but the engine rates a
    self-reported match only once a player on each team confirmed it. So
    such a match stays listed for a team that has not confirmed it, and
    their confirmation rates it (``match_teams_confirmed``).

    One row per Match: a Player plays in a Match at most once (a database
    constraint), so the join on participants adds no duplicates.
    """
    viewer_team = MatchParticipant.objects.filter(
        match=OuterRef("pk"), player=player
    ).values("team")[:1]
    team_confirmed = MatchConfirmation.objects.filter(
        match=OuterRef("pk"),
        decision=ConfirmationDecision.CONFIRM,
        player__match_participations__match=OuterRef("pk"),
        player__match_participations__team=OuterRef("viewer_team"),
    )
    return (
        Match.objects.filter(
            Q(status=MatchStatus.PENDING)
            | Q(status=MatchStatus.CONFIRMED, match_type=MatchType.SELF_REPORTED),
            participants__player=player,
        )
        .annotate(viewer_team=Subquery(viewer_team))
        .filter(~Exists(team_confirmed))
    )


def _record_decision(
    match: Match, player: Player, decision: ConfirmationDecision
) -> bool:
    """Add the player's decision, unless they already gave it.

    Returns True when it added the row, False when it was already there.
    """
    if MatchConfirmation.objects.filter(
        match=match, player=player, decision=decision
    ).exists():
        return False
    MatchConfirmation.objects.create(match=match, player=player, decision=decision)
    return True


def _confirm(locked: Match, actor: Actor) -> None:
    day = day_before(linked(locked), changing=locked)
    before = _set_status(locked, MatchStatus.CONFIRMED)
    record_event(
        action=AuditAction.MATCH_CONFIRM,
        target=locked,
        before=before,
        after=snapshot(locked, ["status"]),
        **audit_actor(actor),
    )
    match_confirmed.send(sender=Match, match=locked)
    # A player report holds another sender's match once it is confirmed
    # (``holding_flag_q``, #712).
    send_day_changes(day, changed=locked)


def confirm_match(match: Match, *, actor: Actor) -> Match:
    """Record ``actor``'s confirmation of ``match`` and return the match.

    An organizer (see ``can_confirm_as_organizer``) confirms a pending
    match alone; for a confirmed match it does nothing. A participant adds
    their confirmation to a pending or confirmed match, and a pending match
    becomes confirmed once each team has one. A repeat does nothing. On a
    confirmed self-reported match (a trusted submitter's duplicate
    confirmed it, #647), the confirmation that completes both teams sends
    ``match_teams_confirmed``, so the match is rated; the status does not
    change, so it writes no Audit Event and sends no ``match_confirmed``. A
    disputed or voided match raises ``MatchStateError``: a disputed match
    is settled by withdrawing every open dispute (``withdraw_dispute``) or
    by the Event's Organizer. Anyone else gets ``MatchActionDenied``. An
    actor who is both organizer and participant takes the organizer path.

    A pending trial match of a revoked application (#559, ADR 0128) also
    raises ``MatchStateError``: it never counts, even before the
    revocation's run has voided it. While the application is only
    suspended, its players still confirm. The application row is read
    under its share lock, last in the lock order. For a trial match the
    acting Account's share lock comes first, as in ``edit_match``: the
    confirmation row and its Audit Event name that Account and its Player,
    and an owner deleting their Account locks both before the application.
    """
    _saved(match)
    organizer = can_confirm_as_organizer(actor, match)
    player = None if organizer else participant_player(actor, match)
    if not organizer and player is None:
        raise MatchActionDenied
    with transaction.atomic():
        if match.application_trial:  # Set at creation, never changed.
            try:
                hold_submitting_account(actor)
            except MatchPermissionDenied:
                raise MatchActionDenied from None
        locked = _lock(match)
        if organizer:
            if locked.status == MatchStatus.CONFIRMED:
                return locked
            if locked.status != MatchStatus.PENDING:
                raise MatchStateError
            _confirm(locked, actor)
            return locked
        assert player is not None  # noqa: S101 - for mypy: no organizer and no player was refused
        if locked.status not in (MatchStatus.PENDING, MatchStatus.CONFIRMED):
            raise MatchStateError
        if locked.status == MatchStatus.PENDING and locked.application_trial:
            application = locked.submitted_by_application
            assert application is not None  # noqa: S101 - for mypy: a check constraint
            if hold_revocation(application):
                raise MatchStateError
        # A confirmed self-reported match rates only once a player on
        # each team confirmed it (#647): note whether this confirmation
        # completes the teams.
        awaits_teams = (
            locked.status == MatchStatus.CONFIRMED
            and locked.match_type == MatchType.SELF_REPORTED
            and not _both_teams_confirmed(locked)
        )
        added = _record_decision(locked, player, ConfirmationDecision.CONFIRM)
        if locked.status == MatchStatus.PENDING and _both_teams_confirmed(locked):
            _confirm(locked, actor)
        elif awaits_teams and added and _both_teams_confirmed(locked):
            match_teams_confirmed.send(sender=Match, match=locked)
        return locked


def dispute_match(match: Match, *, actor: Actor) -> Match:
    """Record a participant's dispute of ``match`` and return the match.

    A pending or confirmed match becomes disputed, with one
    ``match.dispute`` Audit Event, and a match that was counting sends
    ``match_changed`` with ``change=dispute``. A disputed match only gains
    the participant's dispute row. A participant disputes a match at most
    once: a repeat (also after the Event's Organizer resolved the dispute
    as confirmed, and after the participant withdrew it) does
    nothing. A voided match raises
    ``MatchStateError``. Only a participant may dispute. A dispute takes no
    reason: Audit Events are append-only, and a participant's free text
    could hold a name. A match that becomes disputed schedules its dispute
    notices (``schedule_dispute_notices``), queued after commit.
    """
    _saved(match)
    player = participant_player(actor, match)
    if player is None:
        raise MatchActionDenied
    with transaction.atomic():
        locked = _lock(match)
        if locked.status == MatchStatus.VOIDED:
            raise MatchStateError
        # A participant disputes a match once. A repeat, even after the
        # Event's Organizer resolved the dispute as confirmed, changes
        # nothing.
        if not can_dispute(locked.status, player.pk, _confirmations(locked)):
            return locked
        _record_decision(locked, player, ConfirmationDecision.DISPUTE)
        if locked.status == MatchStatus.DISPUTED:
            return locked
        was_counting = locked.is_counted()
        before_counts = counting(linked(locked))
        before = _set_status(locked, MatchStatus.DISPUTED)
        record_event(
            action=AuditAction.MATCH_DISPUTE,
            target=locked,
            before=before,
            after=snapshot(locked, ["status"]),
            **audit_actor(actor),
        )
        schedule_dispute_notices(
            locked,
            MatchParticipant.objects.filter(match=locked, player=player)
            .values_list("team", flat=True)
            .get(),
        )
        if was_counting:
            match_changed.send(
                sender=Match,
                match=locked,
                change=MatchChange.DISPUTE,
                earliest_date=locked.played_on,
            )
        # A report that is no longer confirmed holds no trusted match (#712).
        send_count_changes(before_counts)
        return locked


@dataclass(frozen=True)
class OpenDisputes:
    """The disputes open in a match's current disputed period
    (``open_disputes_of``), in id order, and the period's opening row."""

    open_disputes: list[MatchConfirmation]
    opening_pk: int | None


def open_disputes_of(
    confirmations: Iterable[MatchConfirmation], opener_id: int | None
) -> OpenDisputes:
    """Which disputes of a match are open. Reads only its arguments.

    ``confirmations`` are all the match's rows in id order, and
    ``opener_id`` is the Player whose dispute began the period
    (``_dispute_period``), None when unknown. The opener's dispute row is
    the opening row. The open disputes are the dispute rows from it on
    whose player has not withdrawn. Rows before it belong to an earlier
    period that a resolution settled, so they are never open again. With
    no opening row (rows written outside the services), every dispute row
    not withdrawn counts as open and ``opening_pk`` is None.

    Only ids are compared, never times. One match's rows are written under
    its row lock, so id order is insertion order.
    """
    rows = list(confirmations)
    disputes = [row for row in rows if row.decision == ConfirmationDecision.DISPUTE]
    withdrawn = {
        row.player_id for row in rows if row.decision == ConfirmationDecision.WITHDRAW
    }
    opening_pk = next(
        (
            row.pk
            for row in disputes
            if opener_id is not None and row.player_id == opener_id
        ),
        None,
    )
    return OpenDisputes(
        [
            row
            for row in disputes
            if row.player_id not in withdrawn
            and (opening_pk is None or row.pk >= opening_pk)
        ],
        opening_pk,
    )


def can_dispute(
    status: str, player_id: int, confirmations: Iterable[MatchConfirmation]
) -> bool:
    """Whether ``dispute_match`` records a new dispute for a participant.

    The match is not voided, and the player has no dispute row on it: a
    withdrawn or settled dispute is still their one dispute. The service
    and the match responses share this rule (#619).
    """
    return status != MatchStatus.VOIDED and not any(
        row.player_id == player_id and row.decision == ConfirmationDecision.DISPUTE
        for row in confirmations
    )


def can_withdraw_dispute(status: str, player_id: int, disputes: OpenDisputes) -> bool:
    """Whether ``withdraw_dispute`` records a new withdrawal for a participant.

    The match is disputed and the player's own dispute is open in the
    current period. With no opening row the period's disputes are unknown,
    so nobody may withdraw (fail closed). The service and the match
    responses share this rule (#619).
    """
    return (
        status == MatchStatus.DISPUTED
        and disputes.opening_pk is not None
        and any(row.player_id == player_id for row in disputes.open_disputes)
    )


@dataclass(frozen=True)
class _DisputePeriod(OpenDisputes):
    """The current disputed period of a match (``_dispute_period``)."""

    event: AuditEvent | None


def _confirmations(match: Match) -> list[MatchConfirmation]:
    """The match's confirmation rows, read now, in id order."""
    return list(MatchConfirmation.objects.filter(match_id=match.pk).order_by("pk"))


def _dispute_period(match: Match) -> _DisputePeriod:
    """The current disputed period's ``match.dispute`` event and open disputes.

    The period starts at the match's latest ``match.dispute`` Audit Event
    (by id: every change into disputed writes exactly one). Its actor is
    the Account whose Player wrote the period's first dispute row, the
    opening row. ``open_disputes_of`` says which disputes are open. With no
    event or no opening row (rows written outside the services) both
    callers fail closed: ``withdraw_dispute`` refuses every withdrawal, so
    the match stays disputed until a resolution or expiry, and
    ``dispute_started_at`` uses the event's time (the later, safe start).
    """
    event = (
        _match_events()
        .filter(action=AuditAction.MATCH_DISPUTE, target_object_id=str(match.pk))
        .order_by("-pk")
        .first()
    )
    opener_id: int | None = None
    if event is not None and event.actor_user_id is not None:
        opener_id = (
            Player.objects.filter(account_id=event.actor_user_id)
            .values_list("pk", flat=True)
            .first()
        )
    disputes = open_disputes_of(_confirmations(match), opener_id)
    return _DisputePeriod(disputes.open_disputes, disputes.opening_pk, event)


def dispute_opener_annotation() -> Case:
    """The id of the Player whose dispute began a match's current disputed
    period, to annotate on Matches: the Player of the actor of its latest
    ``match.dispute`` Audit Event, as ``_dispute_period`` finds it.

    Worked out only for a disputed match, in the list's own query. NULL
    for any other match, and when the event or its Player is unknown.
    """
    opener = (
        _match_events()
        .filter(
            action=AuditAction.MATCH_DISPUTE,
            target_object_id=Cast(OuterRef("pk"), CharField()),
        )
        .order_by("-pk")
        .values("actor_user__player")[:1]
    )
    return Case(
        When(status=MatchStatus.DISPUTED, then=Subquery(opener)),
        default=Value(None),
        output_field=BigIntegerField(),
    )


def withdraw_dispute(match: Match, *, actor: Actor) -> Match:
    """A participant withdraws their open dispute of ``match`` (#267).

    The withdrawal is a new ``withdraw`` row; the dispute row stays. The
    match stays disputed while another dispute of the current period is
    open, with no Audit Event and no signal. When the last open dispute is
    withdrawn, the match goes back to confirmed when it was confirmed as
    the period began (the ``match.dispute`` event's ``before``), else to
    pending, with one ``match.dispute_withdraw`` Audit Event. Back to
    confirmed sends ``match_confirmed``; back to pending sends nothing.

    A withdrawn dispute is still the player's one dispute: disputing again
    changes nothing. Only a participant may withdraw
    (``MatchActionDenied``). A voided match gets ``MatchStateError``
    first, also for a player who already withdrew. On a match that is not
    voided, a repeat withdrawal changes nothing; otherwise a participant
    with no open dispute in the current period, or a match that is not
    disputed, gets ``MatchStateError``. So does every withdrawal when the
    period's opening row is unknown (``_dispute_period``: rows written
    outside the services): the match stays disputed until a resolution or
    expiry.
    """
    _saved(match)
    player = participant_player(actor, match)
    if player is None:
        raise MatchActionDenied
    with transaction.atomic():
        locked = _lock(match)
        # A voided match is refused first, as ``dispute_match`` does, even
        # for a player who already withdrew.
        if locked.status == MatchStatus.VOIDED:
            raise MatchStateError
        if MatchConfirmation.objects.filter(
            match=locked, player=player, decision=ConfirmationDecision.WITHDRAW
        ).exists():
            return locked
        period = _dispute_period(locked)
        event = period.event
        if event is None or not can_withdraw_dispute(locked.status, player.pk, period):
            raise MatchStateError
        _record_decision(locked, player, ConfirmationDecision.WITHDRAW)
        if any(row.player_id != player.pk for row in period.open_disputes):
            return locked
        was_confirmed = (event.before or {}).get("status") == MatchStatus.CONFIRMED
        status = MatchStatus.CONFIRMED if was_confirmed else MatchStatus.PENDING
        day = day_before(linked(locked), changing=locked)
        before = _set_status(locked, status)
        record_event(
            action=AuditAction.MATCH_DISPUTE_WITHDRAW,
            target=locked,
            before=before,
            after=snapshot(locked, ["status"]),
            **audit_actor(actor),
        )
        if status == MatchStatus.CONFIRMED:
            match_confirmed.send(sender=Match, match=locked)
            send_day_changes(day, changed=locked)
        return locked


_DISPUTE_REASON_REQUIRED = "Give a reason for the dispute outcome."


class ReasonRequired(ValueError):
    """The Organizer settling a dispute gave no reason. Fixed text.

    A ``ValueError``, as the services raised before it had its own class.
    """

    def __init__(self) -> None:
        super().__init__(_DISPUTE_REASON_REQUIRED)


def resolve_dispute(
    match: Match,
    *,
    actor: Actor,
    outcome: str,
    reason: str,
    as_organizer: bool = False,
    notify: bool = True,
) -> Match:
    """Resolve a disputed match as confirmed or voided.

    Only for the match's Event's verified Organizer (``settles_dispute``:
    a member whose Player is not in the match's correction chain, or the
    approved application that submitted the match and still acts for that
    Organizer, ADR 0034), or, as voided only, the application that
    submitted a direct match, out of its trial
    (``settles_direct_dispute``, #558); anyone else, a moderator included, gets
    ``MatchActionDenied``. ``reason`` is required (``ReasonRequired``). Records one
    ``dispute.outcome`` Audit Event. A confirmed outcome sends
    ``match_confirmed``; a voided one sends ``match_voided``, and
    ``release`` for each match it no longer holds. The rule is checked
    again under the locks, in ``edit_match``'s order, so a change of
    authority that commits before the row lock refuses it with
    ``MatchActionDenied``. For a direct match the application's row is
    held there (``_hold_direct_change``), and a new trial gets
    ``MatchStateError``. Call it in its own transaction.

    With ``as_organizer=True`` (``void_match``'s Organizer path, #566)
    ``permissions.manages_event_matches`` must also hold, first and again
    under the locks. A voided outcome for an Account, on either path,
    sends the void notice after commit to each participant whose Account
    is active (#566); a partner application's sends none. With
    ``notify=False`` none is sent here: the void of a whole results upload
    tells each player once, when it finishes (#761).
    """
    _saved(match)

    def settles(target: Match) -> bool:
        # The app's own direct match: it takes its result back, and never
        # confirms one a player disputed (#558).
        return settles_dispute(actor, target) or (
            outcome == MatchStatus.VOIDED and settles_direct_dispute(actor, target)
        )

    if not settles(match) or (
        as_organizer and not manages_event_matches(actor, match=match)
    ):
        raise MatchActionDenied
    if outcome not in _RESOLUTIONS:
        raise ValueError("Resolve a dispute as confirmed or voided.")
    if not reason.strip():
        raise ReasonRequired
    event_id: int | None = (
        Match.objects.filter(pk=match.pk).values_list("event_id", flat=True).get()
    )
    with transaction.atomic():
        # The edit_match order: the acting Account, the Event row's share
        # lock, the lineup and row locks, then the Organizer row's share
        # lock, under which the rule is checked again. A membership or
        # grant removal, or an unverify, that committed after the first
        # check refuses it (#33 review).
        try:
            hold_submitting_account(actor)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        if event_id is not None:
            share_lock_event(event_id)
        locked = _lock(match)
        try:
            hold_organizer_trial(event_id)
            if event_id is None and locked.submitted_by_application_id is not None:
                # Only as voided (settles), which needs no Club's grant.
                _hold_direct_change(locked, under_club=False)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        if not settles(locked) or (
            as_organizer and not manages_event_matches(actor, match=locked)
        ):
            raise MatchActionDenied
        if locked.status != MatchStatus.DISPUTED:
            raise MatchStateError
        day = day_before([*linked(locked), *same_day_matches(locked)], changing=locked)
        before = _set_status(locked, MatchStatus(outcome))
        record_event(
            action=AuditAction.DISPUTE_OUTCOME,
            target=locked,
            before=before,
            after=snapshot(locked, ["status"]),
            reason=reason,
            **audit_actor(actor),
        )
        if locked.status == MatchStatus.CONFIRMED:
            match_confirmed.send(sender=Match, match=locked)
        else:
            match_voided.send(sender=Match, match=locked)
            if notify and not isinstance(actor, get_application_model()):
                # A member voided it: each active player is told after
                # commit (#566). A partner application's void is unchanged.
                schedule_void_notice(locked)
        send_day_changes(day, changed=locked)
        return locked


_REASON_REFUSED = "Only an organizer settling a dispute may give a reason."


class ReasonRefused(ValueError):
    """An actor that is not settling a dispute, as the Organizer or as a
    direct match's application (#558), gave a reason. Fixed text."""

    def __init__(self) -> None:
        super().__init__(_REASON_REFUSED)


def _check_reason(settles: bool, reason: str) -> None:
    """Refuse the reason of an actor who may not give one, with fixed text.

    Audit Events are append-only, so free text that could hold a name is
    stored only from the Event's verified Organizer settling a dispute
    (ADR 0034, ``settles``), from a direct match's application settling one
    (#558, also passed as ``settles``), from a member of it correcting or voiding
    its Event's match with ``as_organizer=True`` (#566, also passed as
    ``settles``), and from a moderator's bulk void.
    """
    if not settles and reason.strip():
        raise ReasonRefused


def _void(
    locked: Match,
    *,
    action: AuditAction,
    actor: Actor | None,
    reason: str,
    rule: str | None = None,
) -> None:
    """Void a locked match, audit it, and send its signals:
    ``match_voided`` always, and ``match_changed`` for what stops or starts
    counting. A player's report it was the last twin of wakes, and its
    players and those of what it holds now are told (``send_day_changes``).

    ``rule``, when given, names the expiry rule, the Organizer's own
    void (``ORGANIZER_VOID_RULE``), or the application's revocation
    (``REVOCATION_VOID_RULE``), in the Audit Event's ``after``.
    """
    was_counting = locked.is_counted()
    day = day_before([*linked(locked), *same_day_matches(locked)])
    before = _set_status(locked, MatchStatus.VOIDED)
    after = snapshot(locked, ["status"])
    if rule is not None:
        after["rule"] = rule
    record_event(
        action=action,
        target=locked,
        before=before,
        after=after,
        reason=reason,
        **audit_actor(actor),
    )
    match_voided.send(sender=Match, match=locked)
    if was_counting:
        match_changed.send(
            sender=Match,
            match=locked,
            change=MatchChange.VOID,
            earliest_date=locked.played_on,
        )
    send_day_changes(day)


def _in_direct_trial(actor: Actor) -> bool:
    """True when ``actor`` is an application in its direct submission trial
    (#558): it then changes none of its direct matches."""
    return isinstance(actor, get_application_model()) and in_direct_trial(actor)


def _hold_direct_change(locked: Match, *, under_club: bool) -> None:
    """Hold the submitting app's row and check that it may change ``locked``,
    its direct match (ADR 0128).

    ``under_club`` is True for a change that puts a result under the name
    of the Club the match names, a correction or a vouch: the Club must
    still grant the app (#556). A void passes False.

    Last in the lock order (``hold_direct_authority``). A suspension, a
    withdrawal, or a removed grant that committed meanwhile raises
    ``MatchPermissionDenied``, and an app in its trial ``MatchStateError``
    (#558).
    """
    application = locked.submitted_by_application
    assert application is not None  # noqa: S101 - for mypy: callers pass a direct match
    if hold_direct_authority(
        application, club_id=locked.club_id if under_club else None
    ):
        raise MatchStateError


def void_match(
    match: Match,
    *,
    actor: Actor,
    reason: str = "",
    as_organizer: bool = False,
    upload: bool = False,
) -> Match:
    """Void one match. Returns the stored match (#33).

    For an actor ``can_void_match`` allows: the approved application that
    submitted the match while the Event's verified Organizer owns or
    granted it, or a member of that Organizer whose Player is not in the
    match's correction chain. The application that submitted a direct
    match voids it while it has direct authority (ADR 0128), also after a
    Club it names removed its grant (#556). Anyone else,
    a moderator included, gets
    ``MatchActionDenied`` before anything about the match is read. An
    application in its trial voids none of its direct matches, whatever
    their status: ``MatchStateError``, before the reason rule (#558).

    A disputed match is settled through ``resolve_dispute`` with outcome
    voided (ADR 0034): ``settles_dispute``, or ``settles_direct_dispute``
    for a direct match's application (#558), and a required reason
    (``ReasonRequired``), one ``dispute.outcome`` Audit Event. An actor
    both refuse there (an Organizer in its trial, a trial
    match) gets ``MatchStateError``: the dispute ends by withdrawal or
    expiry.

    Any other match takes no reason (``ReasonRefused``, nothing written).
    A pending or confirmed match is voided with one ``match.void`` Audit
    Event, ``match_voided``, ``match_changed`` with ``change=void`` when it
    was counting, and ``release`` for each match it no longer holds. A voided match
    gets ``MatchStateError``, and so does one that became disputed after
    the status was read and before the lock, for an actor the check under
    the lock still allows (try again: it is then settled as above).

    Lock order, as ``edit_match``: the acting Account, the Event row's
    share lock, the lineup advisory lock, the match row, then the
    Organizer row's share lock (``hold_organizer_trial``), or a direct
    match's application row (``_hold_direct_change``), under which
    the rule is checked again, so an unverify, a grant removal, or a
    membership change that committed meanwhile refuses the void with
    ``MatchActionDenied``. Call it in its own transaction.

    With ``as_organizer=True`` (the Organizer's void operation, #566) the
    actor must pass ``permissions.manages_event_matches`` instead, first
    and again under the locks, after the Organizer row's share lock,
    where an Organizer found in its trial also refuses it
    (``MatchActionDenied``). A member may void a match they play in,
    except one with a dispute, open or settled (ADR 0034's conflict rule;
    #596): the rule reads the stored status and the audit log, so a
    dispute that commits before the lock, and is still open or was
    settled, refuses a member who plays with ``MatchActionDenied``. Two
    answers can come before that refusal: a blank reason's
    ``ReasonRequired``, and ``MatchStateError`` when the dispute is
    withdrawn again between the checks. A reason is then required for
    every status
    (``ReasonRequired``, after a voided match's ``MatchStateError``): a
    disputed match goes through ``resolve_dispute`` with outcome voided,
    any other gets one ``match.void`` Audit Event with the reason, whose
    ``after`` names the rule ``organizer_void``, the only void its players
    can dispute (#586, ADR 0131). Either
    way, each participant whose Account is active gets the void notice
    after commit (``notices.schedule_void_notice``).

    ``upload=True``, only with ``as_organizer=True`` (else ``ValueError``),
    is one match of the void of a whole results upload (#761,
    ``_void_as_organizer``). Every rule above holds, with one exception:
    the Organizer's trial, and a trial match, do not refuse a match that
    is pending under the locks. A confirmed or disputed one is refused
    (``MatchActionDenied``). It queues no notice: the run tells each
    player once, when it finishes.
    """
    if upload and not as_organizer:
        raise ValueError("Void a match of an upload as its Organizer.")
    _saved(match)
    if as_organizer:
        if not manages_event_matches(actor, match=match, pending_in_trial=upload):
            raise MatchActionDenied
    elif not can_void_match(actor, match):
        raise MatchActionDenied
    stored = (
        Match.objects.filter(pk=match.pk)
        .values("status", "event_id", "submitted_by_application_id")
        .get()
    )
    status = stored["status"]
    event_id: int | None = stored["event_id"]
    # A direct match (ADR 0128, #555): no Event, an application submitter.
    direct = event_id is None and stored["submitted_by_application_id"] is not None
    if status == MatchStatus.VOIDED:
        # A voided match never changes: its 409 comes before the reason
        # rule (checked again under the lock).
        raise MatchStateError
    if direct and _in_direct_trial(actor):
        # In its trial an app changes none of its direct matches, whatever
        # the status, before the reason rule (#558; again under the lock).
        raise MatchStateError
    if as_organizer and not reason.strip():
        raise ReasonRequired
    if status == MatchStatus.DISPUTED:
        if (
            as_organizer
            and organizer_change_refusal(actor, match=match, pending_in_trial=upload)
            == OrganizerChangeRefusal.DENIED
        ):
            # A dispute that committed since the first check refuses a
            # member who plays, as under the lock (#596). A trial is not
            # DENIED, so it stays the state error below.
            raise MatchActionDenied
        if not (settles_dispute(actor, match) or settles_direct_dispute(actor, match)):
            raise MatchStateError
        if not reason.strip():
            raise ReasonRequired
        # resolve_dispute sends the void notice for a member's void.
        return resolve_dispute(
            match,
            actor=actor,
            outcome=MatchStatus.VOIDED,
            reason=reason,
            as_organizer=as_organizer,
            notify=not upload,
        )
    _check_reason(as_organizer, reason)
    with transaction.atomic():
        try:
            hold_submitting_account(actor)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        if event_id is not None:
            share_lock_event(event_id)
        locked = _lock(match)
        try:
            trial = hold_organizer_trial(event_id)
            if direct:
                _hold_direct_change(locked, under_club=False)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        if as_organizer:
            # The Organizer's rule again under the Organizer row's share
            # lock (#566): a trial, unverify, or membership change that
            # committed since the first check refuses the void. For an
            # upload's void the rule alone reads the trial, with the
            # status, since a pending match may still be voided (#761).
            if (trial and not upload) or not manages_event_matches(
                actor, match=locked, pending_in_trial=upload
            ):
                raise MatchActionDenied
        elif not can_void_match(actor, locked):
            raise MatchActionDenied
        if locked.status not in (MatchStatus.PENDING, MatchStatus.CONFIRMED):
            raise MatchStateError
        _void(
            locked,
            action=AuditAction.MATCH_VOID,
            actor=actor,
            reason=reason if as_organizer else "",
            # Only this void may be disputed afterward (#586, ADR 0131).
            rule=ORGANIZER_VOID_RULE if as_organizer else None,
        )
        if as_organizer and not upload:
            schedule_void_notice(locked)
        return locked


def _open_void_disputes(locked: Match) -> list[VoidDispute]:
    """The open dispute rows of a voided match's void, oldest first, locked.

    Call it under the match's lineup and row locks: the rows always come
    last in the lock order (ADR 0131).
    """
    return list(
        VoidDispute.objects.select_for_update()
        .filter(match=locked, outcome="")
        .order_by("pk")
    )


def _close_void_disputes(
    rows: Iterable[VoidDispute],
    outcome: VoidDisputeOutcome,
    *,
    closed_at: datetime | None = None,
) -> None:
    """Close locked open rows with ``outcome``, at ``closed_at`` (now)."""
    VoidDispute.objects.filter(pk__in=[row.pk for row in rows], outcome="").update(
        outcome=outcome, closed_at=closed_at or timezone.now()
    )


_VOID_DISPUTE_OPEN = "open"


def _record_void_dispute(
    locked: Match,
    action: AuditAction,
    *,
    actor: Actor | None,
    outcome: VoidDisputeOutcome | None = None,
    corrected_by: Match | None = None,
    reason: str = "",
) -> None:
    """Write one void dispute Audit Event on the voided match.

    ``before`` and ``after`` hold only ``void_dispute``: ``open``, or how it
    ended. A settlement that made a match adds its OPEN Code.
    """
    after: dict[str, object] = {"void_dispute": outcome or _VOID_DISPUTE_OPEN}
    if corrected_by is not None:
        after["corrected_by"] = corrected_by.public_code
    record_event(
        action=action,
        target=locked,
        before=None if outcome is None else {"void_dispute": _VOID_DISPUTE_OPEN},
        after=after,
        reason=reason,
        **audit_actor(actor),
    )


def dispute_void(match: Match, *, actor: Actor) -> Match:
    """Record a player's dispute of the Organizer's void of ``match`` (#586).

    Only a participant may (``MatchActionDenied`` otherwise), and only of a
    void the Event's Organizer made itself that no match corrects
    (``organizer_voided_at``), until ``VOID_DISPUTE_WINDOW_DAYS`` days after
    it by UTC date. Anything else gets ``MatchStateError``, and so does
    every player once a dispute of the void was settled or expired: that
    answer is final. The match stays voided and no signal is sent. Several
    players may each dispute it. A player disputes a void once: a repeat,
    also after they withdrew, changes nothing. Each dispute writes one
    ``match.void_dispute`` Audit Event. It takes no reason, as
    ``dispute_match`` takes none. The dispute that opens a case queues the
    void dispute notices (``schedule_void_dispute_notices``) after commit.

    Who could settle it does not matter here: with nobody, the dispute
    ends by withdrawal or expiry (ADR 0131).
    """
    _saved(match)
    player = participant_player(actor, match)
    if player is None:
        raise MatchActionDenied
    with transaction.atomic():
        locked = _lock(match)
        voided_at = organizer_voided_at(locked)
        if voided_at is None:
            raise MatchStateError
        rows = list(VoidDispute.objects.filter(match=locked).order_by("pk"))
        if any(row.outcome not in ("", VoidDisputeOutcome.WITHDRAWN) for row in rows):
            raise MatchStateError
        if any(row.player_id == player.pk for row in rows):
            return locked
        if timezone.now().astimezone(UTC).date() > void_disputable_until(voided_at):
            raise MatchStateError
        VoidDispute.objects.create(match=locked, player=player)
        _record_void_dispute(locked, AuditAction.MATCH_VOID_DISPUTE, actor=actor)
        if all(row.outcome for row in rows):
            # It opens the case; a player who joins an open one tells nobody.
            schedule_void_dispute_notices(locked)
        return locked


def withdraw_void_dispute(match: Match, *, actor: Actor) -> Match:
    """A player withdraws their open dispute of the void of ``match`` (#586).

    It closes only their own row, with one ``match.void_dispute_withdraw``
    Audit Event. The void stands either way, so there is no signal and no
    notice. A repeat changes nothing. Only a participant may
    (``MatchActionDenied``); one with no open dispute gets
    ``MatchStateError``.
    """
    _saved(match)
    player = participant_player(actor, match)
    if player is None:
        raise MatchActionDenied
    with transaction.atomic():
        locked = _lock(match)
        row = (
            VoidDispute.objects.select_for_update()
            .filter(match=locked, player=player)
            .first()
        )
        if row is None:
            raise MatchStateError
        if row.outcome == VoidDisputeOutcome.WITHDRAWN:
            return locked
        if row.outcome:
            raise MatchStateError
        _close_void_disputes([row], VoidDisputeOutcome.WITHDRAWN)
        _record_void_dispute(
            locked,
            AuditAction.MATCH_VOID_DISPUTE_WITHDRAW,
            actor=actor,
            outcome=VoidDisputeOutcome.WITHDRAWN,
        )
        return locked


def _keep_deleted_players(draft: MatchDraft, locked: Match) -> None:
    """Apply Account deletion's rule to a correction (ADR 0048).

    The correction may keep the corrected Match's players when their
    Account is inactive, but adds no other inactive Account's Player
    (``MatchValidationError``, under the Players' share locks).
    """
    refuse_inactive_players(
        draft.keys_a,
        draft.keys_b,
        lock=True,
        allowed=set(
            MatchParticipant.objects.filter(match=locked).values_list(
                "player_id", flat=True
            )
        ),
    )


def _earliest_correction_date(stored: Match, played_on: date) -> date | None:
    """The oldest date a correction of ``stored`` may be played on (#594,
    ADR 0133), or None when it keeps the stored date, which is always
    allowed.

    A changed date must be one OPEN would have accepted when the match at
    the start of the correction chain was recorded, by the UTC day of its
    ``created_at``. So a wrong date can be fixed at any time, but no
    number of corrections carries a match back past the limit.
    ``corrects`` and ``created_at`` never change, so no lock is needed to
    read them.
    """
    if played_on == stored.played_on:
        return None
    corrects_id, recorded_at = stored.corrects_id, stored.created_at
    while corrects_id is not None:
        corrects_id, recorded_at = Match.objects.values_list(
            "corrects_id", "created_at"
        ).get(pk=corrects_id)
    return earliest_played_on(recorded_at.astimezone(UTC).date())


def _account_id(actor: Actor) -> int | None:
    """The acting Account's row id, None for an application."""
    return None if isinstance(actor, get_application_model()) else actor.pk


def _same_day(draft: MatchDraft, stored: Match) -> bool:
    """True when ``draft`` has ``stored``'s two teams, in either order, and
    its date."""
    teams = frozenset({frozenset(draft.keys_a), frozenset(draft.keys_b)})
    return (teams, draft.match.played_on) == stored_lineup(stored.pk)


def edit_match(
    match: Match,
    *,
    actor: Actor,
    reason: str = "",
    format: str,
    team_a: Sequence[Player],
    team_b: Sequence[Player],
    games: Sequence[tuple[int, int]],
    played_on: date,
    best_of: int | None = None,
    game_target: int | None = None,
    scoring_type: str | None = None,
    win_by: int | None = None,
    score_cap: int | None = None,
    played_at: datetime | None = None,
    played_at_utc_offset: int | None = None,
    location: str = "",
    event_label: str = "",
    bracket_label: str = "",
    sequence: int = 0,
    as_player: bool = False,
    as_organizer: bool = False,
) -> Match:
    """Void ``match`` and create its correction. Returns the new match.

    For an actor ``can_change_match`` allows that may also submit the
    correction (``can_create_match`` for the old match's Event and Club
    and the new players), checked before any validation; anyone else, a
    moderator included, gets ``MatchActionDenied``. Off the player path,
    only the Event's verified Organizer settling the dispute
    (``settles_dispute`` with the new players, ADR 0034) edits a disputed
    match, or the application that submitted a direct match, out of its
    trial (``settles_direct_dispute``, #558); anyone else gets
    ``MatchStateError``, as for a voided match. So does an application in
    its trial for any of its direct matches, before the reason rule and
    validation (#558). An application's correction of a direct match that
    names a Club needs that Club's grant, as a new match does (#556).
    On the player path (``as_player=True``, below) a participant also
    edits a disputed self-reported match.
    For a match with an Event, the write transaction first share-locks the
    Event row and checks the editor again (``hold_event``), so an
    organizer change made after the first check refuses the edit with
    ``MatchActionDenied`` before any lock or write. The correction keeps
    the old match's stored match type, never the Event's current kind.
    A correction with the same two teams (in either order) also keeps the
    old match's stored rating format; one that changes a team derives it
    again from the players' divisions (#318, ADR 0024).

    The correction keeps the old match's external id, Event, and Club,
    and links to it through ``corrects``. Off the player path it keeps the
    old match's submitter (ADR 0013) and is confirmed when the old one was
    confirmed or disputed, else pending. A correction of a trial match, or
    one made while the Event's Organizer is in its trial (read under its
    row's share lock), is a trial match and always pending (#371, ADR
    0064), even of a confirmed match. So is an application's correction of
    a disputed direct match, and one into a result that rests on its
    players (``repeats_unsettled``, #558). On the player path its submitter
    is the corrector's Account (the maintainer's decision on #267), and it
    is always pending, with the corrector's ``confirm`` row. It goes
    through validation, the model rules, and the duplicate checks
    (``MatchValidationError``, ``DuplicateMatchError``), and any error
    rolls everything back. It may keep the old match's date played
    whatever its age, or change it to one that was in time when the first
    match of the chain was recorded (``_earliest_correction_date``, #594,
    ADR 0133). One ``match.edit`` Audit Event on the old match
    records it (no separate ``match.void``).

    With ``as_player=True`` (the players' correction operation, #267) only
    the player rules apply: a participant of a self-reported match (no
    Event, no Club) corrects a pending or disputed one
    (``corrects_as_player``). The correction must have the same two teams,
    in either order, or the edit is refused with ``MatchActionDenied``
    before any validation. A confirmed or voided match gets
    ``MatchStateError`` (dispute it first). The correction is always
    pending, with the corrector's ``confirm`` row written in the same
    transaction, so it counts only once a player on the other team
    confirms it. The Audit Event's ``after`` then also names the
    correction's status (``correction_status``). Without ``as_player`` a
    participant gets ``MatchActionDenied``, as before.

    Only the settling Organizer, or the application settling its direct
    match's dispute, may give a ``reason``; anyone else giving
    one gets ``ReasonRefused``. Who settles
    must give one (``ReasonRequired``), and a match that is no longer disputed
    under the lock refuses it (``MatchStateError``).

    With ``as_organizer=True`` (the Organizer's correction operation,
    #566) the actor must pass ``permissions.manages_event_matches`` for
    the match and the new players: a member of the Event's verified
    Organizer out of its trial, within the change window, the match not a
    trial match, and, for a match with a dispute, open or settled, not
    playing in its correction chain or the new teams (ADR 0034's conflict
    rule; #596). The rule reads the stored status and the audit log, so a
    dispute that commits before the row lock refuses a member who plays.
    Anyone else gets ``MatchActionDenied``. The rule is
    checked first and again under the locks, after the Organizer row's
    share lock, where an Organizer found in its trial also refuses it. A
    pending, confirmed, or disputed match may be corrected, and a reason
    is required whatever the status (``ReasonRequired``). The correction
    is pending when the old match was pending, else confirmed.

    A member's correction as the Event's Organizer, with ``as_organizer``
    or settling a dispute, sends the void notice after commit to each
    player of the old match the correction drops whose Account is
    active; the correction's players get the recorded notice. A partner
    application's correction sends no void notice.
    ``as_organizer`` with ``as_player`` is a ``ValueError``.

    A correction with the same teams and date keeps what was decided about
    the other matches of that day (#712, ADR 0148, ``plan_correction``):
    one that held the old match holds the correction, and refuses one with
    its scores, and any other is another match, unless the correction has
    its scores now and the old match had not. After a change of teams or
    date, every match there is judged as a possible copy. The correction keeps the old match's
    ``match_number``, and, with the same teams and date, ``another_match``.

    Signals: ``match_corrected`` always (the old match and the correction);
    ``match_changed`` with ``change=edit`` for an old match that
    was counting (the earlier of the two dates), else ``match_confirmed``
    for a confirmed correction, and ``hold`` or ``release`` for each other
    match whose counting changed.
    """
    if as_player and as_organizer:
        raise ValueError("A correction is a player's or an organizer's, not both.")
    _saved(match)
    new_player_ids = [
        player.pk
        for player in (*team_a, *team_b)
        if isinstance(player, Player) and player.pk is not None
    ]
    # With as_player=True (the players' correction operation) only the
    # player rules apply (#267): never the Organizer paths.
    player_path = as_player
    if player_path:
        if not can_correct_as_player(actor, match):
            raise MatchActionDenied
    elif not can_change_match(actor, match):
        raise MatchActionDenied
    if as_organizer and not manages_event_matches(
        actor, match=match, new_player_ids=new_player_ids
    ):
        raise MatchActionDenied
    team_ids = [
        [p.pk for p in team if isinstance(p, Player) and p.pk is not None]
        for team in (team_a, team_b)
    ]
    corrector: Player | None = None
    if player_path:
        corrector = corrects_as_player(
            actor, match, team_a_ids=team_ids[0], team_b_ids=team_ids[1]
        )
        if corrector is None:
            raise MatchActionDenied
    stored = Match.objects.select_related(
        "submitted_by_user", "submitted_by_application", "event", "club"
    ).get(pk=match.pk)
    # A direct match (ADR 0128, #555): no Event, an application submitter.
    direct_application = (
        stored.submitted_by_application if stored.event_id is None else None
    )
    submission = MatchSubmission(
        event=stored.event,
        club=stored.club,
        player_ids=frozenset(new_player_ids),
    )

    def check_editor() -> None:
        # An edit creates a match, so the editor also needs the authority
        # to submit it, checked before any validation.
        if player_path:
            allowed = corrects_as_player(
                actor, match, team_a_ids=team_ids[0], team_b_ids=team_ids[1]
            ) is not None and can_create_match(actor, submission)
        else:
            allowed = can_change_match(actor, match) and can_create_match(
                actor, submission
            )
        if as_organizer:
            allowed = allowed and manages_event_matches(
                actor, match=match, new_player_ids=new_player_ids
            )
        if not allowed:
            raise MatchActionDenied

    check_editor()
    if stored.status == MatchStatus.VOIDED:
        # A voided match never changes: its 409 comes before the reason
        # rule and validation (checked again under the lock).
        raise MatchStateError
    if (
        direct_application is not None
        and not player_path
        and in_direct_trial(direct_application)
    ):
        # In its trial an app changes none of its direct matches, whatever
        # the status (#558). Its 409 comes before the reason rule and
        # validation, as for a voided match (again under the lock).
        raise MatchStateError
    # The Event's verified Organizer settling a dispute (ADR 0034), or the
    # app correcting its own disputed direct match (#558), gives a
    # reason. The status read here only decides whether a reason may be
    # given; it is checked again under the lock.
    # The Organizer's own correction (#566) takes a reason whatever the
    # status, from the actor manages_event_matches allowed above.
    settles = as_organizer or (
        not player_path
        and stored.status == MatchStatus.DISPUTED
        and (
            settles_dispute(actor, match, new_player_ids=new_player_ids)
            or settles_direct_dispute(actor, match)
        )
    )
    _check_reason(settles, reason)
    if settles and not reason.strip():
        raise ReasonRequired
    draft = draft_match(
        format=format,
        team_a=team_a,
        team_b=team_b,
        games=games,
        played_on=played_on,
        best_of=best_of,
        game_target=game_target,
        scoring_type=scoring_type,
        win_by=win_by,
        score_cap=score_cap,
        # A player's correction is submitted by the corrector (the
        # maintainer's decision on #267); every other edit keeps the old
        # match's submitter (ADR 0013).
        submitted_by_user=(
            corrector.account if corrector is not None else stored.submitted_by_user
        ),
        submitted_by_application=(
            None if corrector is not None else stored.submitted_by_application
        ),
        external_id=stored.external_id,
        event=stored.event,
        club=stored.club,
        played_at=played_at,
        played_at_utc_offset=played_at_utc_offset,
        location=location,
        event_label=event_label,
        bracket_label=bracket_label,
        sequence=sequence,
        # A match with no Event keeps its stored type (a direct match's
        # label, #555); hold_event copies it again under the lock.
        match_type=stored.match_type if stored.event_id is None else None,
        match_number=stored.match_number,
        earliest=_earliest_correction_date(stored, played_on),
    )
    with transaction.atomic():
        # The editing Account first, as record_match does (ADR 0048).
        try:
            hold_submitting_account(actor)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        # Holds the Event fixed until commit and checks the editor again.
        # The correction keeps the old match's type (the maintainer's
        # decision on #163).
        hold_event(draft, check_editor, keep_type_of=stored)
        lock_draft(draft, also=[stored_lineup_lock_key(stored)])
        locked = _lock_row(match)
        if locked.status == MatchStatus.VOIDED:
            raise MatchStateError
        _keep_deleted_players(draft, locked)
        # A correction made while the Organizer is in its trial, or of a
        # trial match, is a trial match (#371). Read under the Organizer's
        # share lock, after the Players' locks as Account deletion orders
        # them; an Organizer no longer verified refuses the edit.
        try:
            trial = hold_organizer_trial(stored.event_id) or stored.organizer_trial
            application_trial = stored.application_trial
            if direct_application is not None and not player_path:
                # The app's direct authority and its trial again under its
                # row's share lock, in the trial's slot (ADR 0128, #555,
                # #558): a suspension or withdrawal that committed meanwhile
                # refuses the edit, and so do a removed grant of the Club
                # the match names (#556) and a trial.
                _hold_direct_change(locked, under_club=True)
                # The correction of a disputed match waits for its players,
                # also when the match had counted: sending the same scores
                # again must not settle what a player disputed (#558). So
                # does a correction into a result that rests on its players.
                application_trial = (
                    application_trial
                    or locked.status == MatchStatus.DISPUTED
                    or repeats_unsettled(draft, direct_application)
                )
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        # The Organizer's rule again under the Organizer row's share lock
        # (#566): a trial, unverify, or membership change that committed
        # since the first check refuses the correction.
        if as_organizer and (
            trial
            or not manages_event_matches(
                actor, match=locked, new_player_ids=new_player_ids
            )
        ):
            raise MatchActionDenied
        # Same teams, same rating format, even after a division removal (#318).
        keep_rating_format(draft, locked)
        if player_path:
            # A player corrects only a pending or disputed match: a
            # confirmed one is disputed first.
            if locked.status == MatchStatus.CONFIRMED:
                raise MatchStateError
        # Only the settling Organizer edits a disputed match. A match no
        # longer disputed under the lock refuses the settling Organizer's
        # reason: a reason is taken only to settle a dispute. The
        # Organizer's own correction (#566) takes any status but voided.
        elif not as_organizer and (locked.status == MatchStatus.DISPUTED) != settles:
            raise MatchStateError
        old_status = MatchStatus(locked.status)
        was_counting = locked.is_counted()
        # Every live match of the old day and the new one, which the held
        # locks cover: the old match may have been a report's last twin, and
        # the new one may be its twin.
        day = day_before(
            {
                other.pk: other
                for other in (
                    *linked(locked),
                    *same_day_matches(locked),
                    *near_duplicates(draft),
                )
                if other.pk != locked.pk
            }.values()
        )
        new_status = (
            MatchStatus.PENDING
            if player_path
            or trial
            or application_trial
            or old_status == MatchStatus.PENDING
            else MatchStatus.CONFIRMED
        )
        check_external_id(draft, replaces=locked)
        # A correction with the same teams and date keeps what was decided
        # for the match it replaces (#712). Planned while that one is live,
        # so that a report it tells again still steps aside.
        same_day = _same_day(draft, locked)
        draft.match.another_match = same_day and stored.another_match
        plan = plan_correction(
            Claim(
                match=draft.match,
                keys_a=draft.keys_a,
                keys_b=draft.keys_b,
                acting=_account_id(actor),
                counts_at_once=new_status == MatchStatus.CONFIRMED,
                replaces=locked,
            ),
            same_day=same_day,
        )
        if plan.refused_by is not None:
            raise duplicate_error(plan.refused_by, actor)
        before = _set_status(locked, MatchStatus.VOIDED)
        corrected = insert_draft(
            draft,
            plan,
            status=new_status,
            corrects=locked,
            organizer_trial=trial,
            application_trial=application_trial,
        )
        if corrector is not None:
            # The corrector's own confirmation, as a submission is the
            # submitter's (#197). One team never confirms a self-reported
            # match, so the correction waits for the other team.
            _record_decision(corrected, corrector, ConfirmationDecision.CONFIRM)
        after: dict[str, object] = {
            **snapshot(locked, ["status"]),
            "corrected_by": corrected.public_code,
        }
        if player_path:
            # Records that a player's correction is created pending, even
            # of a disputed match (#267).
            after["correction_status"] = corrected.status
        record_event(
            action=AuditAction.MATCH_EDIT,
            target=locked,
            before=before,
            after=after,
            reason=reason,
            **audit_actor(actor),
        )
        match_corrected.send(sender=Match, match=locked, correction=corrected)
        if was_counting:
            match_changed.send(
                sender=Match,
                match=locked,
                change=MatchChange.EDIT,
                earliest_date=min(locked.played_on, corrected.played_on),
            )
        elif corrected.status == MatchStatus.CONFIRMED:
            match_confirmed.send(sender=Match, match=corrected, correction=True)
        send_day_changes(day, changed=corrected)
        if settles and not isinstance(actor, get_application_model()):
            # A member's correction as the Event's Organizer, its own or
            # one settling a dispute: the correction's own players get the
            # recorded notice from insert_draft, and a player it dropped
            # gets the void notice, so no one's match goes away untold
            # (#566). A partner application's correction is unchanged.
            dropped = set(
                MatchParticipant.objects.filter(match_id=locked.pk)
                .exclude(player_id__in=new_player_ids)
                .values_list("player_id", flat=True)
            )
            if dropped:
                schedule_void_notice(locked, player_ids=dropped)
        return corrected


def uphold_void(match: Match, *, actor: Actor, reason: str) -> Match:
    """A member settles the players' dispute of a void: the void stands
    (#586, ADR 0131). Returns the voided match, unchanged.

    For an actor ``settles_void_dispute`` allows (``MatchActionDenied``
    otherwise), with a reason (``ReasonRequired``), while a dispute of the
    void is open (``MatchStateError``). Every open dispute closes as
    upheld, with one ``match.void_dispute_outcome`` Audit Event, and its
    players get the void notice again after commit, which says so. No
    signal: nothing that counts changes. The lock order and the second check are
    ``resolve_dispute``'s, with the dispute rows last. Call it in its own
    transaction.
    """
    _saved(match)
    if not settles_void_dispute(actor, match):
        raise MatchActionDenied
    if not reason.strip():
        raise ReasonRequired
    event_id: int | None = (
        Match.objects.filter(pk=match.pk).values_list("event_id", flat=True).get()
    )
    with transaction.atomic():
        try:
            hold_submitting_account(actor)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        if event_id is not None:
            share_lock_event(event_id)
        locked = _lock(match)
        try:
            hold_organizer_trial(event_id)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        if not settles_void_dispute(actor, locked):
            raise MatchActionDenied
        rows = _open_void_disputes(locked)
        if not rows:
            raise MatchStateError
        _close_void_disputes(rows, VoidDisputeOutcome.UPHELD)
        _record_void_dispute(
            locked,
            AuditAction.MATCH_VOID_DISPUTE_OUTCOME,
            actor=actor,
            outcome=VoidDisputeOutcome.UPHELD,
            reason=reason,
        )
        schedule_void_notice(locked, player_ids={row.player_id for row in rows})
        return locked


def restore_voided_match(match: Match, *, actor: Actor, reason: str) -> Match:
    """A member settles the players' dispute of a void by restoring the
    match (#586, ADR 0131). Returns the new match.

    The ledger never un-voids a match, so this records a copy of it:
    teams, games, format, times, scoring, place, labels, Event, and Club.
    The old confirmations are not copied. See ``_settle_void_with_match``.
    The copy goes through today's validation
    (``MatchValidationError``): when that refuses it, the member settles
    with ``correct_voided_match``.
    """
    _saved(match)
    stored = Match.objects.get(pk=match.pk)
    teams: dict[str, list[Player]] = {Team.A: [], Team.B: []}
    for row in (
        MatchParticipant.objects.filter(match=stored)
        .select_related("player")
        .order_by("pk")
    ):
        teams[row.team].append(row.player)
    return _settle_void_with_match(
        match,
        actor=actor,
        reason=reason,
        outcome=VoidDisputeOutcome.RESTORED,
        team_a=teams[Team.A],
        team_b=teams[Team.B],
        format=stored.format,
        games=list(
            stored.games.order_by("game_number").values_list(
                "team_a_score", "team_b_score"
            )
        ),
        played_on=stored.played_on,
        best_of=stored.best_of,
        game_target=stored.game_target,
        scoring_type=stored.scoring_type,
        win_by=stored.win_by,
        score_cap=stored.score_cap,
        played_at=stored.played_at,
        played_at_utc_offset=stored.played_at_utc_offset,
        location=stored.location,
        event_label=stored.event_label,
        bracket_label=stored.bracket_label,
        sequence=stored.sequence,
    )


def correct_voided_match(
    match: Match,
    *,
    actor: Actor,
    reason: str,
    format: str,
    team_a: Sequence[Player],
    team_b: Sequence[Player],
    games: Sequence[tuple[int, int]],
    played_on: date,
    best_of: int | None = None,
    game_target: int | None = None,
    scoring_type: str | None = None,
    win_by: int | None = None,
    score_cap: int | None = None,
    played_at: datetime | None = None,
    played_at_utc_offset: int | None = None,
    location: str = "",
    event_label: str = "",
    bracket_label: str = "",
    sequence: int = 0,
) -> Match:
    """A member settles the players' dispute of a void with a corrected
    match (#586, ADR 0131). Returns the new match.

    Like ``restore_voided_match``, with the content given here in place of
    the voided match's. The new teams may differ, and a member among the
    new players is refused (``MatchActionDenied``). After commit, each
    player of the voided match the correction leaves out, whose Account is
    active, gets the void notice. See ``_settle_void_with_match``.
    """
    return _settle_void_with_match(
        match,
        actor=actor,
        reason=reason,
        outcome=VoidDisputeOutcome.CORRECTED,
        team_a=team_a,
        team_b=team_b,
        format=format,
        games=games,
        played_on=played_on,
        best_of=best_of,
        game_target=game_target,
        scoring_type=scoring_type,
        win_by=win_by,
        score_cap=score_cap,
        played_at=played_at,
        played_at_utc_offset=played_at_utc_offset,
        location=location,
        event_label=event_label,
        bracket_label=bracket_label,
        sequence=sequence,
    )


def _settle_void_with_match(
    match: Match,
    *,
    actor: Actor,
    reason: str,
    outcome: VoidDisputeOutcome,
    team_a: Sequence[Player],
    team_b: Sequence[Player],
    **content: Any,
) -> Match:
    """Record the match that replaces a wrongly voided one (#586, ADR 0131).

    ``edit_match`` refuses a voided match, and stays so: this path exists
    only to settle an open void dispute. The actor must pass
    ``settles_void_dispute`` with the new players and, as any new match
    needs, ``can_create_match`` (Club consent included), else
    ``MatchActionDenied``. With no open dispute it is ``MatchStateError``,
    then a blank reason is ``ReasonRequired``, all before validation and
    again under the locks.

    The voided match is not touched. The new one ``corrects`` it, is
    confirmed whatever the voided match's status was before the void (the
    settling rule is the one that lets a member confirm it alone), and has
    the settling member as its submitter. So it has no Submission Batch,
    and no external id: only an application's match has one, and the
    application's id stays on the voided match. It keeps the voided
    match's Event, Club, and match type, and, with the same teams, its
    rating format. Its date played follows ``edit_match``'s rule for a
    correction (``_earliest_correction_date``, #594), so a restore always
    keeps the stored date. It keeps the voided match's ``match_number``. With the same teams and date, a match of the
    same file is another match, and so is one that the voided match's
    sender says is (``plan_restore``, #712, ADR 0148). Any other with the
    same scores that is not voided refuses it (``DuplicateMatchError``) and
    leaves the dispute open, unless it is a player's report that steps
    aside; any other with other scores is flagged as ever.

    Every open dispute closes with ``outcome``, with one
    ``match.void_dispute_outcome`` Audit Event that names the new match,
    and no ``match.edit`` or ``match.confirm``. Signals: ``match_confirmed``
    for the new match, and hold for each match its flags hold. The lock
    order is ``edit_match``'s, with the dispute rows last; the unique
    ``corrects`` link is the database's own guard against two new matches.
    Call it in its own transaction.
    """
    _saved(match)
    new_player_ids = [
        player.pk
        for player in (*team_a, *team_b)
        if isinstance(player, Player) and player.pk is not None
    ]
    if not settles_void_dispute(actor, match, new_player_ids=new_player_ids):
        raise MatchActionDenied
    stored = Match.objects.select_related("event", "club").get(pk=match.pk)
    submission = MatchSubmission(
        event=stored.event,
        club=stored.club,
        player_ids=frozenset(new_player_ids),
    )

    def check_settler() -> None:
        if not (
            settles_void_dispute(actor, match, new_player_ids=new_player_ids)
            and can_create_match(actor, submission)
        ):
            raise MatchActionDenied

    check_settler()
    if not VoidDispute.objects.filter(match=stored, outcome="").exists():
        raise MatchStateError
    if not reason.strip():
        raise ReasonRequired
    draft = draft_match(
        team_a=team_a,
        team_b=team_b,
        # settles_void_dispute allows only an Account.
        submitted_by_user=cast("_User", actor),
        event=stored.event,
        club=stored.club,
        match_number=stored.match_number,
        earliest=_earliest_correction_date(stored, content["played_on"]),
        **content,
    )
    with transaction.atomic():
        try:
            hold_submitting_account(actor)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        hold_event(draft, check_settler, keep_type_of=stored)
        lock_draft(draft, also=[stored_lineup_lock_key(stored)])
        locked = _lock_row(match)
        _keep_deleted_players(draft, locked)
        try:
            hold_organizer_trial(stored.event_id)
        except MatchPermissionDenied:
            raise MatchActionDenied from None
        # Again under the Organizer row's share lock: a trial, unverify, or
        # membership change that committed meanwhile refuses it.
        if not settles_void_dispute(actor, locked, new_player_ids=new_player_ids):
            raise MatchActionDenied
        rows = _open_void_disputes(locked)
        if not rows:
            raise MatchStateError
        # Same teams, same rating format, even after a division removal (#318).
        keep_rating_format(draft, locked)
        day = day_before(near_duplicates(draft))
        plan = plan_restore(
            Claim(
                match=draft.match,
                keys_a=draft.keys_a,
                keys_b=draft.keys_b,
                acting=_account_id(actor),
                counts_at_once=True,
                replaces=locked,
            ),
            same_day=_same_day(draft, locked),
        )
        if plan.refused_by is not None:
            raise duplicate_error(plan.refused_by, actor)
        made = insert_draft(draft, plan, status=MatchStatus.CONFIRMED, corrects=locked)
        _close_void_disputes(rows, outcome)
        _record_void_dispute(
            locked,
            AuditAction.MATCH_VOID_DISPUTE_OUTCOME,
            actor=actor,
            outcome=outcome,
            corrected_by=made,
            reason=reason,
        )
        match_confirmed.send(sender=Match, match=made)
        send_day_changes(day, changed=made)
        dropped = set(
            MatchParticipant.objects.filter(match_id=locked.pk)
            .exclude(player_id__in=new_player_ids)
            .values_list("player_id", flat=True)
        )
        if dropped:
            # insert_draft tells the new match's players.
            schedule_void_notice(locked, player_ids=dropped)
        return made


def _resolve_flag_rows(
    flags: Sequence[MatchFlag],
    *,
    outcome: FlagResolution,
    reason: str,
    actor: Actor,
    rule: str | None = None,
    match: Match | None = None,
) -> None:
    """Resolve locked open flags as ``outcome``, one Audit Event each.

    Sets ``resolution`` and ``resolved_at`` (one time for all of them) and
    writes one ``match.flag_resolve`` Audit Event per flag, with
    ``reason``. ``rule``, when given, names why in the event's ``after``
    (``vouched`` for ``vouch_for_match``, ``sent_separately`` for
    ``settle_restated``, which also names its sender's own ``match``). The
    caller holds the locks and
    sends the count change signals.
    """
    now = timezone.now()
    for flag in flags:
        before = snapshot(flag, ["resolution", "resolved_at"])
        flag.resolution = outcome
        flag.resolved_at = now
        flag.save(update_fields=["resolution", "resolved_at"])
        after = snapshot(flag, ["resolution", "resolved_at"])
        if rule is not None:
            after["rule"] = rule
        if match is not None:
            after["match"] = match.public_code
        record_event(
            action=AuditAction.MATCH_FLAG_RESOLVE,
            target=flag,
            before=before,
            after=after,
            reason=reason,
            **audit_actor(actor),
        )


def settle_restated(error: DuplicateMatchError) -> None:
    """End the holds a refused submission answers (#712, ADR 0148).

    Two trusted senders sent the same set of matches, and one is held
    because OPEN could not tell whether the two senders meant one match.
    The refused submission says so: its sender sent the other one too
    (``repeats.restated_flags``, the rule and its limits). Each flag it
    settles is resolved as approved, with ``after.rule`` ``sent_separately``
    and ``after.match`` the sender's own match, and each match that counts
    again sends ``release``. The refused submission stays refused.

    Every path that submits a match calls it with the
    ``DuplicateMatchError`` it caught, after its own transaction rolled
    back, since a refusal writes nothing. It takes the lineup lock and reads
    everything again under it. An error with nothing to settle does
    nothing, and neither does a claim that names no sender: no hold ends on
    the word of nobody.
    """
    claim = error.restated
    if claim is None:
        return
    match = claim.match
    actor = match.submitted_by_application or match.submitted_by_user
    if actor is None:
        return
    with transaction.atomic():
        advisory_lock(claim_lineup_lock_key(claim))
        settled = restated_flags(claim)
        before_counts = counting(
            Match.objects.filter(
                Q(flags__in=[flag.pk for flag, _ in settled])
                | Q(duplicate_flags__in=[flag.pk for flag, _ in settled])
            )
            .distinct()
            .order_by("pk")
        )
        for flag, mine in settled:
            _resolve_flag_rows(
                [MatchFlag.objects.select_for_update().get(pk=flag.pk)],
                outcome=FlagResolution.APPROVED,
                reason="",
                actor=actor,
                rule=SENT_SEPARATELY_RULE,
                match=mine,
            )
        send_count_changes(before_counts)


def _open_holds_of(match: Match) -> QuerySet[MatchFlag]:
    """The open possible duplicate flags that link ``match`` to a match
    that is not voided: the flags a vouch for ``match`` covers.

    Wider than the flags that hold it now (``flags_holding``): a trusted
    match's side may vouch while the other match is a player's report that
    does not hold it yet (ADR 0148). Never the flag between a report and
    its twin (``twin_flag_q``): the two are one match told twice, so a
    vouch that they are two would count it twice.
    """
    return (
        MatchFlag.objects.filter(
            Q(match=match) | Q(duplicate_of=match),
            reason=FlagReason.POSSIBLE_DUPLICATE,
            resolved_at__isnull=True,
        )
        .exclude(
            Q(match=match, duplicate_of__status=MatchStatus.VOIDED)
            | Q(duplicate_of=match, match__status=MatchStatus.VOIDED)
        )
        .exclude(twin_flag_q("match", "duplicate_of"))
        .exclude(twin_flag_q("duplicate_of", "match"))
        .order_by("pk")
    )


def flags_holding(match: Match) -> QuerySet[MatchFlag]:
    """The open possible duplicate flags that keep ``match`` from counting
    now (``models.holding_flag_q``). Read only."""
    return _flags_on(match, holding_flag_q)


def flags_asking(match: Match) -> QuerySet[MatchFlag]:
    """Those of ``flags_holding`` whose hold ``match``'s side is told of and
    asked to vouch on (``models.asking_flag_q``). Read only."""
    return _flags_on(match, asking_flag_q)


def _flags_on(match: Match, rule: Callable[[str, str], Q]) -> QuerySet[MatchFlag]:
    return (
        open_duplicate_flags()
        .filter(
            Q(rule("match", "duplicate_of"), match=match)
            | Q(rule("duplicate_of", "match"), duplicate_of=match)
        )
        .order_by("pk")
    )


def _other_side(flag: MatchFlag, match_pk: int) -> int:
    other = flag.duplicate_of_id if flag.match_id == match_pk else flag.match_id
    assert other is not None  # noqa: S101 - for mypy: a possible duplicate flag names both
    return other


def _flag_vouched(flag: MatchFlag, match_pk: int) -> bool:
    """True when match ``match_pk`` of ``flag`` is vouched for at its level.

    Levels are decided per match, from the stored match: an Event match
    by any vouch row (only its Organizer's actors write one), a
    self-reported match, a trial match (#371), and a direct match, with
    or without a Club (ADR 0128, #555), by vouches from Accounts whose
    Players play on each team, and a legacy club-only match never. The
    vouch of the app that submitted a direct match is enough on its own
    (``direct_app_vouch_q``, #558).
    """
    links = (
        Match.objects.filter(pk=match_pk)
        .values("event_id", "club_id", "organizer_trial", "submitted_by_application_id")
        .get()
    )
    vouches = MatchVouch.objects.filter(flag=flag, match_id=match_pk)
    if links["event_id"] is not None and not links["organizer_trial"]:
        return vouches.exists()
    if (
        links["event_id"] is None
        and links["club_id"] is not None
        and links["submitted_by_application_id"] is None
    ):
        # A legacy club-only match: no level. A trial match with a Club
        # is vouched for by its players below.
        return False
    if vouches.filter(direct_app_vouch_q()).exists():
        return True
    teams = set(
        MatchParticipant.objects.filter(
            match_id=match_pk,
            player__account_id__in=vouches.filter(account__isnull=False).values(
                "account_id"
            ),
        ).values_list("team", flat=True)
    )
    return teams >= {Team.A, Team.B}


def vouch_for_match(match: Match, *, actor: Actor) -> Match:
    """``actor`` vouches that ``match`` is not a duplicate (ADR 0034, #270).

    For an actor ``vouch_level`` allows: an Event match is vouched for by
    its Event's verified Organizer (``settles_dispute``), a self-reported
    match and a trial match (#371) by its players, and a direct match by
    its players (#555) or by the application that submitted it, out of its
    trial (#558) and, when it names a Club, while that Club grants the
    application (#556). Anyone else gets ``MatchActionDenied`` first.
    Under the match's lineup and row locks, a direct match's application is
    checked again (``_hold_direct_change``: ``MatchActionDenied`` once its
    authority or the Club's grant ended, ``MatchStateError`` in a trial). A
    voided match, and a match with no open flag a vouch covers
    (``_open_holds_of``), raise ``MatchStateError``. So does one whose only
    such flag links a player's report and a trusted match with its scores:
    those are one match, and the report never counts (ADR 0148).

    The vouch covers every other open possible duplicate flag on the match
    whose other match is not voided, also one that does not hold it yet (a
    trusted match beside an unconfirmed report): for each one the
    actor has not vouched on yet, it writes one ``MatchVouch`` row and one
    ``match.vouch`` Audit Event. A flag opened later needs a new vouch. A
    flag is resolved as approved (``_resolve_flag_rows``, rule
    ``vouched``, no reason, the actor whose vouch completed it as its
    actor) once both its matches are vouched for at their own levels
    (``_flag_vouched``), and each match that counts again sends
    ``release``. Every open flag is checked on each vouch, a repeat
    included. A repeat vouch writes no vouch row and no ``match.vouch``
    event. A vouch takes no text: the audit log cannot be erased. A vouch
    row keeps counting after its voucher loses standing (a member removed,
    an Organizer unverified, an application unapproved, an Account
    deactivated), as a confirmation row does. Returns the locked match.
    """
    _saved(match)
    level = vouch_level(actor, match)
    if level is None:
        raise MatchActionDenied
    voucher: dict[str, object] = (
        {"application": actor}
        if isinstance(actor, get_application_model())
        else {"account": actor}
    )
    with transaction.atomic():
        # Flags link only matches with the same lineup and date, so the
        # match's lineup lock covers the other match of every flag.
        locked = _lock(match)
        if "application" in voucher and locked.event_id is None:
            # Before the flag rows, in the order every direct change takes
            # its locks (#558).
            try:
                _hold_direct_change(locked, under_club=True)
            except MatchPermissionDenied:
                raise MatchActionDenied from None
        if locked.status == MatchStatus.VOIDED:
            raise MatchStateError
        flags = list(_open_holds_of(locked).select_for_update(of=("self",)))
        if not flags:
            raise MatchStateError
        before_counts = counting([locked, *linked(locked)])
        completed: list[MatchFlag] = []
        for flag in flags:
            if not MatchVouch.objects.filter(
                flag=flag, match=locked, **voucher
            ).exists():
                row = MatchVouch.objects.create(flag=flag, match=locked, **voucher)
                record_event(
                    action=AuditAction.MATCH_VOUCH,
                    target=row,
                    after={
                        "flag": flag.pk,
                        "match": locked.public_code,
                        "level": str(level),
                    },
                    **audit_actor(actor),
                )
            # Checked for every open flag, also after a repeat vouch, so a
            # flag both sides already vouched for is always resolved.
            if _flag_vouched(flag, locked.pk) and _flag_vouched(
                flag, _other_side(flag, locked.pk)
            ):
                completed.append(flag)
        if completed:
            _resolve_flag_rows(
                completed,
                outcome=FlagResolution.APPROVED,
                reason="",
                actor=actor,
                rule=VOUCHED_RULE,
            )
        send_count_changes(before_counts)
        return locked


def vouched_at_own_level(match: Match, account: "_User") -> bool:
    """True when ``account``'s level has vouched for ``match`` on every
    open flag that holds it: ``matches_vouched_at_own_level`` for one
    match. Read only."""
    return match.pk in matches_vouched_at_own_level([match], account)


def matches_vouched_at_own_level(
    matches: Iterable[Match], account: "_User"
) -> set[int]:
    """The row ids of those of ``matches`` that ``account``'s level has
    vouched for on every open flag that holds them. Read only.

    For an Event match, any vouch on the flag for it (only its Organizer's
    actors write one). For a self-reported match, a trial match (#371), or
    a direct match (#555), a vouch from a player on ``account``'s own team,
    or the vouch of the app that submitted a direct match (#558).
    A match that no open flag holds is never in the set, and neither is a
    player's report that nobody is asked to vouch for
    (``models.asking_flag_q``). The number of
    queries does not depend on the number of matches (#621), and no match
    runs none.
    """
    pks = {match.pk for match in matches}
    if not pks:
        return set()
    # The flags ``flags_asking`` gives for each match. A flag can hold two
    # of the matches, and each needs its own vouch on it.
    holds: dict[int, set[int]] = {}
    for flag_pk, match_pk, other_pk, holds_match, holds_other in (
        open_duplicate_flags()
        .filter(Q(match__in=pks) | Q(duplicate_of__in=pks))
        .annotate(
            holds_match=ExpressionWrapper(
                asking_flag_q("match", "duplicate_of"), output_field=BooleanField()
            ),
            holds_other=ExpressionWrapper(
                asking_flag_q("duplicate_of", "match"), output_field=BooleanField()
            ),
        )
        .values_list("pk", "match_id", "duplicate_of_id", "holds_match", "holds_other")
    ):
        if match_pk in pks and holds_match:
            holds.setdefault(match_pk, set()).add(flag_pk)
        if other_pk in pks and holds_other:
            holds.setdefault(other_pk, set()).add(flag_pk)
    if not holds:
        return set()
    # Levels are decided from the stored match, as in ``_flag_vouched``.
    organizer_level = set(
        Match.objects.filter(
            pk__in=holds, event__isnull=False, organizer_trial=False
        ).values_list("pk", flat=True)
    )
    # The Accounts of each match's players, by team.
    teams: dict[int, dict[int, str]] = {}
    for match_pk, account_pk, team in MatchParticipant.objects.filter(
        match__in=holds
    ).values_list("match_id", "player__account_id", "team"):
        teams.setdefault(match_pk, {})[account_pk] = team
    vouched: dict[int, set[int]] = {}
    for flag_pk, match_pk, voucher_pk, by_app in (
        MatchVouch.objects.filter(
            flag__in=set().union(*holds.values()), match__in=holds
        )
        .annotate(
            by_app=ExpressionWrapper(
                direct_app_vouch_q(), output_field=BooleanField(null=True)
            )
        )
        .values_list("flag_id", "match_id", "account_id", "by_app")
    ):
        if match_pk not in organizer_level and not by_app:
            team_of = teams.get(match_pk, {})
            own_team = team_of.get(account.pk)
            # Any other application's vouch has no Account, so it is on
            # no team.
            if own_team is None or team_of.get(voucher_pk) != own_team:
                continue
        vouched.setdefault(match_pk, set()).add(flag_pk)
    return {
        match_pk
        for match_pk, flag_pks in holds.items()
        if flag_pks <= vouched.get(match_pk, set())
    }


def _held() -> Q:
    """True for a Match (``OuterRef("pk")``) that an open possible
    duplicate flag holds (``models.holding_flag_q``). Signal-only flags
    never hold one."""
    return holding_flags(open_duplicate_flags())


def held_condition() -> Q:
    """The hold rule in SQL, for a Match (``OuterRef("pk")``): it is not
    voided, and an open possible duplicate flag holds it
    (``models.holding_flag_q``).

    The same condition ``my_matches`` uses (a voided match is never held).
    ``vouchable_holds`` lists fewer: ``models.asking_flag_q``. The partner match reads (#32) annotate
    each match's ``held`` with it and filter on it, so a partner sees the
    rule ``counted()`` applies, never a copy of it.
    """
    return ~Q(status=MatchStatus.VOIDED) & _held()


def vouchable_holds(account: "_User") -> QuerySet[Match]:
    """The held matches ``account`` may vouch for. Read only.

    Matches that are not voided and that an open possible duplicate flag
    holds, that ``account`` may vouch for (``vouch_level``). A player's
    report is not listed while it is told again, or for a flag with a
    trusted match while it is not confirmed (``models.asking_flag_q``). An inactive Account may vouch for none. The rule is
    applied in SQL, so the cost does not grow with the held matches:
    self-reported, trial, and direct matches its Player plays in (the
    player level, #371, #555), and
    Event matches of verified Organizers it is a member of that its Player
    does not play in, while its Account has a method (the Organizer level,
    ADR 0043). Only an Event match with a
    correction chain (it corrects a match, or a match corrects it) is
    checked in Python with ``vouch_level``, since the conflict rule
    follows the chain. Such matches are rare, so the list still calls
    ``vouch_level`` once for each of them.
    """
    if not get_user_model().objects.filter(pk=account.pk, is_active=True).exists():
        return Match.objects.none()
    held = flagged_by(open_duplicate_flags(), asking_flag_q)
    plays = Exists(
        MatchParticipant.objects.filter(
            match=OuterRef("pk"), player__account_id=account.pk
        )
    )
    held_matches = Match.objects.exclude(status=MatchStatus.VOIDED).filter(held)
    # The player level: a self-reported match, a trial match (#371), and
    # a direct match, with or without a Club (#555).
    self_reported = held_matches.filter(plays).filter(
        Q(event__isnull=True, club__isnull=True)
        | Q(organizer_trial=True)
        | direct_match_q()
    )
    organizer = held_matches.filter(
        ~plays,
        # No Organizer level for a trial match, or while the Organizer is
        # in its trial (#371), as in can_confirm_as_organizer.
        Exists(
            OrganizerMember.objects.filter(
                not_held(),
                organizer_id=OuterRef("event__organizer_id"),
                organizer__verified_at__isnull=False,
                organizer__trial_ended_at__isnull=False,
                account_id=account.pk,
            ).filter(account_id__in=accounts_with_mfa())
        ),
        organizer_trial=False,
    )
    in_chain = Q(corrects__isnull=False) | Exists(
        Match.objects.filter(corrects_id=OuterRef("pk"))
    )
    chained = [
        candidate.pk
        for candidate in organizer.filter(in_chain).only("pk")
        if vouch_level(account, candidate) is not None
    ]
    return Match.objects.filter(
        Q(pk__in=self_reported.values("pk"))
        | Q(pk__in=organizer.exclude(in_chain).values("pk"))
        | Q(pk__in=chained)
    )


def _conflicted_chain_ids(account_pk: int) -> RawSQL:
    """SQL for the ids of every match in the correction chain of a match
    the Account's Players play in.

    A chain is the matches linked through ``corrects`` in either direction,
    the set ``permissions._correction_chain`` walks one match at a time.
    One recursive query starts from the Account's matches and follows
    ``corrects`` back and forward, so its cost does not grow with the rows
    a list filters.
    """
    match_table = connection.ops.quote_name(Match._meta.db_table)
    participant_table = connection.ops.quote_name(MatchParticipant._meta.db_table)
    player_table = connection.ops.quote_name(Player._meta.db_table)
    # The table names come from the models and the Account id is a query
    # parameter, so nothing from a request is put into the SQL text.
    sql = f"""
        WITH RECURSIVE chain(id) AS (
            SELECT mp.match_id
            FROM {participant_table} mp
            JOIN {player_table} p ON p.id = mp.player_id
            WHERE p.account_id = %s
            UNION
            SELECT CASE WHEN m.id = chain.id THEN m.corrects_id ELSE m.id END
            FROM {match_table} m
            JOIN chain
              ON (m.id = chain.id AND m.corrects_id IS NOT NULL)
              OR m.corrects_id = chain.id
        )
        SELECT id FROM chain
    """  # noqa: S608 - table names from the models, id is a parameter
    return RawSQL(sql, (account_pk,))  # noqa: S611 - table names from the models, id is a parameter


def organizer_disputes(account: "_User") -> QuerySet[Match]:
    """The disputed matches ``account`` may settle as an Organizer. Read only.

    Disputed matches of an Event run by a verified Organizer the Account
    is a member of, minus every match whose correction chain holds a
    match the Account's Player plays in: ``settles_dispute`` refuses such
    a member (ADR 0034, the maintainer's decision on #272). The rule runs
    in the database in one query, with no check per row.
    """
    return _organizer_settles(account.pk).filter(status=MatchStatus.DISPUTED)


def organizer_void_disputes(account: "_User") -> QuerySet[Match]:
    """The voided matches with an open dispute of the Organizer's void that
    ``account`` may settle (#586). Read only: ``organizer_disputes``'s rule
    (``settles_void_dispute``), in the database in one query."""
    return _organizer_settles(account.pk).filter(_open_void_dispute_q())


def my_void_disputes(player: Player) -> QuerySet[Match]:
    """The voided matches ``player`` played in with an open dispute of the
    Organizer's void, whichever of its players opened it (#586)."""
    return Match.objects.filter(_open_void_dispute_q(), participants__player=player)


def _open_void_dispute_q() -> Q:
    return Q(
        Exists(VoidDispute.objects.filter(match=OuterRef("pk"), outcome="")),
        status=MatchStatus.VOIDED,
    )


def void_dispute_annotations(
    viewer: "_User | None",
) -> dict[str, Case]:
    """What a response needs to show a void dispute (#586), to annotate on
    Matches: ``organizer_voided_at``, when the Event's Organizer voided the
    match itself (NULL for any other match), and ``viewer_settles_void``,
    whether ``viewer`` passes ``settles_void_dispute``'s rule for it.

    Both are worked out only for a voided match, in the list's own query.
    """
    voided_at = (
        organizer_void_events()
        .filter(target_object_id=Cast(OuterRef("pk"), CharField()))
        .order_by("pk")
        .values("created_at")[:1]
    )
    settles: Exists | Value = Value(False)
    if viewer is not None and viewer.pk is not None:
        settles = Exists(_organizer_settles(viewer.pk).filter(pk=OuterRef("pk")))
    return {
        "organizer_voided_at": Case(
            When(status=MatchStatus.VOIDED, then=Subquery(voided_at)),
            default=Value(None),
            output_field=DateTimeField(),
        ),
        "viewer_settles_void": Case(
            When(status=MatchStatus.VOIDED, then=settles),
            default=Value(False),
            output_field=BooleanField(),
        ),
    }


def _organizer_settles(account_pk: int) -> QuerySet[Match]:
    """The Event matches the Account passes the Organizer part of
    ``settles_dispute`` for, whatever their status."""
    return (
        Match.objects.filter(
            # The same member row: no New Member Hold in force (#232).
            not_held("event__organizer__members__"),
            event__organizer__verified_at__isnull=False,
            # No trial match, and no Organizer in its trial (#371), as in
            # settles_dispute.
            event__organizer__trial_ended_at__isnull=False,
            organizer_trial=False,
            event__organizer__members__account_id=account_pk,
            # Organizer authority needs MFA (ADR 0043), as in settles_dispute.
            event__organizer__members__account_id__in=accounts_with_mfa(),
        )
        .exclude(pk__in=_conflicted_chain_ids(account_pk))
        .distinct()
    )


class MyMatchState(StrEnum):
    """A state of a match you played in, as you see it. A match can meet
    the conditions of more than one, such as a held confirmed match, but
    has one state: the first in this order whose conditions it meets:
    voided, disputed, needs-you, on-hold, waiting, confirmed."""

    # The values of list_my_matches' show filter (#338). This docstring is
    # published in the OpenAPI document, so it speaks to app developers.

    # Pending, or a confirmed self-reported match that is rated only once
    # each team has confirmed it (#647), and waiting for your team's
    # confirmation, or held as a possible duplicate that your team may
    # vouch for (no Event and no Club, or a trial match) and has not.
    NEEDS_YOU = "needs-you"
    # Pending, your team confirmed it, the other team has not.
    WAITING = "waiting"
    DISPUTED = "disputed"
    # Held from counting by a possible duplicate flag, at any level.
    ON_HOLD = "on-hold"
    CONFIRMED = "confirmed"
    VOIDED = "voided"


def _unvouched_by_team(player: Player | int) -> QuerySet[Match]:
    """The held matches ``player`` plays in and may vouch for as a player
    that ``player``'s team has not vouched for. Read only.

    The SQL form of ``not vouched_at_own_level(match, player.account)``
    for a match at the player level: a self-reported match (no Event, no
    Club), a trial match (#371), or a direct match (#555), not voided,
    with at least one open possible duplicate flag that asks its players to
    vouch (``models.asking_flag_q``) on which no
    Account whose Player is on ``player``'s team of that match, and no app
    for its own direct match (#558), has vouched for it. A legacy
    club-only match and any other Event match have no player level
    (``vouch_level``), so they are never listed.
    """
    viewer_team = MatchParticipant.objects.filter(
        match=OuterRef("pk"), player=player
    ).values("team")[:1]
    # A vouch for the outer Match on the flag (``OuterRef("pk")``) by an
    # Account whose Player is on the viewer's team of that Match. The
    # participation conditions are in one filter() call, so they apply to
    # the same row.
    team_vouch = MatchVouch.objects.filter(
        flag=OuterRef("pk"),
        match=OuterRef(OuterRef("pk")),
        account__player__match_participations__match=OuterRef(OuterRef("pk")),
        account__player__match_participations__team=OuterRef(OuterRef("viewer_team")),
    )
    app_vouch = MatchVouch.objects.filter(
        direct_app_vouch_q(),
        flag=OuterRef("pk"),
        match=OuterRef(OuterRef("pk")),
    )
    unvouched = open_duplicate_flags().filter(~Exists(team_vouch), ~Exists(app_vouch))
    return (
        Match.objects.filter(participants__player=player)
        .exclude(status=MatchStatus.VOIDED)
        .filter(
            Q(event__isnull=True, club__isnull=True)
            | Q(organizer_trial=True)
            | direct_match_q()
        )
        .annotate(viewer_team=Subquery(viewer_team))
        .filter(flagged_by(unvouched, asking_flag_q))
    )


def _state_filter(player: Player | int, state: MyMatchState) -> Q:
    """The condition for one ``MyMatchState`` on a Match ``player`` plays
    in. Each is a column test or a subquery, never a join, so a list that
    combines them keeps one row per Match."""
    awaiting = Q(pk__in=awaiting_confirmation(player).values("pk"))
    match state:
        case MyMatchState.NEEDS_YOU:
            return awaiting | Q(pk__in=_unvouched_by_team(player).values("pk"))
        case MyMatchState.WAITING:
            return Q(status=MatchStatus.PENDING) & ~awaiting
        case MyMatchState.DISPUTED:
            return Q(status=MatchStatus.DISPUTED)
        case MyMatchState.ON_HOLD:
            return held_condition()
        case MyMatchState.CONFIRMED:
            return Q(status=MatchStatus.CONFIRMED)
        case MyMatchState.VOIDED:
            return Q(status=MatchStatus.VOIDED)


def my_matches(
    player: Player,
    states: Collection[MyMatchState],
    *,
    match_format: MatchFormat | None = None,
) -> QuerySet[Match]:
    """The matches ``player`` played in whose ``viewer_state`` is one of
    ``states``, in ``match_format`` only when one is given. Read only.

    With no states, every match ``player`` played in, of any status: the
    same matches the player's own history shows. Each Match has one
    ``viewer_state`` (#445), so a state lists exactly the matches tagged
    with it, and all six together list every match once. The filter is
    the ``viewer_state`` expression itself, in SQL, so the two cannot
    drift and paging stays in the database. The only join is the one on
    participants, and a Player plays in a Match at most once (a database
    constraint), so each Match is listed once. Every state is a column
    test or a subquery, so the query count does not grow with the matches
    or flags. ``match_format`` (#639) is a test on the Match's own
    ``format`` column, so every doubles match is doubles, whatever its
    players. Unordered.
    """
    mine = Match.objects.filter(participants__player=player)
    if match_format is not None:
        mine = mine.filter(format=match_format)
    if not states:
        return mine
    # An alias, not an annotation: it is not selected, and its name stays
    # clear of the ``viewer_state`` annotation the API adds for output.
    return mine.alias(my_matches_state=viewer_state(player)).filter(
        my_matches_state__in=sorted({state.value for state in states})
    )


# The order ``viewer_state`` picks one state in when a match is in
# several (#423): the first that holds wins.
VIEWER_STATE_PRIORITY = (
    MyMatchState.VOIDED,
    MyMatchState.DISPUTED,
    MyMatchState.NEEDS_YOU,
    MyMatchState.ON_HOLD,
    MyMatchState.WAITING,
    MyMatchState.CONFIRMED,
)


def viewer_player_id(account: "_User | None") -> int | None:
    """The id of ``account``'s Player, or None with no Account or no
    Player. One query, so a list that annotates ``viewer_state`` with it
    reads it once, however many matches it lists.

    A plain id, not a subquery: the state conditions nest querysets that
    correlate on the outer Match, and a shared subquery there is
    relabeled into the wrong alias."""
    if account is None:
        return None
    player_id: int | None = (
        Player.objects.filter(account_id=account.pk)
        .values_list("pk", flat=True)
        .first()
    )
    return player_id


def viewer_state(player: Player | int | None) -> Case:
    """One ``MyMatchState`` for a Match (``pk``) from ``player``'s side,
    as an expression to annotate. Read only.

    The first state of ``VIEWER_STATE_PRIORITY`` whose ``_state_filter``
    condition holds. The ``show`` filter of ``my_matches`` filters on this
    expression (#445). NULL when ``player`` is None or did not play in
    the match. Every condition is a column test or a subquery, so the
    query count does not grow with the matches.
    """
    if player is None:
        return Case(default=Value(None), output_field=CharField())
    plays = Exists(MatchParticipant.objects.filter(match=OuterRef("pk"), player=player))
    return Case(
        When(~plays, then=Value(None)),
        *(
            When(_state_filter(player, state), then=Value(state.value))
            for state in VIEWER_STATE_PRIORITY
        ),
        default=Value(None),
        output_field=CharField(),
    )


def expire_unconfirmed_matches(now: datetime | None = None) -> int:
    """Void pending matches older than ``MATCH_CONFIRMATION_EXPIRY_DAYS``.

    The age counts from ``created_at``, when OPEN recorded the match.
    Each match is voided in its own transaction, with one ``match.expire``
    Audit Event and no actor, and sends ``release`` for each match it no
    longer holds. A match another transaction holds locked is skipped
    until the next run, and a match no longer pending is left alone, so
    running twice is safe. Returns how many matches were voided. A match
    that fails rolls back alone and is logged by id; the run goes on, then
    raises ``ExpiryFailed`` with how many failed. The task's soft time
    limit (``SoftTimeLimitExceeded``) is not a failed match: it stops the
    run at once, keeping the matches already expired.
    """
    days: int = settings.MATCH_CONFIRMATION_EXPIRY_DAYS
    cutoff = (now or timezone.now()) - timedelta(days=days)
    candidates = list(
        Match.objects.filter(status=MatchStatus.PENDING, created_at__lt=cutoff)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    expired, failed = _expire_each(candidates, lambda pk: _expire_one(pk, cutoff))
    if expired:
        logger.info("Expired %d unconfirmed matches.", expired)
    if failed:
        raise ExpiryFailed(len(failed))
    return expired


def _expire_each(
    pks: Iterable[int], expire_one: Callable[[int], bool]
) -> tuple[int, list[int]]:
    """Run ``expire_one`` on each match id. Returns (expired, failed ids).

    Each call runs its own transaction. A match that fails rolls back
    alone and is logged by id only; the others still expire. The task's
    soft time limit (``SoftTimeLimitExceeded``) is not a failed match: it
    stops the run at once, keeping the matches already expired.
    """
    expired = 0
    failed: list[int] = []
    for pk in pks:
        try:
            if expire_one(pk):
                expired += 1
        except SoftTimeLimitExceeded:
            # Out of time: stop cleanly. Matches already expired stay
            # committed, and the rest wait for the next run.
            raise
        except Exception:
            # Its transaction has rolled back. Log the id only: the error's
            # text could hold anything. The other matches still expire.
            failed.append(pk)
            logger.error("Could not expire match %s.", pk)
    return expired, failed


def _expire_one(pk: int, cutoff: datetime) -> bool:
    """Void one pending match in its own transaction. True if it was voided."""
    with transaction.atomic():
        # Never wait: a match whose lineup another transaction holds is
        # left for the next run.
        if not try_advisory_lock(stored_lineup_lock_key(Match(pk=pk))):
            return False
        locked = (
            Match.objects.select_for_update(skip_locked=True)
            .filter(pk=pk, status=MatchStatus.PENDING, created_at__lt=cutoff)
            .first()
        )
        if locked is None:
            return False
        _void(locked, action=AuditAction.MATCH_EXPIRE, actor=None, reason="")
        return True


def _match_events() -> QuerySet[AuditEvent]:
    return AuditEvent.objects.filter(
        target_content_type__app_label=Match._meta.app_label,
        target_content_type__model=Match._meta.model_name,
    )


def dispute_started_at(match: Match) -> datetime | None:
    """When the match's current disputed period began, or None.

    The period's open disputes come from ``_dispute_period``. When the
    first of them (by id) is the period's opening row, the start is the
    time of the match's latest ``match.dispute`` Audit Event, chosen by
    row order, not time: every change into disputed writes exactly one,
    and one match's status changes are serialized by its locks, so the
    highest id is the latest. When the opener withdrew and a later dispute
    is still open, the start is that row's time (the first open dispute
    by id). With no event or no open dispute, None. With no opening row
    (the event names no Account, or its Player has no dispute row: rows
    written outside the services), the start is the event's time, the
    later and safe start: a dispute row from an earlier settled period
    never expires the match early. Times are never compared to choose a
    row, so a host with a clock behind another cannot hide a dispute.
    """
    period = _dispute_period(match)
    if period.event is None or not period.open_disputes:
        return None
    started: datetime = period.event.created_at
    first = period.open_disputes[0]
    if period.opening_pk is None or first.pk == period.opening_pk:
        return started
    return first.created_at


def _expiry_cutoffs(now: datetime) -> tuple[datetime, datetime]:
    """What the daily expiry at ``now`` ends: disputes that began before the
    first time, and holds whose period began before the second."""
    return (
        now - timedelta(days=settings.MATCH_DISPUTE_EXPIRY_DAYS),
        now - timedelta(days=settings.MATCH_DUPLICATE_HOLD_DAYS),
    )


def _old_disputes(cutoff: datetime) -> QuerySet[Match]:
    """The disputed matches the dispute rule may void, in id order.

    A cheap superset: any ``match.dispute`` event, or any dispute row,
    before ``cutoff``. ``dispute_started_at`` returns either the latest
    event's time or an open dispute row's time, so both are covered. Check
    it for each match.
    """
    return (
        Match.objects.filter(status=MatchStatus.DISPUTED)
        .filter(
            Exists(
                _match_events().filter(
                    action=AuditAction.MATCH_DISPUTE,
                    target_object_id=Cast(OuterRef("pk"), output_field=CharField()),
                    created_at__lt=cutoff,
                )
            )
            | Exists(
                MatchConfirmation.objects.filter(
                    match=OuterRef("pk"),
                    decision=ConfirmationDecision.DISPUTE,
                    created_at__lt=cutoff,
                )
            )
        )
        .order_by("pk")
    )


def _dispute_ended(match: Match, cutoff: datetime) -> bool:
    """True when the open dispute of a disputed ``match`` began before
    ``cutoff``, so the dispute rule voids it."""
    started = dispute_started_at(match)
    return started is not None and started < cutoff


def expire_disputes_and_holds(now: datetime | None = None) -> int:
    """Void unsettled disputes and possible duplicate holds (ADR 0034).

    The dispute rule voids a disputed match whose first open dispute
    (``dispute_started_at``) is older than ``MATCH_DISPUTE_EXPIRY_DAYS``.
    The hold rule then voids the newer match of each open possible
    duplicate flag older than ``MATCH_DUPLICATE_HOLD_DAYS`` whose earlier
    match is confirmed and whose newer match is not voided. Which match is
    newer is decided by ``_hold_sides``: a correction keeps its
    original's place while its chain keeps the same teams and date, so the
    flag's ``match`` is usually the newer one, but not when it corrects a
    match with the same teams and date recorded before ``duplicate_of``.
    That ends the flag's hold on the earlier match, which counts again,
    and sends ``release``, unless another open flag still holds it. A hold
    against a pending or disputed earlier match never voids the newer one
    under this rule. A player's report and a trusted match with the same
    scores are one match, so there the report is voided, whichever came
    first, and only while the trusted one counts. When the period of a hold
    by a report began is ``hold_started_at``'s (#712). The flag stays open:
    no expiry resolves one, and a voided match holds nothing.

    Each match is voided in its own transaction, as
    ``expire_unconfirmed_matches`` does: lineup lock tried, never waited
    for, then the row lock with skip locked, then the rule checked again.
    One ``match.expire`` Audit Event, no actor, whose ``after`` names the
    rule. Running twice is safe.

    Last, it closes each open dispute of an Organizer's void (#586, ADR
    0131) whose oldest dispute still open is older than
    ``MATCH_DISPUTE_EXPIRY_DAYS``. That match is already voided and stays
    so: one ``match.void_dispute_expire`` Audit Event, no actor, no signal.

    Returns how many matches were voided and void disputes closed. A
    match that fails is logged by id and skipped; after every rule ran,
    the run raises ``ExpiryFailed`` with how many failed.
    """
    now = now or timezone.now()
    dispute_cutoff, hold_cutoff = _expiry_cutoffs(now)
    disputed = list(_old_disputes(dispute_cutoff).values_list("pk", flat=True))
    expired, failed = _expire_each(
        disputed, lambda pk: _expire_dispute(pk, dispute_cutoff)
    )
    # A match the dispute pass failed is not tried again, so it counts and
    # is logged once.
    held = [pk for pk in _expired_hold_targets(hold_cutoff) if pk not in failed]
    held_expired, held_failed = _expire_each(
        held, lambda pk: _expire_hold(pk, hold_cutoff)
    )
    expired += held_expired
    failed += held_failed
    void_disputed = list(
        VoidDispute.objects.filter(outcome="", created_at__lt=dispute_cutoff)
        .order_by("match_id")
        .values_list("match_id", flat=True)
        .distinct()
    )
    void_expired, void_failed = _expire_each(
        void_disputed, lambda pk: _expire_void_dispute(pk, dispute_cutoff, now)
    )
    failed += void_failed
    if expired or void_expired:
        logger.info(
            "Voided %d disputed or held matches and closed %d void disputes.",
            expired,
            void_expired,
        )
    if failed:
        raise ExpiryFailed(len(failed))
    return expired + void_expired


def overdue_matches(now: datetime) -> set[int]:
    """The ids of the matches ``expire_disputes_and_holds`` would void at
    ``now`` (#789). Read only: it takes no lock and writes nothing.

    It follows the job's order, with the job's own rules: the disputes
    first, then the hold rule's targets in id order, each checked again as
    the matches voided before it leave the others. So it is what a run
    would do if no match were locked elsewhere and none failed. Closing a
    dispute of an Organizer's void voids no match, so those are not in it.
    """
    dispute_cutoff, hold_cutoff = _expiry_cutoffs(now)
    voided = {
        match.pk
        for match in _old_disputes(dispute_cutoff)
        if _dispute_ended(match, dispute_cutoff)
    }
    holds = list(_open_holds(hold_cutoff))
    places: dict[int, int] = {}

    def target(flag: MatchFlag) -> int | None:
        if not voided.isdisjoint((flag.match_id, flag.duplicate_of_id)):
            return None
        return _hold_target(flag, places, hold_cutoff, voided)

    first = {target(flag) for flag in holds}
    for pk in sorted(pk for pk in first if pk is not None):
        if any(
            target(flag) == pk
            for flag in holds
            if pk in (flag.match_id, flag.duplicate_of_id)
        ):
            voided.add(pk)
    return voided


def _open_holds(cutoff: datetime) -> QuerySet[MatchFlag]:
    """Open possible duplicate flags older than ``cutoff``, neither side voided.

    The hold rule may end these; ``_hold_target`` decides which, if any.
    """
    return (
        MatchFlag.objects.filter(
            reason=FlagReason.POSSIBLE_DUPLICATE,
            resolved_at__isnull=True,
            created_at__lt=cutoff,
        )
        .exclude(
            Q(match__status=MatchStatus.VOIDED)
            | Q(duplicate_of__status=MatchStatus.VOIDED)
        )
        .select_related("match", "duplicate_of")
    )


def _place(pk: int, places: dict[int, int]) -> int:
    """The hold rule's place of match ``pk``: the id it ranks by.

    A correction keeps its original's place only while its chain keeps
    the same teams (in either order) and date (maintainer's decisions on
    #268), so it is the oldest match of ``same_day_chain``. An edit
    that moves a match onto another lineup or date gets no old place, so
    it cannot take an earlier place than a result already recorded there.
    Ids are given in the order matches are recorded, so a lower place is
    the earlier result. ``places`` caches answers for one run.
    """
    if pk not in places:
        places[pk] = same_day_chain(pk)[-1]
    return places[pk]


def _sides(flag: MatchFlag) -> tuple[Match, Match]:
    """The flag's match and the one it may repeat."""
    assert flag.duplicate_of is not None  # noqa: S101 - for mypy: matches_matchflag_duplicate_of_matches_reason
    return flag.match, flag.duplicate_of


def _place_against(
    match: Match, other: Match, places: dict[int, int], voided: Collection[int] = ()
) -> tuple[int, Match | None]:
    """The place of ``match`` when the hold rule ranks it against ``other``,
    and the player's report it took that place from, if any (#712).

    A trusted match that a report told first is the report's match, so it
    takes the place of the earliest confirmed report it tells again. Only
    when an open flag links that report and ``other``: with none, a player
    said that the two are two matches, and the report takes its own place
    back once the trusted match is voided. A report in ``voided`` counts as
    voided (``overdue_matches``).
    """
    place = _place(match.pk, places)
    if match.is_player_report:
        return place, None
    told = [
        flag.twins[0]
        for flag in open_duplicate_flags()
        .filter(
            Q(twin_flag_q("match", "duplicate_of"), duplicate_of=match)
            | Q(twin_flag_q("duplicate_of", "match"), match=match)
        )
        .select_related("match", "duplicate_of")
        if flag.twins is not None
    ]
    confirmed = [
        report
        for report in told
        if report.status == MatchStatus.CONFIRMED and report.pk not in voided
    ]
    if not confirmed:
        return place, None
    report = min(confirmed, key=lambda report: _place(report.pk, places))
    if (
        _place(report.pk, places) > place
        or not open_duplicate_flags()
        .filter(
            Q(match=report, duplicate_of=other) | Q(match=other, duplicate_of=report)
        )
        .exists()
    ):
        return place, None
    return _place(report.pk, places), report


def _hold_sides(
    flag: MatchFlag, places: dict[int, int], voided: Collection[int] = ()
) -> tuple[Match, Match, list[Match]]:
    """The flag's (earlier, newer) matches for the hold rule, and the
    reports whose place one of them took.

    Each side ranks by its place (``_place_against``): the first match of
    its own correction chain with the same teams and date, or that of a
    report it tells again. The lower place is the earlier match. The flag's
    ``duplicate_of`` was recorded before its ``match``, so without a
    correction or a report, and for equal places, ``duplicate_of`` is the
    earlier one. A correction of a match with the same teams and date
    recorded before ``duplicate_of``'s place is the earlier one, so the hold
    rule never voids it for having been corrected.
    """
    match, duplicate_of = _sides(flag)
    place, report = _place_against(match, duplicate_of, places, voided)
    other_place, other_report = _place_against(duplicate_of, match, places, voided)
    taken = [found for found in (report, other_report) if found is not None]
    if place < other_place:
        return match, duplicate_of, taken
    return duplicate_of, match, taken


def _became(match: Match, status: MatchStatus) -> datetime | None:
    """When ``match`` last got ``status``, from its Audit Events, chosen by
    row order as in ``dispute_started_at``. None when none says so (a row
    written outside the services)."""
    at: datetime | None = (
        _match_events()
        .filter(target_object_id=str(match.pk), after__status=status.value)
        .order_by("-pk")
        .values_list("created_at", flat=True)
        .first()
    )
    return at


def _voided_twins(report: Match) -> list[Match]:
    """The voided trusted matches that ``report`` was told again by."""
    if not report.fingerprint:
        return []
    return [
        twin
        for twin in linked(report)
        if twin.status == MatchStatus.VOIDED
        and not twin.is_player_report
        and twin.fingerprint == report.fingerprint
    ]


def hold_started_at(
    flag: MatchFlag,
    places: dict[int, int] | None = None,
    voided: Collection[int] = (),
) -> datetime | None:
    """When the hold period of an open flag began: when the flag was made.

    Later for a player's report that held nothing at first, since nobody
    was told of the hold then (#712, ADR 0148):

    - when the report's last twin was voided, for a report told again
      until then;
    - when the report was confirmed, for a flag with a trusted match;
    - when the report whose place a trusted match takes was confirmed
      (``_place_against``).

    None while that report is not confirmed, which expires on its own, and
    when nothing says when one of these was. Then the period never ends. The
    period of a flag between a report and its twin is the flag's.
    """
    made: datetime = flag.created_at
    if flag.twins is not None:
        return made
    woke = [
        _became(twin, MatchStatus.VOIDED)
        for side in _sides(flag)
        if side.is_player_report
        for twin in _voided_twins(side)
    ]
    earlier, newer, confirmed = _hold_sides(
        flag, {} if places is None else places, voided
    )
    if earlier.is_player_report != newer.is_player_report:
        report = earlier if earlier.is_player_report else newer
        if report.status != MatchStatus.CONFIRMED:
            return None
        confirmed.append(report)
    started = made
    for at in (
        *woke,
        *(_became(report, MatchStatus.CONFIRMED) for report in confirmed),
    ):
        if at is None:
            return None
        started = max(started, at)
    return started


def _counts_without(match: Match, voided: Collection[int]) -> bool:
    """Whether ``match`` counts once the matches in ``voided`` are voided too.

    ``Match.is_counted`` with that change, by ``MatchFlag.holds``, the same
    hold rule in Python (#760).
    """
    if not voided:
        return match.is_counted()

    def flags_on(pks: Collection[int]) -> list[MatchFlag]:
        return [
            flag
            for flag in open_duplicate_flags()
            .filter(Q(match__in=pks) | Q(duplicate_of__in=pks))
            .select_related("match", "duplicate_of")
            if flag.match_id not in voided and flag.duplicate_of_id not in voided
        ]

    others = [
        side
        for flag in flags_on([match.pk])
        for side in _sides(flag)
        if side.pk != match.pk
    ]
    told_again = {
        flag.twins[0].pk
        for flag in flags_on([other.pk for other in others])
        if flag.twins is not None
    }
    return match.status == MatchStatus.CONFIRMED and not any(
        MatchFlag.holds(match, other, told_again=told_again) for other in others
    )


def _hold_target(
    flag: MatchFlag,
    places: dict[int, int],
    cutoff: datetime,
    voided: Collection[int] = (),
) -> int | None:
    """The id of the match the hold rule voids for ``flag``, or None.

    A player's report is voided once its twin counts, whichever came first:
    the twin counts in its place (#712). While the twin does not count, the
    report waits, and so do its flags with other matches, which hold
    nothing as long as it has a twin. Otherwise:

    The newer match (``_hold_sides``), and only when the earlier one is
    confirmed (the maintainer's decision on #268 and #265): a hold
    against a pending or disputed earlier match never voids the newer
    one, or a player's own pending self-submission could void a verified
    Organizer's result. Nothing while the period (``hold_started_at``) began
    after ``cutoff``. ``flag`` comes from ``_open_holds``, so neither side
    is voided. ``voided`` are other matches to take as voided too, for a run
    that has not happened (``overdue_matches``). A report that one of them
    told again gives None either way: while it is told again, and once its
    period starts anew.
    """
    if flag.twins is not None:
        report, twin = flag.twins
        return report.pk if _counts_without(twin, voided) else None
    if any(side.is_player_report and side.is_told_again() for side in _sides(flag)):
        return None
    earlier, newer, _taken = _hold_sides(flag, places, voided)
    if earlier.status != MatchStatus.CONFIRMED:
        return None
    started = hold_started_at(flag, places, voided)
    if started is None or started >= cutoff:
        return None
    return newer.pk


def _expired_hold_targets(cutoff: datetime) -> list[int]:
    """Ids of the matches the hold rule voids now, in id order. Read only.

    Checked again for each match under its locks (``_expire_hold``).
    """
    places: dict[int, int] = {}
    targets = {
        target
        for flag in _open_holds(cutoff)
        if (target := _hold_target(flag, places, cutoff)) is not None
    }
    return sorted(targets)


def _lock_for_expiry(pk: int, status: Q) -> Match | None:
    """Try the match's lineup lock, then its row lock, never waiting.

    Returns None when either is held elsewhere or the match's status fails
    ``status``. Call inside a transaction.
    """
    if not try_advisory_lock(stored_lineup_lock_key(Match(pk=pk))):
        return None
    locked: Match | None = (
        Match.objects.select_for_update(skip_locked=True).filter(status, pk=pk).first()
    )
    return locked


def _expire_dispute(pk: int, cutoff: datetime) -> bool:
    """Void one match whose open dispute began before ``cutoff``."""
    with transaction.atomic():
        locked = _lock_for_expiry(pk, Q(status=MatchStatus.DISPUTED))
        if locked is None:
            return False
        if not _dispute_ended(locked, cutoff):
            return False
        _void(
            locked,
            action=AuditAction.MATCH_EXPIRE,
            actor=None,
            reason="",
            rule="dispute",
        )
        return True


def void_dispute_ends_on(opened_at: datetime) -> date:
    """The UTC day from which the expiry closes a void dispute whose oldest
    open dispute was made at ``opened_at`` (#586)."""
    days = settings.MATCH_DISPUTE_EXPIRY_DAYS
    return (opened_at.astimezone(UTC) + timedelta(days=days)).date()


def _expire_void_dispute(pk: int, cutoff: datetime, now: datetime) -> bool:
    """Close, at ``now``, one match's open void dispute that began before
    ``cutoff``.

    It begins with the oldest dispute still open. The match row is locked,
    never written.
    """
    with transaction.atomic():
        locked = _lock_for_expiry(pk, Q(status=MatchStatus.VOIDED))
        if locked is None:
            return False
        rows = _open_void_disputes(locked)
        if not rows or rows[0].created_at >= cutoff:
            return False
        _close_void_disputes(rows, VoidDisputeOutcome.EXPIRED, closed_at=now)
        _record_void_dispute(
            locked,
            AuditAction.MATCH_VOID_DISPUTE_EXPIRE,
            actor=None,
            outcome=VoidDisputeOutcome.EXPIRED,
        )
        return True


def _expire_hold(pk: int, cutoff: datetime) -> bool:
    """Void the newer match of a possible duplicate flag held past ``cutoff``.

    The match may be either side of the flag (``_hold_sides``). The lineup
    lock also covers the flag's other match (the same teams and date), so
    its status cannot change meanwhile.
    """
    with transaction.atomic():
        locked = _lock_for_expiry(pk, ~Q(status=MatchStatus.VOIDED))
        if locked is None:
            return False
        holds = _open_holds(cutoff).filter(Q(match=locked) | Q(duplicate_of=locked))
        places: dict[int, int] = {}
        if not any(_hold_target(flag, places, cutoff) == locked.pk for flag in holds):
            return False
        _void(
            locked,
            action=AuditAction.MATCH_EXPIRE,
            actor=None,
            reason="",
            rule="duplicate_hold",
        )
        return True


_BULK_REASON = "Give a reason for the bulk void."
_UNSAVED_BATCH = "Save the submission batch before voiding it."
_UNKNOWN_SUBMITTER = "The submitter must be a saved account or partner application."
REVOCATION_VOID_RULE = "application_revoked"


@dataclass(frozen=True)
class BulkVoidResult:
    """What a bulk void did, as counts of matches.

    ``voided``: voided by this run. ``skipped``: already voided, including
    one voided by someone else while the run went on. ``refused``: the
    actor may not void it as moderator (``moderates`` is False), which
    happens when the moderator's own Player is in the match's correction
    chain, or in that of a match an open flag links to it (#326). It also
    counts every remaining match when the actor stops being a moderator
    partway through a run (``_void_as_moderator`` checks again for each
    match).

    For a revocation's run (#559), ``skipped`` is every trial match the
    run reached and left as it was: already voided, confirmed (held or
    not), or disputed after it was confirmed. The run ends at the last
    match that was pending or disputed at the revocation, so later
    confirmed ones are not counted. ``refused`` is always 0.

    For an Organizer's run (#761), ``skipped`` is only already voided
    matches, and ``refused`` is what the rules of the Organizer's single
    void refuse the member (``_void_as_organizer``).
    """

    voided: int
    skipped: int
    refused: int


def submission_batch_matches(batch: SubmissionBatch) -> QuerySet[Match]:
    """Every match of ``batch``, by the batch link, in row order. Read only."""
    return Match.objects.filter(submission_batch_id=batch.pk).order_by("pk")


def submitter_matches(
    submitter: "_User | PartnerApplication", recorded_since: date
) -> QuerySet[Match]:
    """Every match ``submitter`` recorded on or after ``recorded_since``.

    ``submitter`` is an Account or a Partner Application. The date is
    the recording time (``created_at``) in UTC, not ``played_on``, which
    the submitter controls. In row order. Read only. Anything else raises
    ``ValueError`` (fixed text).
    """
    start = datetime.combine(recorded_since, time.min, tzinfo=UTC)
    matches = Match.objects.filter(created_at__gte=start).order_by("pk")
    if isinstance(submitter, get_user_model()):
        return matches.filter(submitted_by_user_id=submitter.pk)
    if isinstance(submitter, get_application_model()):
        return matches.filter(submitted_by_application_id=submitter.pk)
    raise ValueError(_UNKNOWN_SUBMITTER)


def _stored(instance: models.Model, model: type[models.Model]) -> bool:
    """True when ``instance`` was loaded or saved and its row still exists.

    An instance built in memory (``_state.adding``) is refused even with
    an existing row's pk: the audit log refuses it as a target, so the
    run would end with an error after voiding its matches. ``model`` is
    the concrete model, never ``type(instance)``, which a lazy
    ``request.user`` wrapper would hide.
    """
    if instance.pk is None or instance._state.adding:
        return False
    return model._default_manager.filter(pk=instance.pk).exists()


def _check_bulk(actor: Actor, reason: str) -> None:
    """Refuse anyone but a moderator first, then a blank reason."""
    if not is_moderator(actor):
        raise MatchActionDenied
    if not reason.strip():
        raise ValueError(_BULK_REASON)


def void_submission_batch(
    batch: SubmissionBatch, *, actor: Actor, reason: str
) -> BulkVoidResult:
    """A moderator voids every match of ``batch``, in the caller.

    ``start_submission_batch_void`` then ``run_bulk_void`` with no
    deadline: the same checks, and the whole run, at once. The match
    admin queues the run instead (``apps.matches.tasks.run_bulk_void``,
    #542, ADR 0125).
    """
    run = start_submission_batch_void(batch, actor=actor, reason=reason)
    result = run_bulk_void(run.pk)
    assert result is not None  # noqa: S101 - for mypy: no deadline, so the run finished
    return result


def void_submitter_matches(
    submitter: "_User | PartnerApplication",
    *,
    recorded_since: date,
    actor: Actor,
    reason: str,
) -> BulkVoidResult:
    """A moderator voids every match ``submitter`` recorded since a date,
    in the caller.

    ``start_submitter_void`` then ``run_bulk_void`` with no deadline.
    """
    run = start_submitter_void(
        submitter, recorded_since=recorded_since, actor=actor, reason=reason
    )
    result = run_bulk_void(run.pk)
    assert result is not None  # noqa: S101 - for mypy: no deadline, so the run finished
    return result


def start_submission_batch_void(
    batch: SubmissionBatch, *, actor: Actor, reason: str
) -> BulkVoidRun:
    """Check a moderator's void of every match of ``batch`` and create its
    run (``BulkVoidRun``), voiding nothing yet.

    Anyone but a moderator (``is_moderator``: an active Account with
    ``matches.moderate_match``) gets ``MatchActionDenied`` before anything
    is read or written. Then a blank ``reason``, and a batch that is
    unsaved, built in memory, or has no stored row, raise ``ValueError``
    (fixed text), before any match is read or voided. Next, in its own
    transaction, the batch's Results File, when it has one still pending
    (a CSV upload, #71), fails as ``voided`` under its row lock, keeping
    its row results (``apps.matches.results_files.fail_for_void``), so no
    run of that file records a row afterward. The matches are found by
    the batch link (``submission_batch_matches``), never by time, and the
    run's scope ends at the largest of their row ids now.
    ``run_bulk_void`` voids them.
    """
    # Imported here: results_files imports the services this module uses.
    from apps.matches.results_files import fail_for_void

    _check_bulk(actor, reason)
    if not _stored(batch, SubmissionBatch):
        raise ValueError(_UNSAVED_BATCH)
    failed = fail_for_void(batch.pk)
    return _create_run(
        submission_batch_matches(batch),
        actor=actor,
        reason=reason,
        notice_batch_ids=failed,
        scope=BulkVoidScope.BATCH,
        submission_batch=batch,
    )


def start_submitter_void(
    submitter: "_User | PartnerApplication",
    *,
    recorded_since: date,
    actor: Actor,
    reason: str,
) -> BulkVoidRun:
    """Check a moderator's void of every match ``submitter`` recorded since
    a date and create its run, voiding nothing yet.

    ``submitter`` is an Account or a Partner Application, and the scope
    is ``submitter_matches``: recorded (``created_at``, UTC) on or after
    ``recorded_since``. The same checks as ``start_submission_batch_void``,
    in the same order; a submitter that is unsaved, built in memory, or
    has no stored row, or one that is neither an Account nor a Partner
    Application, raises ``ValueError`` before any match is read or voided.
    Next, each pending Results File of the submitter (a CSV upload, #71)
    fails as ``voided`` in its own transaction, keeping its row results
    (``apps.matches.results_files.fail_for_submitter_void``), so no run of
    it records a row afterward.
    """
    # Imported here: results_files imports the services this module uses.
    from apps.matches.results_files import fail_for_submitter_void

    _check_bulk(actor, reason)
    account_model = get_user_model()
    application_model = get_application_model()
    if isinstance(submitter, account_model):
        stored = _stored(submitter, account_model)
    elif isinstance(submitter, application_model):
        stored = _stored(submitter, application_model)
    else:
        stored = False
    if not stored:
        raise ValueError(_UNKNOWN_SUBMITTER)
    if isinstance(submitter, account_model):
        failed = fail_for_submitter_void(user_id=submitter.pk)
        target: dict[str, object] = {"submitted_by_user_id": submitter.pk}
    else:
        failed = fail_for_submitter_void(application_id=submitter.pk)
        target = {"submitted_by_application_id": submitter.pk}
    return _create_run(
        submitter_matches(submitter, recorded_since),
        actor=actor,
        reason=reason,
        notice_batch_ids=failed,
        scope=BulkVoidScope.SUBMITTER,
        recorded_since=recorded_since,
        **target,
    )


def revocation_void_matches(application: "PartnerApplication") -> QuerySet[Match]:
    """``application``'s trial matches (#557) a revocation may void: the
    pending and the disputed ones, in row order. Those of an earlier trial
    are found too. Read only. ``_void_for_revocation`` decides for each
    disputed one whether it was pending when its dispute began."""
    return Match.objects.filter(
        submitted_by_application_id=application.pk,
        application_trial=True,
        status__in=(MatchStatus.PENDING, MatchStatus.DISPUTED),
    ).order_by("pk")


def start_revocation_void(
    application: "PartnerApplication", *, actor: Actor, reason: str
) -> BulkVoidRun | None:
    """Store the run that voids the trial matches of an application being
    revoked (#559, ADR 0128), voiding nothing yet. None, storing nothing,
    when no match is in scope. The run voids only the matches still
    waiting for confirmation (``_void_for_revocation``): a confirmed one on
    hold is left alone and counts if its hold ends.

    Only ``apps.partners.approval.revoke_application`` calls it, inside
    the revocation's transaction and with the application row held ``FOR
    UPDATE``. ``record_match``, ``edit_match``, and ``confirm_match`` hold
    that row ``FOR KEY SHARE`` until they commit, so every trial match the
    application will ever have is visible here, and the run's
    ``last_match_id`` covers them all. It locks no Match, no Player, and
    no lineup: those always come before the application row.

    It checks no permission: the approval service has checked that
    ``actor`` may review the application, which is not the match
    moderator's permission. The caller queues the run on commit
    (``apps.matches.tasks.queue_bulk_void``).
    """
    matches = revocation_void_matches(application)
    if not matches.exists():
        return None
    return _create_run(
        matches,
        actor=actor,
        reason=reason,
        notice_batch_ids=[],
        scope=BulkVoidScope.REVOCATION,
        submitted_by_application_id=application.pk,
    )


class BulkVoidRunning(MatchStateError):
    """An Organizer's void of this results file has not finished (#761), so
    another cannot start. Fixed text, with ``MatchStateError``'s code."""

    message = (
        "The matches of this results file are already being voided. "
        "Wait until that has finished."
    )


def start_results_file_void(
    results_file: ResultsFile, *, actor: "_User", reason: str
) -> BulkVoidRun:
    """Check a member's void of every match of one of its Organizer's
    results files (#761) and create its run, voiding nothing yet.

    ``actor`` must be allowed to manage the Events of the Organizer of the
    file's stored Event (``can_manage_events``), whoever uploaded the
    file: anyone else, a moderator included, gets ``MatchActionDenied``
    before anything else is checked. Then ``results_files.ChangeWindowClosed``
    past the change window, and ``ReasonRequired`` for a blank reason. The
    Organizer's trial does not refuse the run: ``void_match`` decides that
    for each match.

    In one transaction, under the Results File's row lock, so two requests
    cannot both start one: an unfinished run of this kind on the file's
    batch raises ``BulkVoidRunning``. A file still pending fails as
    ``voided`` (``results_files.fail_for_void``), so no later row of it is
    recorded, and the run is stored, its scope ending at the batch's
    largest match row id. A moderator's run on the same batch does not
    stop it: the two take turns (``apps.matches.tasks.bulk_void_lock_key``).

    The caller queues the run on commit
    (``apps.matches.tasks.queue_bulk_void``). ``run_bulk_void`` asks every
    rule again for each match, so this check grants nothing by itself.
    """
    # Imported here: results_files imports the services this module uses.
    from apps.matches.results_files import ChangeWindowClosed, fail_for_void

    with transaction.atomic():
        batch = SubmissionBatch.objects.select_related("event").get(
            pk=results_file.submission_batch_id
        )
        event = batch.event
        if event is None or not can_manage_events(actor, event.organizer_id):
            raise MatchActionDenied
        if change_window_closed(event.pk):
            raise ChangeWindowClosed
        if not reason.strip():
            raise ReasonRequired
        ResultsFile.objects.select_for_update().only("pk").get(pk=results_file.pk)
        if BulkVoidRun.objects.filter(
            scope=BulkVoidScope.ORGANIZER,
            submission_batch_id=batch.pk,
            finished_at__isnull=True,
        ).exists():
            raise BulkVoidRunning
        failed = fail_for_void(batch.pk)
        return _create_run(
            submission_batch_matches(batch),
            actor=actor,
            reason=reason,
            notice_batch_ids=failed,
            scope=BulkVoidScope.ORGANIZER,
            submission_batch=batch,
        )


def corrected_versions(batch_id: int, event_id: int) -> list[Match]:
    """The matches that took the place of the batch's voided ones and are
    not voided themselves (#761). Read only.

    A match that corrected one of the batch's, or restored a void its
    players disputed, belongs to no batch, so an upload's void never
    reaches it and it keeps counting. For each voided match of the batch
    this follows ``corrected_by`` to the newest version, and lists it when
    it is not voided and is in the Event, in the order of the file. One
    query for each level of corrections.
    """
    # The newest version found so far of each voided match, by its row id.
    tips: dict[int, Match] = {}
    # The match to look for a correction of: the voided match it began at.
    roots: dict[int, int] = {
        pk: pk
        for pk in Match.objects.filter(
            submission_batch_id=batch_id, status=MatchStatus.VOIDED
        )
        .order_by("sequence", "pk")
        .values_list("pk", flat=True)
    }
    order = list(roots)
    while roots:
        following: dict[int, int] = {}
        for newer in Match.objects.filter(corrects_id__in=list(roots)).only(
            "public_code", "status", "event_id", "corrects_id"
        ):
            assert newer.corrects_id is not None  # noqa: S101 - for mypy: the filter above
            root = roots[newer.corrects_id]
            tips[root] = newer
            following[newer.pk] = root
        roots = following
    return [
        tips[pk]
        for pk in order
        if pk in tips
        and tips[pk].status != MatchStatus.VOIDED
        and tips[pk].event_id == event_id
    ]


def _create_run(
    matches: QuerySet[Match],
    *,
    actor: Actor,
    reason: str,
    notice_batch_ids: list[int],
    **scope: object,
) -> BulkVoidRun:
    """Store a checked bulk void's run, its scope ending at the largest
    match row id in scope now (0 when there is none)."""
    last = matches.order_by("-pk").values_list("pk", flat=True).first()
    requested_by = getattr(actor, "pk", None)
    assert requested_by is not None  # noqa: S101 - for mypy: the caller checked it: a saved Account
    return BulkVoidRun.objects.create(
        requested_by_id=requested_by,
        reason=reason,
        last_match_id=last or 0,
        notice_batch_ids=notice_batch_ids,
        **scope,
    )


def bulk_void_run_matches(run: BulkVoidRun) -> QuerySet[Match]:
    """The matches in ``run``'s scope not yet done, in row order. Read only.

    The batch link or the submitter link, with ``recorded_since``, as
    ``submission_batch_matches`` and ``submitter_matches`` find them,
    after ``done_through_match_id`` and up to ``last_match_id``. For a
    revocation, every trial match of the application, whatever its status:
    a status can change during the run, so each match is decided under its
    own locks (``_void_for_revocation``).
    """
    if run.scope in (BulkVoidScope.BATCH, BulkVoidScope.ORGANIZER):
        matches = Match.objects.filter(submission_batch_id=run.submission_batch_id)
    elif run.scope == BulkVoidScope.REVOCATION:
        matches = Match.objects.filter(
            submitted_by_application_id=run.submitted_by_application_id,
            application_trial=True,
        )
    else:
        assert run.recorded_since is not None  # noqa: S101 - for mypy: matches_bulkvoidrun_scope_fits_target
        start = datetime.combine(run.recorded_since, time.min, tzinfo=UTC)
        matches = Match.objects.filter(created_at__gte=start)
        if run.submitted_by_user_id is not None:
            matches = matches.filter(submitted_by_user_id=run.submitted_by_user_id)
        else:
            matches = matches.filter(
                submitted_by_application_id=run.submitted_by_application_id
            )
    return matches.filter(
        pk__gt=run.done_through_match_id, pk__lte=run.last_match_id
    ).order_by("pk")


# How many matches a run reads at a time.
_RUN_PAGE = 500


def run_bulk_void(
    run_id: int, *, deadline: float | None = None
) -> BulkVoidResult | None:
    """Void the matches of the stored bulk void run ``run_id`` (#542).

    Returns the run's counts once it has finished (``finished_at`` set),
    at once and with nothing written when it had already finished, so a
    repeated or redelivered run changes nothing. Returns None when it
    stopped at ``deadline`` (a ``time.monotonic()`` value) with matches
    left: its progress is stored, and calling it again resumes there.
    Never call it inside an outer ``transaction.atomic()``, and never on
    the same run from two places at once (the task holds a lock).

    The requester must still be a moderator (``is_moderator``), checked
    before any match is read: otherwise no match is voided and every
    match left in scope that is not voided counts as refused. A
    revocation's run (#559) skips this check: its voids follow from the
    revocation, so they go on when the moderator who revoked the
    application loses that role. An Organizer's run (#761) skips it too:
    being a moderator gives its requester nothing, and each match is
    decided by the Organizer's own rules (``_void_as_organizer``), so a
    member who loses that authority partway has the rest refused.

    Otherwise each match goes through ``_void_one`` in its own
    transaction, with the run's progress. When none is left, the run
    finishes: under its row lock, one ``match.bulk_void`` Audit Event,
    recorded every run, names the target (the batch or the submitter, for
    a revocation the application), the scope, the date, and the three
    counts, with the moderator's reason, and ``finished_at`` is set.
    The recorded match notices of the batches whose Results Files the
    run failed are queued in the same transaction, on commit
    (``_notify_left_counting``), and so are the void notices of the matches
    an Organizer's run voided (``notices.schedule_bulk_void_notices``).
    """
    run = BulkVoidRun.objects.select_related("requested_by").get(pk=run_id)
    if run.finished_at is not None:
        return _run_result(run)
    actor = run.requested_by
    if run.scope not in (
        BulkVoidScope.REVOCATION,
        BulkVoidScope.ORGANIZER,
    ) and not is_moderator(actor):
        with transaction.atomic():
            run = BulkVoidRun.objects.select_for_update().get(pk=run_id)
            remaining = bulk_void_run_matches(run)
            run.refused += remaining.exclude(status=MatchStatus.VOIDED).count()
            run.skipped += remaining.filter(status=MatchStatus.VOIDED).count()
            run.done_through_match_id = run.last_match_id
            run.progressed_at = timezone.now()
            run.save(
                update_fields=[
                    "refused",
                    "skipped",
                    "done_through_match_id",
                    "progressed_at",
                ]
            )
        return _finish_run(run_id)
    while True:
        page = list(bulk_void_run_matches(run)[:_RUN_PAGE])
        if not page:
            return _finish_run(run_id)
        for match in page:
            if deadline is not None and monotonic() >= deadline:
                return None
            _void_one(run, match, actor=actor)


def _void_one(run: BulkVoidRun, match: Match, *, actor: Actor) -> None:
    """Void one match of ``run`` and store the run's progress, in one
    transaction.

    The run's row is locked first and its progress read again, so two
    parts of one run can never lose a count, and a match at or before the
    stored progress is left alone (another part already did it). A match
    already voided in the page counts as skipped without a call.
    Otherwise ``_void_as_moderator``, ``_void_for_revocation`` for a
    revocation's run, or ``_void_as_organizer`` for an Organizer's run,
    runs in a savepoint: ``MatchStateError`` (voided
    meanwhile, or left alone by the revocation) counts as skipped, and
    ``MatchActionDenied`` as refused, and either rolls back only that
    savepoint. The transaction holds this match's locks only, never
    another's. Any other error propagates and rolls back the match and
    its progress, so a rerun tries it again. A match an Organizer's run
    voided is added to ``notice_match_ids`` with the count, so its players
    are told exactly for what the run voided. ``run`` is updated in place.
    """
    with transaction.atomic():
        locked = BulkVoidRun.objects.select_for_update().get(pk=run.pk)
        if match.pk > locked.done_through_match_id:
            if match.status == MatchStatus.VOIDED:
                locked.skipped += 1
            else:
                match locked.scope:
                    case BulkVoidScope.REVOCATION:
                        void = _void_for_revocation
                    case BulkVoidScope.ORGANIZER:
                        void = _void_as_organizer
                    case _:
                        void = _void_as_moderator
                try:
                    void(match, actor=actor, reason=locked.reason)
                except MatchStateError:
                    locked.skipped += 1
                except MatchActionDenied:
                    locked.refused += 1
                else:
                    locked.voided += 1
                    if locked.scope == BulkVoidScope.ORGANIZER:
                        locked.notice_match_ids.append(match.pk)
            locked.done_through_match_id = match.pk
            locked.progressed_at = timezone.now()
            locked.save(
                update_fields=[
                    "voided",
                    "skipped",
                    "refused",
                    "done_through_match_id",
                    "progressed_at",
                    "notice_match_ids",
                ]
            )
    for field in ("voided", "skipped", "refused", "done_through_match_id"):
        setattr(run, field, getattr(locked, field))


def _finish_run(run_id: int) -> BulkVoidResult:
    """Finish a run once, under its row lock: its one ``match.bulk_void``
    event, ``finished_at``, and its notices, queued on commit."""
    with transaction.atomic():
        run = (
            BulkVoidRun.objects.select_for_update(of=("self",))
            .select_related(
                "requested_by",
                "submission_batch",
                "submitted_by_user",
                "submitted_by_application",
            )
            .get(pk=run_id)
        )
        if run.finished_at is not None:
            return _run_result(run)
        target = (
            run.submission_batch
            or run.submitted_by_user
            or run.submitted_by_application
        )
        assert target is not None  # noqa: S101 - for mypy: the scope constraint
        record_event(
            action=AuditAction.MATCH_BULK_VOID,
            target=target,
            after={
                "scope": run.scope,
                "recorded_since": (
                    run.recorded_since.isoformat()
                    if run.recorded_since is not None
                    else None
                ),
                "voided": run.voided,
                "skipped": run.skipped,
                "refused": run.refused,
            },
            reason=run.reason,
            **audit_actor(run.requested_by),
        )
        run.finished_at = timezone.now()
        run.save(update_fields=["finished_at"])
        # Queued on commit, so the notices go out exactly when the run's
        # finish does, and never for a finish that rolled back.
        _notify_left_counting([int(batch_id) for batch_id in run.notice_batch_ids])
        if run.notice_match_ids:
            # An Organizer's run (#761) tells each player once, here.
            schedule_bulk_void_notices(run.pk)
    return _run_result(run)


# A run whose last progress is older than this has stalled: no part of it
# is running (a part does a match at least every few seconds, and its hard
# time limit and lock are far shorter).
BULK_VOID_STALLED_AFTER = timedelta(minutes=15)


def stalled_bulk_void_runs() -> list[int]:
    """Mark and return the unfinished runs that stalled (#542).

    A run not finished whose ``progressed_at`` is older than
    ``BULK_VOID_STALLED_AFTER``: its part was killed, its retries ran out,
    or its next part was never queued. Each gets ``progressed_at`` set to
    now, so the next sweep leaves it alone for that long. The caller
    queues them again; a run that is in fact still going waits on its
    scope's lock.
    """
    now = timezone.now()
    with transaction.atomic():
        ids = list(
            BulkVoidRun.objects.select_for_update(skip_locked=True)
            .filter(
                finished_at__isnull=True,
                progressed_at__lt=now - BULK_VOID_STALLED_AFTER,
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        BulkVoidRun.objects.filter(pk__in=ids).update(progressed_at=now)
    return ids


def _run_result(run: BulkVoidRun) -> BulkVoidResult:
    return BulkVoidResult(voided=run.voided, skipped=run.skipped, refused=run.refused)


def _notify_left_counting(batch_ids: list[int]) -> None:
    """Send the recorded match notices of the batches whose Results Files
    this bulk void stopped (#208, ADR 0041).

    The file's own end sent none, since the void was about to void its
    matches. Some can stay: a match the moderator may not void (their own
    Player plays in it or in a match it holds), one recorded before a
    submitter void's date, or every match left when the void stops
    partway. The notices list only the matches still confirmed or
    disputed, so a batch the void emptied sends nothing.
    """
    for batch_id in batch_ids:
        schedule_batch_notices(batch_id)


def _void_as_moderator(match: Match, *, actor: Actor, reason: str) -> None:
    """Void one match of a bulk void, in its own transaction.

    The bulk void is one of a moderator's two match actions, with the
    bulk release of trial matches (#273, #371). A moderator
    who does not moderate ``match`` (``moderates``: their own Player is in
    its correction chain, or they are no longer a moderator) gets
    ``MatchActionDenied`` before anything is read. Under the match's
    lineup and row locks a voided match raises ``MatchStateError``. Then,
    under the same locks, voiding would end the holds the match's open
    flags place on the matches they link to it (``linked``), and may wake
    a report that holds another match of that day (#712). So a moderator
    who does not moderate one of those (#326) also gets
    ``MatchActionDenied``, and nothing is written. That holds even when the
    linked match is voided or another flag still holds it: the rule
    refuses more than it must, never less. Any other match is
    voided with one ``match.void`` Audit Event that holds the run's
    reason, and its signals.
    """
    if not moderates(actor, match):
        raise MatchActionDenied
    with transaction.atomic():
        locked = _lock(match)
        if locked.status == MatchStatus.VOIDED:
            raise MatchStateError
        others = [*linked(locked), *same_day_matches(locked)]
        if not all(moderates(actor, other) for other in others):
            raise MatchActionDenied
        _void(locked, action=AuditAction.MATCH_VOID, actor=actor, reason=reason)


# How often a match that changes between a void's checks is tried again.
_ORGANIZER_VOID_TRIES = 3


def _void_as_organizer(match: Match, *, actor: Actor, reason: str) -> None:
    """Void one match of a results file as its Organizer (#761).

    ``void_match`` with ``as_organizer=True`` and ``upload=True``, so every
    rule of the single void is checked for this match, again under its
    locks: ``MatchActionDenied`` when one refuses the member.

    ``MatchStateError`` leaves here only for a match that is voided
    already. Any other means its status changed between the checks and the
    lock (a dispute was opened or withdrawn), so it is tried again. A match
    that is still not decided after ``_ORGANIZER_VOID_TRIES`` tries is
    refused, never reported as voided. Each try takes its locks in its own
    savepoint and gives them back when it fails.
    """
    for _ in range(_ORGANIZER_VOID_TRIES):
        try:
            void_match(
                match, actor=actor, reason=reason, as_organizer=True, upload=True
            )
        except MatchStateError:
            if Match.objects.filter(pk=match.pk, status=MatchStatus.VOIDED).exists():
                raise
        else:
            return
    raise MatchActionDenied


def _void_for_revocation(match: Match, *, actor: Actor, reason: str) -> None:
    """Void one trial match of a revoked application, in its own
    transaction, when it still waits for confirmation (#559, ADR 0128).

    Decided under the match's lineup and row locks. A pending match is
    voided. A disputed one is voided only when it was pending as its
    current dispute began (the ``match.dispute`` event's ``before``),
    since withdrawing that dispute would make it pending again. Any other
    match raises ``MatchStateError`` and is left alone: a voided one, a
    confirmed one, held or not, and a disputed one that was confirmed,
    whose players may still withdraw the dispute. A confirmed one on hold
    counts if its hold ends, since players on both teams confirmed it or
    a moderator released it. A disputed match with no ``match.dispute``
    event (a row written outside the services) is left alone too: nothing
    returns it to counting.

    ``moderates`` is not asked, unlike ``_void_as_moderator``: the void
    follows from the revocation, with no exception, and no match it voids
    was confirmed. So the void can end a hold on another match, even one
    the revoking moderator plays in, which the bulk void refuses (#326).
    That is accepted: the other match counts only if it is confirmed on
    its own, the revocation is permanent and audited, and refusing would
    leave a bad application's match holding a real one. The void is one
    ``match.void``
    Audit Event with the run's reason and ``after.rule =
    "application_revoked"``. It tells no player, as a partner's own void
    does not (ADR 0126).
    """
    with transaction.atomic():
        locked = _lock(match)
        if locked.status == MatchStatus.DISPUTED:
            event = _dispute_period(locked).event
            status = None if event is None else (event.before or {}).get("status")
        else:
            status = locked.status
        if status != MatchStatus.PENDING:
            raise MatchStateError
        _void(
            locked,
            action=AuditAction.MATCH_VOID,
            actor=actor,
            reason=reason,
            rule=REVOCATION_VOID_RULE,
        )


_RELEASE_REASON = "Give a reason for the bulk release."
_UNSAVED_RELEASE_TARGET = (
    "Save the submission batch, organizer, or application before releasing."
)
# A trial match of either kind: its Organizer's (#371) or its direct
# application's (#557).
_TRIAL_MATCH = Q(organizer_trial=True) | Q(application_trial=True)
TRIAL_RELEASE_RULE = "trial_release"


@dataclass(frozen=True)
class BulkReleaseResult:
    """What a bulk release did, as counts of trial matches (#371, #557).

    ``released``: confirmed by this run. ``skipped``: no longer pending
    (confirmed, disputed, or voided), including one changed by someone
    else while the run went on. ``refused``: the actor may not release it
    (``_releases``), its Organizer is no longer verified (checked under
    the Organizer's share lock), its application has no direct authority
    (checked under the application's share lock, #557), the Club it names
    no longer grants the application (#556), or the actor
    stopped being a moderator partway through the run.
    """

    released: int
    skipped: int
    refused: int


def trial_batch_matches(batch: SubmissionBatch) -> QuerySet[Match]:
    """The trial matches of ``batch``, of either kind, by the batch link,
    in row order."""
    return Match.objects.filter(_TRIAL_MATCH, submission_batch_id=batch.pk).order_by(
        "pk"
    )


def trial_organizer_matches(
    organizer: "Organizer", recorded_since: date
) -> QuerySet[Match]:
    """The trial matches on ``organizer``'s Events recorded (``created_at``,
    UTC) on or after ``recorded_since``, in row order. Read only."""
    start = datetime.combine(recorded_since, time.min, tzinfo=UTC)
    return Match.objects.filter(
        event__organizer_id=organizer.pk,
        organizer_trial=True,
        created_at__gte=start,
    ).order_by("pk")


def trial_application_matches(
    application: "PartnerApplication", recorded_since: date
) -> QuerySet[Match]:
    """``application``'s direct trial matches (#557) recorded
    (``created_at``, UTC) on or after ``recorded_since``, in row order.
    Read only. Those of an earlier trial are found too, and so are the
    ones a release refuses (``_only_its_players_decide``, #558)."""
    start = datetime.combine(recorded_since, time.min, tzinfo=UTC)
    return Match.objects.filter(
        submitted_by_application_id=application.pk,
        application_trial=True,
        created_at__gte=start,
    ).order_by("pk")


def _check_release(actor: Actor, reason: str) -> None:
    """Refuse anyone but a moderator first, then a blank reason."""
    if not is_moderator(actor):
        raise MatchActionDenied
    if not reason.strip():
        raise ValueError(_RELEASE_REASON)


def release_submission_batch(
    batch: SubmissionBatch, *, actor: Actor, reason: str
) -> BulkReleaseResult:
    """A moderator confirms every pending trial match of ``batch`` (#371).

    Anyone but a moderator (``is_moderator``) gets ``MatchActionDenied``
    before anything is read or written. Then a blank ``reason``, and a
    batch that is unsaved, built in memory, or has no stored row, raise
    ``ValueError`` (fixed text) before any match is read. Only trial
    matches (``organizer_trial`` or ``application_trial``) are found, by
    the batch link. An application's trial match recorded after its trial
    counts as refused (``_only_its_players_decide``, #558). See
    ``_bulk_release`` for how each is released and what is recorded.
    """
    _check_release(actor, reason)
    if not _stored(batch, SubmissionBatch):
        raise ValueError(_UNSAVED_RELEASE_TARGET)
    return _bulk_release(
        trial_batch_matches(batch),
        actor=actor,
        reason=reason,
        target=batch,
        scope="batch",
        recorded_since=None,
    )


def release_organizer_matches(
    organizer: "Organizer",
    *,
    recorded_since: date,
    actor: Actor,
    reason: str,
) -> BulkReleaseResult:
    """A moderator confirms every pending trial match on ``organizer``'s
    Events recorded on or after ``recorded_since`` (``created_at``, UTC).

    The same checks as ``release_submission_batch``, in the same order;
    an Organizer with no stored row raises ``ValueError``.
    """
    from apps.clubs.models import Organizer

    _check_release(actor, reason)
    if not _stored(organizer, Organizer):
        raise ValueError(_UNSAVED_RELEASE_TARGET)
    return _bulk_release(
        trial_organizer_matches(organizer, recorded_since),
        actor=actor,
        reason=reason,
        target=organizer,
        scope="organizer",
        recorded_since=recorded_since,
    )


def release_application_matches(
    application: "PartnerApplication",
    *,
    recorded_since: date,
    actor: Actor,
    reason: str,
) -> BulkReleaseResult:
    """A moderator confirms every pending direct trial match ``application``
    recorded on or after ``recorded_since`` (``created_at``, UTC, #557).

    The same checks as ``release_submission_batch``, in the same order;
    an application with no stored row raises ``ValueError``. While the
    application has no direct authority, every match is refused, and so is
    one whose Club no longer grants the application (#556) or is taken down
    (#888). A correction
    or a repeat always is (``_only_its_players_decide``, #558).
    """
    from apps.partners.models import PartnerApplication

    _check_release(actor, reason)
    if not _stored(application, PartnerApplication):
        raise ValueError(_UNSAVED_RELEASE_TARGET)
    return _bulk_release(
        trial_application_matches(application, recorded_since),
        actor=actor,
        reason=reason,
        target=application,
        scope="application",
        recorded_since=recorded_since,
    )


def _hold_release(match: Match) -> Match:
    """Take a release's locks on ``match`` and return the locked Match.

    The lineup lock first. Then, for an Organizer's trial match, its
    Event's Organizer row ``FOR KEY SHARE`` (``hold_organizer_trial``, the
    order ``record_match`` takes them in) and the Match's row lock. For an
    application's (#557), the Match's row lock, then, for a match that
    names a Club, the Club row, then the application row and the Club's
    grant (``hold_direct_authority``, #556), always last. An Organizer that
    is no longer verified, an application with no direct authority, or one the
    match's Club no longer grants or whose Club is taken down (#888), raises
    ``MatchActionDenied``.
    """
    advisory_lock(stored_lineup_lock_key(match))
    stored = (
        Match.objects.filter(pk=match.pk)
        .select_related("submitted_by_application")
        .get()
    )
    try:
        if not stored.application_trial:
            hold_organizer_trial(stored.event_id)
            return _lock_row(match)
        locked = _lock_row(match)
        assert stored.submitted_by_application is not None  # noqa: S101 - for mypy: a check constraint
        hold_direct_authority(stored.submitted_by_application, club_id=stored.club_id)
    except MatchPermissionDenied:
        raise MatchActionDenied from None
    return locked


def _only_its_players_decide(match: Match) -> bool:
    """True for an application's trial match that was not recorded in its
    trial: a correction, or a repeat of a result that rests on its players
    (``match.trial_record`` with the rule ``REPEAT_RULE``, #558). A
    moderator settles no dispute (ADR 0034), so none releases one. Both
    facts are written with the match and never change, so they need no
    lock."""
    return (
        Match.objects.filter(pk=match.pk, application_trial=True)
        .filter(
            Q(corrects__isnull=False)
            | Exists(
                _match_events().filter(
                    target_object_id=Cast(OuterRef("pk"), CharField()),
                    action=AuditAction.MATCH_TRIAL_RECORD,
                    after__rule=REPEAT_RULE,
                )
            )
        )
        .exists()
    )


def _releases(actor: Actor, match: Match) -> bool:
    """True when ``actor`` may release ``match`` as moderator.

    ``moderates`` (a moderator with no Player in its correction chain),
    and none of these: a member of the match's Event's Organizer, the
    match's submitting Account, or, for a match a Partner Application
    submitted, the application's owning Account or a member of its owning
    Organizer. So no one releases their own Organizer's or their own
    submissions. And never an application's trial match that waits for its
    players only (``_only_its_players_decide``, #558). Read from the
    database by ids.
    """
    if not moderates(actor, match) or _only_its_players_decide(match):
        return False
    account_id = getattr(actor, "pk", None)
    stored = (
        Match.objects.filter(pk=match.pk)
        .values(
            "submitted_by_user_id",
            "submitted_by_application__user_id",
            "submitted_by_application__organizer_id",
            "event__organizer_id",
        )
        .get()
    )
    if account_id in (
        stored["submitted_by_user_id"],
        stored["submitted_by_application__user_id"],
    ):
        return False
    organizers = {
        stored["event__organizer_id"],
        stored["submitted_by_application__organizer_id"],
    } - {None}
    return not OrganizerMember.objects.filter(
        account_id=account_id, organizer_id__in=organizers
    ).exists()


def _release_as_moderator(match: Match, *, actor: Actor, reason: str) -> None:
    """Confirm one pending trial match of a bulk release, in its own
    transaction.

    A moderator who may not release it (``_releases``) gets
    ``MatchActionDenied`` before anything is read. Then the locks of
    ``_hold_release``. An Organizer that is no longer verified, or an
    application with no direct authority (#557) or no grant from the Club
    the match names (#556), refuses the release (``MatchActionDenied``,
    counted as refused), so the trial
    matches of neither ever count this way. A match
    that is not a pending trial match raises ``MatchStateError``.
    Otherwise it is confirmed with one ``match.confirm`` Audit Event (the
    moderator, the run's reason, and ``after.rule = "trial_release"``)
    and ``match_confirmed``, and, outside a Submission Batch, its players
    get the recorded match notice (ADR 0041): it counts without their
    confirmation. ``_bulk_release`` tells the players of the batched
    matches it released once, at the end of the run.
    """
    if not _releases(actor, match):
        raise MatchActionDenied
    with transaction.atomic():
        locked = _hold_release(match)
        if locked.status != MatchStatus.PENDING or not (
            locked.organizer_trial or locked.application_trial
        ):
            raise MatchStateError
        before = _set_status(locked, MatchStatus.CONFIRMED)
        after = snapshot(locked, ["status"])
        after["rule"] = TRIAL_RELEASE_RULE
        record_event(
            action=AuditAction.MATCH_CONFIRM,
            target=locked,
            before=before,
            after=after,
            reason=reason,
            **audit_actor(actor),
        )
        match_confirmed.send(sender=Match, match=locked)
        if locked.submission_batch_id is None:
            schedule_recorded_notice(locked)


def _bulk_release(
    matches: QuerySet[Match],
    *,
    actor: Actor,
    reason: str,
    target: "SubmissionBatch | Organizer | PartnerApplication",
    scope: str,
    recorded_since: date | None,
) -> BulkReleaseResult:
    """Release each match through ``_release_as_moderator``, then record
    the run.

    A match that is not pending in the list counts as skipped without a
    call. Each other match is released in its own transaction, so never
    call this inside an outer ``transaction.atomic()``. ``MatchStateError``
    counts as skipped, and ``MatchActionDenied`` as refused. Then one
    ``match.bulk_release`` Audit Event, recorded every run, names the
    target, the scope, the date, and the three counts, with the reason.
    Then the players of the batched matches this run released get one
    recorded match notice each, listing only those matches
    (``schedule_release_notices``, ADR 0041), also when the run stops on
    an error; a released match with no batch was told on its own.
    Nothing else in a batch is told again.
    """
    released = skipped = refused = 0
    batched: list[int] = []
    try:
        for match in list(matches):
            if match.status != MatchStatus.PENDING:
                skipped += 1
                continue
            try:
                _release_as_moderator(match, actor=actor, reason=reason)
            except MatchStateError:
                skipped += 1
            except MatchActionDenied:
                refused += 1
            else:
                released += 1
                if match.submission_batch_id is not None:
                    batched.append(match.pk)
        with transaction.atomic():
            record_event(
                action=AuditAction.MATCH_BULK_RELEASE,
                target=target,
                after={
                    "scope": scope,
                    "recorded_since": (
                        recorded_since.isoformat()
                        if recorded_since is not None
                        else None
                    ),
                    "released": released,
                    "skipped": skipped,
                    "refused": refused,
                },
                reason=reason,
                **audit_actor(actor),
            )
    finally:
        # Also when the run stops on an error: each release committed in
        # its own transaction, and a rerun skips it, so its players are
        # told now or never. The error still propagates.
        if batched:
            schedule_release_notices(batched)
    return BulkReleaseResult(released=released, skipped=skipped, refused=refused)
