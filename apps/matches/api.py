"""Match endpoints: first-party at /api/v1/matches/ (issue #31), and a
Partner Application's at /api/v1/partner/ (issue #32).

A signed-in player submits a match they played in. With no Event and no
Club it is a self-submission (decision F1): it is created pending, and
becomes confirmed once a player on each team confirms it. The submission
counts as the submitter's own confirmation (issue #197): ``create_match``
calls ``workflow.confirm_match`` for the submitter in the transaction that
records the match, so the other team's confirmation is the one it still
needs. One team alone never confirms a match. Score
confirmation is a security-sensitive area (CLAUDE.md, hard rule 8), so
every rule lives in the services these views call: ``record_match`` and
``apps.matches.workflow``. The views only translate requests.

Submission refuses an Account whose own Player is not on either team
before it looks up any code or validates anything, so a refused submitter
learns nothing about which codes exist. ``record_match`` checks again.

One match is at /api/v1/matches/{code}, for the players who played in it
only (``permissions.participant_player``, the rule confirm and dispute
use). Anyone else, an organizer of its Event included, gets the same 404
as an unknown or malformed code, so the response never reveals that the
match exists (ADR 0008).

Confirm, dispute, withdraw-dispute, and correction answer an actor the
workflow refuses (``MatchActionDenied``) with the same 404 as an unknown or malformed
code, so the response never reveals that the match exists (ADR 0008).
A participant whose change the match's status does not allow still gets
409.

A participant withdraws their own open dispute
(``withdraw_match_dispute``, ``workflow.withdraw_dispute``): once no
dispute is open, the match goes back to confirmed when it was confirmed
as the dispute began, else to pending. A participant of a pending or
disputed self-reported match (no Event, no Club, and the type
``self_reported``) corrects it with the same two teams (``correct_match``,
``workflow.edit_match`` with ``as_player=True``, #267): the old match is voided and the correction is
pending with the corrector's confirmation, submitted by the corrector.
Anyone who did not play in a self-reported match, a participant of a
match with an Event or of a direct match (no Event, sent by an app with
another type,
#555), and a correction with other teams get the unknown-code 404, checked before any
team code is read except for the team check itself.

The Event's verified Organizer settles a dispute on its match (ADR 0034):
``resolve_match_dispute`` resolves it as confirmed or voided, and
``correct_disputed_match`` voids it and records a confirmed correction,
each with a required reason (``workflow.resolve_dispute`` and
``workflow.edit_match``). Both refuse anyone ``permissions.settles_dispute``
refuses, a member whose Player plays in the match included, with the
unknown-code 404, before any team code is read. During the Organizer's
trial, and for a trial match afterwards, ``settles_dispute`` refuses the
Organizer too (#371, ADR 0064): such a dispute ends by withdrawal or
expiry. A moderator who is not a member is refused the same way:
moderators do not review single matches (#273, ADR 0034). The disputed matches of the signed-in Account's verified
Organizers' Events are at /api/v1/me/matches/organizer-disputes, and the
disputed matches the signed-in Account's Player played in are at
/api/v1/me/matches/disputes (#272).

A participant disputes the void their Event's Organizer made itself
(``dispute_match_void``) and withdraws that (``withdraw_void_dispute``,
#586, ADR 0131). A member ``permissions.settles_void_dispute`` allows
upholds the void or restores the match (``resolve_void_dispute``), or
records a corrected one (``correct_disputed_void``), with a required
reason; anyone else gets the unknown-code 404. The open ones are at
/api/v1/me/matches/void-disputes for the players and at
/api/v1/me/matches/organizer-void-disputes for those members.

The matches awaiting the signed-in player's confirmation are at
/api/v1/me/matches/awaiting-confirmation (``me_router``): pending matches,
and confirmed self-reported ones (#647), the player played in that nobody
on their team has confirmed yet (``workflow.awaiting_confirmation``). It
reads only the signed-in Account's own Player, so it never shows another
player's matches. An Account with no Player gets an empty page.

Every match the signed-in Account's Player played in is at
/api/v1/me/matches (``list_my_matches``, #338), filtered by any of the
repeated ``show`` values (``workflow.MyMatchState``): needs-you, waiting,
disputed, on-hold, confirmed, voided. Each value lists the matches whose
one ``viewer_state`` it is (#445), several values combine as "any of",
and each match is listed once (``workflow.my_matches``, in SQL, with no
check per row). One optional ``format`` (``MatchFormat``, #639) keeps only
singles or only doubles matches, on top of any ``show``. It reads only
the Account's own Player, so it shows nothing its own history does not.
Each of its items (``MyMatchOut``, #465, ADR 0101) carries
``rating_change``: the Player's own change to send (``apps.ratings.shown``, ADR
0170) from the stored update of that match in singles or overall doubles (#702, ADR 0166), read in one query
per page (``apps.ratings.match_changes``), and null when the match does not
count now or has no update. ``get_match`` (``GET /api/v1/matches/{code}``,
#500) returns ``MyMatchPageOut``: the same with ``rating_change_explanation``
(#501), one short text on why the match moved the viewer's rating
(``apps.ratings.explanations``).

Each service runs in its own transaction, never inside another one: their
advisory locks last until the outermost transaction ends. The one
exception is ``create_match``, which confirms the match it just recorded
in the same transaction. That is one ``record_match`` call per
transaction, and ``confirm_match`` takes the lineup lock ``record_match``
already holds, then the row lock of a match no other transaction can see
yet, so the lock order stays the same and nothing can wait on it.

A possible duplicate flag holds both its matches from counting until each
is vouched for at its own level (ADR 0034, #270). A player's report holds
no other sender's match while it is unconfirmed, and nobody vouches for
one that only repeats a match with the same scores (#712, ADR 0148).
``vouch_for_match`` (``workflow.vouch_for_match``) lets the Event's
verified Organizer vouch for an Event match (``permissions.settles_dispute``),
and one player of each team vouch for a self-reported match, a trial
match (#371), or a direct match (#555); the application that sent a direct
match vouches through ``vouch_for_partner_match`` below (#558); a
Club-only match with no Event, which is not direct, has no level. Anyone else gets the
unknown-code 404 before the match's status or flags are read. Once both
matches of a flag are vouched for, the flag is resolved and both count
again when confirmed. The held matches the signed-in Account may vouch
for are at /api/v1/me/matches/holds. Neither operation names the other
match of a flag: an Account may not know it (ADR 0011).

An Organizer's CSV results upload (#71) is on ``organizer_router``,
mounted at /api/v1/organizer/. A member of the Event's verified Organizer
whose Account has MFA (``permissions.can_manage_events``, ADR 0043)
uploads a file
(``create_results_file``), which ``apps.matches.results_files`` stores and
a worker processes, and reads its report (``get_results_file``).
``preview_results_file`` (#760) takes the same form and answers with the
report the upload would give, storing nothing. Anyone
else, and an unknown Event or file, gets the same 404. An upload more
than 30 days after the Event's end date gets the 409
``change_window_closed`` (``permissions.change_window_closed``, #585),
during the Organizer's trial too. Only the uploader reads a report.
``list_event_results_files`` (#762) lists the Event's files for every such
member, without their rows and without naming who uploaded them, and
needs no recent two-factor step. ``void_results_file`` (#761) starts the
void of every match of one file, for any such member, whoever uploaded it
(``workflow.start_results_file_void``): it needs a recent step, answers
202, and ``apps.matches.tasks.run_bulk_void`` does the work, each match
under the rules of ``void_event_match`` but one, that the trial does not
stop a pending match. ``get_results_file_void`` shows how far it is.

An Organizer's own match operations for its Event (#566) are on
``organizer_router`` too. ``list_event_matches`` lists every match of the
Event for a member ``can_manage_events`` allows, trial included, with
each match's Results File, filtered by status and by one of the Event's
Results Files, whose matches come in file order (#762). A code that is
not one of the Event's files gets one 422, only after the member check.
``create_event_match`` records a match through
``record_match`` for the Event, ``correct_event_match`` corrects one
through ``workflow.edit_match(as_organizer=True)``, and
``void_event_match`` voids one through ``workflow.void_match(as_organizer=
True)``, each with a required reason but the add. The three changes apply
``permissions.organizer_change_refusal``: a refused actor gets the
unknown-code 404, an Organizer in its trial or a trial match the 409
``organizer_trial``, and a change more than 30 days after the Event's end
date the 409 ``change_window_closed``. A member may add, correct, and
void a match they played in, except one with a dispute, open or settled,
which is the unknown-code 404 for a member who plays in it or whose
correction adds them (#596). The services check the rule again under the locks.
The add, the correction, and the void also need a recent two-factor step:
each calls ``config.auth.require_step_up`` right after
``request_account`` and before any lookup, as ``create_results_file``
does, so an old step gets the 403 ``reauthentication_required`` for every
well-formed code. The list does not.

A Partner Application's match operations are on ``partner_router``,
mounted at /api/v1/partner/ (#32), each with ``PartnerAuth`` and
``partner_throttle``. ``submit_partner_match`` (``matches:write``) takes
the open submission format and checks, in order: the body, the Event (an
unknown one is a 422 on ``body.event``), the application's authority for
it (``permissions.can_submit_for_event``, a 403 before any Player, Club,
or platform player ID is read), the players and Club
(``resolve_submission``), then ``record_submission`` in its own
transaction. With no Event (ADR 0128, #555) the Event step is skipped and
the authority is direct authority and, for a match that names a Club, that
Club's grant (#556, ``permissions.can_submit_direct``), the same 403 before
any lookup; the
match is recorded pending while the application is in its trial, and
confirmed after it (#557), unless it repeats a result that rests on its
players (#558). A new match answers 201, and a confirmed
pending self-reported match 200. ``get_partner_match`` and
``list_partner_matches`` (``matches:read``) read only the application's
own submissions whose Event's Organizer still owns it or grants it, and
its own matches with no Event, also after its direct authority ends
(``permissions.partner_readable``, through ``apps.matches.partner_reads``):
anything else is the unknown-code 404 or left out of the list.
``update_partner_match`` (PATCH) and ``void_partner_match`` (DELETE,
``matches:write``, #33) change only such a match, and only while that
Organizer is verified (``can_submit_for_event``), or for its own direct
match only while it has direct authority (``can_change_match``): anything
else is the same 404, checked before any body field is resolved. A correction goes
through ``workflow.edit_match`` (the old match is voided and a new one
references it) and a void through ``workflow.void_match``. A disputed
match needs a reason and the Organizer level (``settles_dispute``), or,
for a direct match, its application out of its trial
(``settles_direct_dispute``, #558), else 409; any other match takes none (422 on ``body.reason``). In its trial the application changes none
of its direct matches (409). ``vouch_for_partner_match`` (POST
/matches/{code}/vouch, ``matches:write``, #558) vouches for its own
direct match on a hold (``permissions.vouch_level``); a match with an
Event is the same 404, and a trial match 409.

``submit_partner_matches_bulk`` (``POST /api/v1/partner/matches/bulk``,
``matches:write``, #72, ADR 0091) takes 1 to 100 matches (a 422 on
``body.matches`` otherwise, before anything is read) and runs the
single endpoint's steps for each, in request order, through
``apps.matches.partner_submissions``: each item parsed on its own, each
match recorded in its own transaction, never all or nothing, with one
Submission Batch created with the first match that records and its
notices scheduled once. It answers 200 with ``succeeded`` and ``failed``;
each failure carries the single endpoint's error body
(``config.api_errors.error_body``) under ``body.matches.<index>``. Rating
work only runs after commit, through the ``match_confirmed`` receiver.
The checks and records in ``submit_partner_match`` go through the same
module (``submit_partner_submission``), so the two keep one order.

``check_partner_matches_bulk`` (``POST /api/v1/partner/matches/bulk/check``,
``matches:write``, #296, ADR 0092) takes the same body and answers 200
with ``passed`` and ``failed``: what the bulk endpoint would do with each
match now, with the same error bodies, writing nothing
(``partner_submissions.check_partner_bulk``, in a read-only transaction
that is always rolled back). A repeat of an earlier item that passed
fails without ``existing_code``. A pass is advisory.

No rule reads payment status: every player may submit and confirm every
match (hard rule 7).
"""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, cast

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q, QuerySet
from django.http import Http404, HttpRequest
from ninja import Field, File, Form, Query, Router, Schema, Status, UploadedFile
from ninja.errors import HttpError
from ninja.errors import ValidationError as NinjaValidationError
from ninja.pagination import paginate
from ninja.params import FormEx, P
from ninja.params.functions import Query as QueryParam

from apps.events.models import Event
from apps.matches import results_files, workflow
from apps.matches.models import (
    MATCH_LOCATION_MAX,
    BulkVoidRun,
    BulkVoidScope,
    GameTarget,
    Match,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    ResultsFile,
    WinBy,
)
from apps.matches.my_matches import (
    MyMatchOut,
    MyMatchPageOut,
    MyMatchPagination,
    my_match_page_out,
)
from apps.matches.pagination import (
    EventMatchPagination,
    HoldPagination,
    MatchHistoryPagination,
    ResultsFilePagination,
)
from apps.matches.partner_reads import (
    EXTERNAL_ID_FILTER_ID_LENGTH,
    PARTNER_EXTERNAL_ID_FILTER_MAX,
    REQUEST_LINE_MAX,
    ExternalIdFilter,
    PartnerMatchPagination,
    PartnerMatchStatus,
    check_external_id_count,
    filter_held,
    own_matches,
    partner_matches,
    partner_matches_out,
)
from apps.matches.partner_submissions import (
    check_partner_bulk,
    shared_resolver,
    submit_partner_bulk,
    submit_partner_submission,
)
from apps.matches.permissions import (
    MatchActionDenied,
    MatchPermissionDenied,
    OrganizerChangeRefusal,
    can_change_match,
    can_correct_as_player,
    can_manage_events,
    can_submit_for_event,
    corrects_as_player,
    in_direct_trial,
    organizer_change_refusal,
    participant_player,
    settles_direct_dispute,
    settles_dispute,
    settles_void_dispute,
)
from apps.matches.schemas import (
    DisputeCorrectionIn,
    DisputeResolutionIn,
    EventMatchOut,
    HoldOut,
    MatchCorrectionIn,
    MatchCreateIn,
    MatchOut,
    MatchSubmitIn,
    MatchVoidIn,
    ResultsFileOut,
    ResultsFileSummaryOut,
    ResultsFileVoidIn,
    ResultsFileVoidOut,
    ResultsPreviewOut,
    VoidDisputeResolutionIn,
    VoidResolution,
    match_out,
    results_file_out,
    results_file_void_out,
    results_preview_out,
    with_event_match_details,
    with_match_details,
    with_results_file_counts,
)
from apps.matches.services import MatchIssue, MatchValidationError, record_match
from apps.matches.start_time import offset_minutes
from apps.matches.submission_format import (
    MatchSubmissionIn,
    PartnerBulkCheckOut,
    PartnerBulkSubmissionIn,
    PartnerBulkSubmissionOut,
    PartnerMatchCorrectionIn,
    PartnerMatchVoidIn,
    SubmittedMatchOut,
    located,
    resolve_correction,
)
from apps.matches.tasks import queue_bulk_void
from apps.partners.auth import PartnerAuth, partner_application
from apps.partners.scopes import Scope
from apps.platform_links.services import platform_player_resolver
from apps.players.models import Player
from apps.public_ids.api import PublicCodePath, get_by_public_code
from apps.public_ids.codes import CodeType, normalize
from apps.ratings.explanations import own_match_change
from config.api_errors import ErrorResponse, model_validation_error
from config.auth import account_auth, require_step_up
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.request_counters import note_failures
from config.throttling import account_throttle, partner_throttle

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.partners.models import PartnerApplication

router = Router(tags=["matches"], auth=account_auth, throttle=account_throttle)
# The signed-in Account's own matches, mounted at /api/v1/me/.
me_router = Router(tags=["matches"], auth=account_auth, throttle=account_throttle)

MatchCode = Annotated[str, PublicCodePath(CodeType.MATCH)]

UNKNOWN_PLAYER_MESSAGE = "No player has this OPEN Code."
UNKNOWN_RESULTS_FILE_MESSAGE = "This Event has no results file with this OPEN Code."

_BODY_FIELDS = frozenset(MatchCreateIn.model_fields)
_TEAMS = ("team_a", "team_b")


def request_account(request: HttpRequest) -> "_User":
    """The signed-in Account. ``account_auth`` refuses everyone else, and
    puts the Account itself in ``request.auth`` (``config/auth.py``)."""
    return cast("_User", request.auth)  # type: ignore[attr-defined]


# Where the services put an issue of the match as a whole.
_MATCH_FIELD = "match"


def _kept_score_cap(
    payload: MatchCreateIn | PartnerMatchCorrectionIn, match: Match
) -> int | None:
    """A correction's score cap: the stored match's when the field is left
    out, the payload's (null for no cap) when it is sent (#564)."""
    if "score_cap" in payload.model_fields_set:
        return payload.score_cap
    return match.score_cap


def _in_body(error: MatchValidationError) -> MatchValidationError:
    """The error with each request field's issue located in the body.

    Pydantic's own errors for this body are ``body.<field>``, so the
    service's issues for the same fields get the same prefix (ADR 0005).
    """
    return MatchValidationError(
        [
            MatchIssue(f"body.{issue.field}", issue.code, issue.message)
            if issue.field.split(".", 1)[0] in _BODY_FIELDS
            else issue
            for issue in error.issues
        ]
    )


def _on_recorded_match(error: MatchValidationError) -> MatchValidationError:
    """The error with each issue located under ``match``, the recorded
    match, for a request whose body holds none of its content (#586).

    An issue of the match as a whole already has that location.
    """
    return MatchValidationError(
        [
            issue
            if issue.field == _MATCH_FIELD
            else MatchIssue(f"{_MATCH_FIELD}.{issue.field}", issue.code, issue.message)
            for issue in error.issues
        ]
    )


def _check_submitter_plays(account: "_User", payload: MatchCreateIn) -> None:
    """Refuse an Account whose own Player is on neither team.

    Runs before any code lookup or validation. A malformed code never
    matches, so it cannot pass this check.
    """
    own_code = (
        Player.objects.filter(account=account)
        .values_list("public_code", flat=True)
        .first()
    )
    submitted = {
        normalize(raw, CodeType.PLAYER)
        for team in _TEAMS
        for raw in getattr(payload, team)
    }
    if own_code is None or own_code not in submitted:
        raise MatchPermissionDenied


def _resolve_teams(
    payload: MatchCreateIn, *, corrected: Match | None = None
) -> dict[str, list[Player]]:
    """Each team's Players, in one query.

    A malformed code and a code no Player has get the same issue, with
    fixed text: the message never repeats what was sent. So does a Player
    whose Account is inactive (deleted or deactivated): no new Match names
    one (ADR 0048), except a correction, which may keep the players of
    the Match it ``corrected``.
    """
    codes = {
        team: [normalize(raw, CodeType.PLAYER) for raw in getattr(payload, team)]
        for team in _TEAMS
    }
    wanted = {code for team in codes.values() for code in team if code is not None}
    found = {
        player.public_code: player
        for player in Player.objects.filter(public_code__in=wanted).filter(
            _nameable(corrected)
        )
    }
    issues = [
        MatchIssue(f"body.{team}.{index}", "unknown_player", UNKNOWN_PLAYER_MESSAGE)
        for team in _TEAMS
        for index, code in enumerate(codes[team])
        if code is None or code not in found
    ]
    if issues:
        raise MatchValidationError(issues)
    return {
        team: [found[code] for code in codes[team] if code is not None]
        for team in _TEAMS
    }


def _nameable(corrected: Match | None) -> Q:
    """The Players a new Match may name: active Accounts' Players, and for
    a correction also the corrected Match's own players."""
    allowed = Q(account__is_active=True)
    if corrected is not None:
        allowed |= Q(
            pk__in=MatchParticipant.objects.filter(match_id=corrected.pk).values(
                "player_id"
            )
        )
    return allowed


def _loaded(match: Match, viewer: "_User") -> Match:
    return with_match_details(Match.objects.filter(pk=match.pk), viewer).get()


_SUBMIT_RESPONSES = {201: MatchOut, 403: ErrorResponse, 409: ErrorResponse}


@router.post(
    "/",
    response=_SUBMIT_RESPONSES,
    operation_id="create_match",
    openapi_extra=conflict_responses(
        ConflictCode.DUPLICATE_MATCH, ConflictCode.CONFLICT
    ),
)
def create_match(request: HttpRequest, payload: MatchSubmitIn) -> Status[MatchOut]:
    """Submit a match you played in. It counts as your team's confirmation.

    The match stays pending until a player on the other team confirms it.
    Players are given by OPEN Code. A missing game target means 11, a
    missing scoring type means side-out, a missing win-by means 2, a
    missing score cap means none, and a missing best-of is inferred from
    the games.

    A match with the same two teams, date, and scores as an earlier one is
    a 409 `duplicate_match`. If the teams played twice that day, send it
    again with the earlier codes in `separate_from`. Both count once the
    other team confirms each.
    """
    account = request_account(request)
    _check_submitter_plays(account, payload)
    teams = _resolve_teams(payload)
    # A code that names no match has no effect, and no error says so.
    separate_from = {
        code
        for typed in payload.separate_from
        if (code := normalize(typed, CodeType.MATCH)) is not None
    }
    try:
        with transaction.atomic():
            recorded = record_match(
                format=payload.format,
                team_a=teams["team_a"],
                team_b=teams["team_b"],
                games=[(game.team_a, game.team_b) for game in payload.games],
                played_on=payload.played_on,
                best_of=payload.best_of,
                game_target=payload.game_target,
                scoring_type=payload.scoring_type,
                win_by=payload.win_by,
                score_cap=payload.score_cap,
                submitted_by_user=account,
                separate_from=separate_from,
            )
            # The submission is the submitter's own confirmation (#197). A
            # self-submission is always created pending, and the submitter
            # is a participant, so this adds their team's confirmation
            # only: the other team's is still needed. The guard keeps a
            # future change from adding a confirmation to an existing match.
            if recorded.created:
                workflow.confirm_match(recorded.match, actor=account)
    except MatchValidationError as error:
        raise _in_body(error) from None
    return Status(201, match_out(_loaded(recorded.match, account), account))


@router.get(
    "/{code}",
    response={200: MyMatchPageOut, 404: ErrorResponse},
    operation_id="get_match",
)
def get_match(request: HttpRequest, code: MatchCode) -> MyMatchPageOut:
    """One match you played in, by its OPEN Code, in any status, with the
    change it made to your rating and why.

    Anyone who did not play in the match gets 404, as for an unknown code.
    The rating change is your own, as in your match list.
    rating_change_explanation says in a few plain sentences why the match
    moved your rating that way, and is null when the match does not count
    now. While another player in the match has an inactive Account, you still
    get your change, and the text says that OPEN can't explain it.
    """
    account = request_account(request)
    match = get_by_public_code(Match.objects.all(), code)
    player = participant_player(account, match)
    if player is None:
        raise Http404
    loaded = _loaded(match, account)
    # Read last, so the change is never older than the match it is shown on.
    own = own_match_change(player, account, loaded)
    return my_match_page_out(loaded, account, own)


_CHANGE_RESPONSES = {
    200: MatchOut,
    403: ErrorResponse,
    404: ErrorResponse,
    409: ErrorResponse,
}
# The only 403 these operations return is a session request's CSRF
# failure (``config/auth.py``). A refused actor gets the 404.
_CHANGE_OPENAPI = {
    "responses": {
        403: {
            "description": (
                "Only a signed-in browser session request without a valid "
                "CSRF token. A caller who may not change this match gets "
                "404, as for an unknown code."
            )
        }
    }
}


# The 409 codes (ADR 0102): a state change refuses with ``conflict``;
# a correction may also repeat another match (``duplicate_match``).
_STATE_OPENAPI = conflict_responses(ConflictCode.CONFLICT, extra=_CHANGE_OPENAPI)
_CORRECTION_OPENAPI = conflict_responses(
    ConflictCode.CONFLICT, ConflictCode.DUPLICATE_MATCH, extra=_CHANGE_OPENAPI
)
_VOID_RESOLUTION_RESPONSES = {**_CHANGE_RESPONSES, 422: ErrorResponse}
_VOID_RESOLUTION_OPENAPI = conflict_responses(
    ConflictCode.CONFLICT,
    ConflictCode.DUPLICATE_MATCH,
    extra={
        "responses": {
            **_CHANGE_OPENAPI["responses"],
            422: {
                "description": (
                    "The request is not valid, or the recorded match cannot "
                    "be restored as it is. Each error of the recorded match "
                    "has a field under `match`, such as `match.played_on`; "
                    "one of the request has a field under `body`."
                )
            },
        }
    },
)


def _change(
    request: HttpRequest,
    code: str,
    service: Callable[..., Match],
) -> MatchOut:
    """Run a workflow change as the signed-in Account and return the match.

    A refused actor gets the unknown-code 404, never a 403.
    """
    account = request_account(request)
    match = get_by_public_code(Match.objects.all(), code)
    try:
        with transaction.atomic():
            service(match, actor=account)
    except MatchActionDenied:
        raise Http404 from None
    return match_out(_loaded(match, account), account)


@router.post(
    "/{code}/confirm",
    response=_CHANGE_RESPONSES,
    operation_id="confirm_match",
    openapi_extra=_STATE_OPENAPI,
)
def confirm_match(request: HttpRequest, code: MatchCode) -> MatchOut:
    """Confirm a match you played in.

    A pending match becomes confirmed once a player on each team confirms
    it. A confirmed self-reported match that your team has not confirmed
    (an organizer or an app sent the same result) is rated once you
    confirm it. Confirming again changes nothing. A disputed or voided match
    cannot be confirmed (409). Anyone who did not play in the match gets
    404, as for an unknown code.
    """
    return _change(request, code, workflow.confirm_match)


@router.post(
    "/{code}/dispute",
    response=_CHANGE_RESPONSES,
    operation_id="dispute_match",
    openapi_extra=_STATE_OPENAPI,
)
def dispute_match(request: HttpRequest, code: MatchCode) -> MatchOut:
    """Dispute a match you played in.

    A disputed match stops counting. For a match with an Event, the
    Event's organizer then settles it, except during the organizer's
    trial and for a match recorded in it: then only a withdrawal or the
    dispute period ends it. You can withdraw your dispute
    (``/withdraw-dispute``), and for a self-reported match you can
    correct it yourself (``/correction``). A match an app sent directly,
    with no Event, can also be voided or corrected by that app once its
    trial period is over; it can never confirm the disputed result, and
    a corrected match waits for its players.

    Disputing again changes nothing, also after you withdrew your
    dispute. A voided match gets 409: when the Event's organizer voided it
    itself, dispute the void with ``dispute_match_void`` instead. Anyone
    who did not play in the match gets 404, as for an unknown code.
    """
    return _change(request, code, workflow.dispute_match)


@router.post(
    "/{code}/withdraw-dispute",
    response=_CHANGE_RESPONSES,
    operation_id="withdraw_match_dispute",
    openapi_extra=_STATE_OPENAPI,
)
def withdraw_match_dispute(request: HttpRequest, code: MatchCode) -> MatchOut:
    """Withdraw your dispute of a match you played in.

    The match stays disputed while another player's dispute is open. Once
    no dispute is open, it is confirmed again when it was confirmed before
    the dispute, else pending, and a confirmed match counts again. Your
    dispute still counts as your one dispute, so disputing again changes
    nothing. Withdrawing again changes nothing unless the match was voided
    meanwhile. A voided match, and a match you have no open dispute on,
    get 409. Anyone who did not play in the match gets 404, as
    for an unknown code.
    """
    return _change(request, code, workflow.withdraw_dispute)


@router.post(
    "/{code}/correction",
    response=_CHANGE_RESPONSES,
    operation_id="correct_match",
    openapi_extra=_CORRECTION_OPENAPI,
)
def correct_match(
    request: HttpRequest, code: MatchCode, payload: MatchCorrectionIn
) -> MatchOut:
    """Correct a pending or disputed self-reported match you played in.

    Give the corrected match as for a new one, with the same two teams in
    either order. The match is voided and the correction is created
    pending, submitted by you and with your confirmation, and returned. It
    counts once a player on the other team confirms it. A scoring type or game target left out
    is the corrected match's, and a missing best-of is inferred from the
    games. Its location, labels, and order come from the corrected match. A
    confirmed match gets 409: dispute it first. A self-reported match has
    no Event, no Club, and the type `self_reported`; a match an app sends
    with no Event carries another type, so players cannot correct it.
    Anyone who did not play in the match, a match with an Event or Club, a
    match with another type, and a correction with other teams get 404, as
    for an unknown code.
    """
    account = request_account(request)
    match = get_by_public_code(Match.objects.all(), code)
    if not can_correct_as_player(account, match):
        raise Http404
    if match.status not in (MatchStatus.PENDING, MatchStatus.DISPUTED):
        raise workflow.MatchStateError
    teams = _resolve_teams(payload, corrected=match)
    if (
        corrects_as_player(
            account,
            match,
            team_a_ids=[player.pk for player in teams["team_a"]],
            team_b_ids=[player.pk for player in teams["team_b"]],
        )
        is None
    ):
        raise Http404
    same_day = payload.played_on == match.played_on
    try:
        with transaction.atomic():
            corrected = workflow.edit_match(
                match,
                actor=account,
                format=payload.format,
                team_a=teams["team_a"],
                team_b=teams["team_b"],
                games=[(game.team_a, game.team_b) for game in payload.games],
                played_on=payload.played_on,
                best_of=payload.best_of,
                # An omitted setting is the corrected match's, not the
                # default for a new match. best_of is inferred as usual.
                game_target=(
                    payload.game_target
                    if payload.game_target is not None
                    else match.game_target
                ),
                scoring_type=(
                    payload.scoring_type
                    if payload.scoring_type is not None
                    else match.scoring_type
                ),
                win_by=payload.win_by if payload.win_by is not None else match.win_by,
                score_cap=_kept_score_cap(payload, match),
                played_at=match.played_at if same_day else None,
                played_at_utc_offset=(match.played_at_utc_offset if same_day else None),
                location=match.location,
                event_label=match.event_label,
                bracket_label=match.bracket_label,
                sequence=match.sequence,
                as_player=True,
            )
    except MatchActionDenied:
        raise Http404 from None
    except MatchValidationError as error:
        raise _in_body(error) from None
    return match_out(_loaded(corrected, account), account)


def _corrected_content(
    match: Match, payload: DisputeCorrectionIn, teams: dict[str, list[Player]]
) -> dict[str, Any]:
    """An Organizer's corrected content of ``match``, as the workflow's
    services take it.

    A scoring type, game target, win-by, or score cap left out is the
    match's, not the default for a new match; best_of is inferred as usual.
    The location, labels, and order are the match's, and its time of play
    when the date is unchanged.
    """
    same_day = payload.played_on == match.played_on
    return {
        "format": payload.format,
        "team_a": teams["team_a"],
        "team_b": teams["team_b"],
        "games": [(game.team_a, game.team_b) for game in payload.games],
        "played_on": payload.played_on,
        "best_of": payload.best_of,
        "game_target": (
            payload.game_target
            if payload.game_target is not None
            else match.game_target
        ),
        "scoring_type": (
            payload.scoring_type
            if payload.scoring_type is not None
            else match.scoring_type
        ),
        "win_by": payload.win_by if payload.win_by is not None else match.win_by,
        "score_cap": _kept_score_cap(payload, match),
        "played_at": match.played_at if same_day else None,
        "played_at_utc_offset": match.played_at_utc_offset if same_day else None,
        "location": match.location,
        "event_label": match.event_label,
        "bracket_label": match.bracket_label,
        "sequence": match.sequence,
    }


def _organizer_correction(
    match: Match,
    account: "_User",
    payload: DisputeCorrectionIn,
    teams: dict[str, list[Player]],
    *,
    as_organizer: bool = False,
) -> Match:
    """Correct ``match`` through ``workflow.edit_match`` with the reason,
    as its Event's Organizer, in its own transaction, and return the
    correction.

    Shared by ``correct_disputed_match`` and, with ``as_organizer``,
    ``correct_event_match`` (#566). What the body leaves out comes from the
    match (``_corrected_content``). A refused actor gets the unknown-code
    404; a validation issue is placed in the body.
    """
    try:
        with transaction.atomic():
            return workflow.edit_match(
                match,
                actor=account,
                reason=payload.reason,
                as_organizer=as_organizer,
                **_corrected_content(match, payload, teams),
            )
    except MatchActionDenied:
        raise Http404 from None
    except MatchValidationError as error:
        raise _in_body(error) from None


def _settled_match(request: HttpRequest, code: str) -> tuple["_User", Match]:
    """The signed-in Account and the match it settles a dispute on.

    Anyone who may not settle a dispute on the match as its Event's
    verified Organizer (``settles_dispute``) gets the unknown-code 404,
    before anything else is read. A moderator who is not a member gets it
    too: moderators do not review matches (#273, ADR 0034).
    """
    account = request_account(request)
    match = get_by_public_code(Match.objects.all(), code)
    if not settles_dispute(account, match):
        raise Http404
    return account, match


@router.post(
    "/{code}/resolve-dispute",
    response=_CHANGE_RESPONSES,
    operation_id="resolve_match_dispute",
    openapi_extra=_STATE_OPENAPI,
)
def resolve_match_dispute(
    request: HttpRequest, code: MatchCode, payload: DisputeResolutionIn
) -> MatchOut:
    """Settle a dispute on your Event's match as confirmed or voided.

    For a member of the verified organizer that ran the match's Event,
    with two-factor authentication, who did not play in the match, once
    the organizer's trial has ended and for a match not recorded during
    it. The reason is required and is kept in
    the match's audit log, which cannot be erased, so do not name a
    player in it. A confirmed match counts again. A voided match stops
    counting, and each player whose account is active gets the void
    notice: an email and an in-app notification, and a push where the
    player turned it on. A match that is not disputed gets 409. Anyone
    else gets 404, as for an unknown code.
    """
    account, match = _settled_match(request, code)
    try:
        with transaction.atomic():
            workflow.resolve_dispute(
                match,
                actor=account,
                outcome=payload.outcome,
                reason=payload.reason,
            )
    except MatchActionDenied:
        raise Http404 from None
    return match_out(_loaded(match, account), account)


@router.post(
    "/{code}/dispute-correction",
    response=_CHANGE_RESPONSES,
    operation_id="correct_disputed_match",
    openapi_extra=_CORRECTION_OPENAPI,
)
def correct_disputed_match(
    request: HttpRequest, code: MatchCode, payload: DisputeCorrectionIn
) -> MatchOut:
    """Settle a dispute on your Event's match by correcting it.

    For a member of the verified organizer that ran the match's Event, with
    two-factor authentication, who plays neither in the match nor in the
    correction, once the organizer's trial has ended and for a match not
    recorded during it. The correction also
    needs the consent of every Club the match names to your organizer; without
    it you get 404 as well. A Club that is not available now, because an OPEN
    moderator took its page down, gives no consent. The disputed match is
    voided and the
    correction, given as for a new match, is created confirmed and returned.
    A player of the disputed match the correction leaves out, whose
    account is active, gets the void notice: an email and an in-app
    notification, and a push where the player turned it on. A scoring
    type or game target left out is the disputed match's, and a missing
    best-of is inferred from the games. Its location, labels, and
    order come from the disputed match. The reason is required and is kept
    in the match's audit log, which cannot be erased, so do not name a
    player in it. A match that is not disputed gets 409. Anyone else gets
    404, as for an unknown code.
    """
    account, match = _settled_match(request, code)
    teams = _resolve_teams(payload, corrected=match)
    new_player_ids = [player.pk for team in teams.values() for player in team]
    if not settles_dispute(account, match, new_player_ids=new_player_ids):
        raise Http404
    if match.status != MatchStatus.DISPUTED:
        raise workflow.MatchStateError
    try:
        corrected = _organizer_correction(match, account, payload, teams)
    except workflow.ReasonRefused:
        # Checked above under no lock: the match stopped being disputed
        # before the edit read it.
        raise workflow.MatchStateError from None
    return match_out(_loaded(corrected, account), account)


@router.post(
    "/{code}/void-dispute",
    response=_CHANGE_RESPONSES,
    operation_id="dispute_match_void",
    openapi_extra=_STATE_OPENAPI,
)
def dispute_match_void(request: HttpRequest, code: MatchCode) -> MatchOut:
    """Dispute an organizer's decision to void a match you played in.

    For a match the organizer of its event voided itself, up to 30 days
    after the void. The match stays voided meanwhile. The organizer then
    keeps the void, restores the match, or corrects it, except while the
    organizer is in its trial or not verified, and for a match recorded
    during its trial: then only a withdrawal or the dispute period ends
    the dispute, and the void stands. When nobody settles the dispute within the dispute period
    (30 days by default), it ends and the void stands. ``void_dispute`` in the
    response shows its state and its dates.

    You can dispute a void once, also after you withdrew. Disputing again
    changes nothing. 409 when the match is not voided, when anything else
    voided it, when the time to dispute is over, and when a dispute of the
    void was already settled. Anyone who did not play in the match gets
    404, as for an unknown code.
    """
    return _change(request, code, workflow.dispute_void)


@router.post(
    "/{code}/void-dispute/withdraw",
    response=_CHANGE_RESPONSES,
    operation_id="withdraw_void_dispute",
    openapi_extra=_STATE_OPENAPI,
)
def withdraw_void_dispute(request: HttpRequest, code: MatchCode) -> MatchOut:
    """Withdraw your dispute of an organizer's void.

    The match stays voided. Another player's dispute stays open. You
    cannot dispute the same void again. Withdrawing again changes nothing.
    409 when you did not dispute the void, or your dispute already ended.
    Anyone who did not play in the match gets 404, as for an unknown code.
    """
    return _change(request, code, workflow.withdraw_void_dispute)


def _settled_void(request: HttpRequest, code: str) -> tuple["_User", Match]:
    """The signed-in Account and the match whose disputed void it settles.

    As ``_settled_match``: anyone ``settles_void_dispute`` refuses gets the
    unknown-code 404 before anything else is read.
    """
    account = request_account(request)
    match = get_by_public_code(Match.objects.all(), code)
    if not settles_void_dispute(account, match):
        raise Http404
    return account, match


@router.post(
    "/{code}/void-dispute/resolve",
    response=_VOID_RESOLUTION_RESPONSES,
    operation_id="resolve_void_dispute",
    openapi_extra=_VOID_RESOLUTION_OPENAPI,
)
def resolve_void_dispute(
    request: HttpRequest, code: MatchCode, payload: VoidDisputeResolutionIn
) -> MatchOut:
    """Settle the players' dispute of your organizer's void.

    For a member of the verified organizer that ran the match's event,
    with two-factor authentication, who did not play in the match, once
    the organizer's trial has ended and for a match not recorded during
    it. The member who voided the match may settle it. The change window
    of the event does not apply.

    ``upheld`` keeps the match voided and returns it. ``restored`` records
    the match again as a new confirmed match, with the same players,
    scores, and event, and returns the new match: a voided match never
    changes, so the old one stays voided. ``restored`` also needs the
    consent of every club the match names to your organizer; without it you get
    404 as well, and the dispute stays open. A Club that is not available now,
    because an OPEN moderator took its page down, gives no consent. ``upheld``
    does not
    need it. The reason is required and is kept in the match's audit log,
    which cannot be erased, so do not name a player in it.

    409 when no dispute of the void is open, and (``duplicate_match``)
    when the same result was recorded again meanwhile; the dispute then
    stays open. ``restored`` checks the recorded match against today's
    rules. When one refuses it, for example because the event's dates
    changed, you get 422 with each error under ``match``, such as
    ``match.played_on``, nothing is recorded, and the dispute stays open:
    record the right result with ``correct_disputed_void``, or keep the
    void with ``upheld``. Anyone else gets 404, as for an unknown code.
    """
    account, match = _settled_void(request, code)
    settle = (
        workflow.uphold_void
        if payload.outcome == VoidResolution.UPHELD
        else workflow.restore_voided_match
    )
    try:
        with transaction.atomic():
            settled = settle(match, actor=account, reason=payload.reason)
    except MatchActionDenied:
        raise Http404 from None
    except MatchValidationError as error:
        raise _on_recorded_match(error) from None
    return match_out(_loaded(settled, account), account)


@router.post(
    "/{code}/void-dispute/correction",
    response=_CHANGE_RESPONSES,
    operation_id="correct_disputed_void",
    openapi_extra=_CORRECTION_OPENAPI,
)
def correct_disputed_void(
    request: HttpRequest, code: MatchCode, payload: DisputeCorrectionIn
) -> MatchOut:
    """Settle the players' dispute of your organizer's void with a
    corrected match.

    For the members ``resolve_void_dispute`` allows, who do not play in
    the corrected match either. Use it when the match should count, but
    not as it was recorded. The corrected match is recorded as a new
    confirmed match and returned; the old one stays voided. What the body
    leaves out, its location, its labels, and its order come from the
    voided match, as for ``correct_disputed_match``. A player of the voided
    match the correction leaves out, whose account is active, gets the
    void notice. The correction also needs the consent of every club the match
    names to your organizer; without it you get 404 as well. A Club that is not
    available now, because an OPEN moderator took its page down, gives no
    consent. The
    reason is required and is kept in the match's audit log, which cannot
    be erased, so do not name a player in it.

    409 when no dispute of the void is open, and (``duplicate_match``)
    when the corrected result is already recorded. Anyone else gets 404,
    as for an unknown code.
    """
    account, match = _settled_void(request, code)
    teams = _resolve_teams(payload, corrected=match)
    try:
        with transaction.atomic():
            corrected = workflow.correct_voided_match(
                match,
                actor=account,
                reason=payload.reason,
                **_corrected_content(match, payload, teams),
            )
    except MatchActionDenied:
        raise Http404 from None
    except MatchValidationError as error:
        raise _in_body(error) from None
    return match_out(_loaded(corrected, account), account)


@router.post(
    "/{code}/vouch",
    response=_CHANGE_RESPONSES,
    operation_id="vouch_for_match",
    openapi_extra=_STATE_OPENAPI,
)
def vouch_for_match(request: HttpRequest, code: MatchCode) -> MatchOut:
    """Vouch that a held match is not a duplicate of the other match.

    A match recorded with the same teams and date as another, with other
    scores, is held from counting along with that match until each one is
    vouched for at its own level. A match with an Event is vouched for by
    a member, with two-factor authentication, of the verified organizer
    that ran it whose player is in no match of the match's correction
    chain, once its trial has ended. A match with no Event, and a match
    recorded during its organizer's trial, are vouched for by one player
    of each team, or by the app that sent it directly, through the partner
    API. A match with a club and no Event that no app sent
    directly has no level: nobody vouches for it, and a hold against it ends
    only when a match is voided or the hold period ends. Once both
    matches are vouched for, each counts again once it is confirmed and
    no other open hold keeps it. The response is this match only: the
    other match is never named. A vouch cannot be undone. Vouching again
    records nothing new unless another hold has opened on the match since.

    You may also vouch while the other match is a player's report that the
    other team has not confirmed: it does not hold this match yet, and your
    vouch is ready if it does. A player's report and another sender's match
    with the same scores are one match, told twice, so nobody can vouch
    that they are two. A voided match, and one that no other match may
    repeat (a released one included), or only such a report or match does,
    get 409. Anyone else gets 404, as for an unknown code.
    """
    # The service checks ``vouch_level`` before it reads anything, and
    # ``_change`` turns its refusal into the unknown-code 404.
    return _change(request, code, workflow.vouch_for_match)


@me_router.get(
    "/matches/holds",
    response={200: list[HoldOut]},
    operation_id="list_my_holds",
)
@paginate(HoldPagination)
def list_my_holds(request: HttpRequest) -> QuerySet[Match]:
    """The held matches you may vouch for, newest first.

    Lists each match that is not voided and that a possible duplicate
    hold keeps from counting, when you may vouch for it: a match with no
    Event you played in, a match recorded during its organizer's trial
    that you played in, or another match of an Event run by a verified
    organizer you are a member of, once its trial has ended, when you
    have two-factor authentication and your player is in no match of its
    correction chain. A match with a club and no Event that no app sent
    directly is never listed: nobody vouches for it. ``vouched`` says
    whether your side has vouched for it already. The other match of the
    hold is never named. A match leaves the list once the hold ends.
    """
    viewer = request_account(request)
    return with_match_details(workflow.vouchable_holds(viewer), viewer).order_by(
        "-played_on", "-created_at", "-pk"
    )


@me_router.get(
    "/matches/organizer-disputes",
    response={200: list[MatchOut]},
    operation_id="list_organizer_disputes",
)
@paginate(MatchHistoryPagination)
def list_organizer_disputes(request: HttpRequest) -> QuerySet[Match]:
    """The disputed matches of your organizers' Events you can settle,
    newest first.

    Lists every disputed match of an Event run by a verified organizer
    you are a member of, when you have two-factor authentication, except
    a match your player plays in, or plays in
    an earlier or later version of (a corrected match), and every match
    of an organizer in its trial or recorded during it: you cannot settle
    those. Anyone else gets an empty page. A match leaves the list once
    its dispute is settled or ends.
    """
    viewer = request_account(request)
    return with_match_details(workflow.organizer_disputes(viewer), viewer).order_by(
        "-played_on", "-created_at", "-pk"
    )


@me_router.get(
    "/matches/disputes",
    response={200: list[MatchOut]},
    operation_id="list_my_disputes",
)
@paginate(MatchHistoryPagination)
def list_my_disputes(request: HttpRequest) -> QuerySet[Match]:
    """The disputed matches you played in, newest first.

    A match leaves the list once its dispute is withdrawn, settled, or
    ends. Matches held as possible duplicates are listed by
    list_my_holds.
    """
    viewer = request_account(request)
    player = Player.objects.filter(account=viewer).first()
    if player is None:
        return Match.objects.none()
    disputed = Match.objects.filter(
        status=MatchStatus.DISPUTED, participants__player=player
    )
    return with_match_details(disputed, viewer).order_by(
        "-played_on", "-created_at", "-pk"
    )


@me_router.get(
    "/matches/void-disputes",
    response={200: list[MatchOut]},
    operation_id="list_my_void_disputes",
)
@paginate(MatchHistoryPagination)
def list_my_void_disputes(request: HttpRequest) -> QuerySet[Match]:
    """The matches you played in whose void is disputed, newest first.

    Lists each match an organizer voided while a player's dispute of that
    void is open, whether you or another player of the match disputed it
    (``void_dispute.my_dispute`` says which). A match leaves the list once
    the dispute is withdrawn, settled, or ends.
    """
    viewer = request_account(request)
    player = Player.objects.filter(account=viewer).first()
    if player is None:
        return Match.objects.none()
    return with_match_details(workflow.my_void_disputes(player), viewer).order_by(
        "-played_on", "-created_at", "-pk"
    )


@me_router.get(
    "/matches/organizer-void-disputes",
    response={200: list[MatchOut]},
    operation_id="list_organizer_void_disputes",
)
@paginate(MatchHistoryPagination)
def list_organizer_void_disputes(request: HttpRequest) -> QuerySet[Match]:
    """The voids of your organizers that players dispute and you can
    settle, newest first.

    Lists each match your organizer voided while a player's dispute of
    that void is open, by the rules of ``list_organizer_disputes``: you
    are a member of the verified organizer, with two-factor
    authentication, you did not play in the match or a version of it, and
    neither the organizer nor the match is in a trial. Anyone else gets an
    empty page. A match leaves the list once its dispute is settled or
    ends.
    """
    viewer = request_account(request)
    return with_match_details(
        workflow.organizer_void_disputes(viewer), viewer
    ).order_by("-played_on", "-created_at", "-pk")


@me_router.get(
    "/matches/awaiting-confirmation",
    response={200: list[MatchOut]},
    operation_id="list_matches_awaiting_confirmation",
)
@paginate(MatchHistoryPagination)
def list_matches_awaiting_confirmation(request: HttpRequest) -> QuerySet[Match]:
    """The matches waiting for your confirmation, newest first.

    A match is listed while it is pending, you played in it, and nobody on
    your team has confirmed it yet. Once you or a teammate confirms it,
    your team is done and it leaves the list. A match you submitted is not
    listed, since submitting confirms it for your team.

    A self-reported match (no Event and no Club) is also listed while it
    is confirmed and nobody on your team has confirmed it. This happens
    when an organizer or an app sent the same result and so confirmed the
    other team's report. It is rated only once a player on each team has
    confirmed it, so confirm it to have it rated.
    """
    viewer = request_account(request)
    player = Player.objects.filter(account=viewer).first()
    if player is None:
        return Match.objects.none()
    return with_match_details(workflow.awaiting_confirmation(player), viewer).order_by(
        "-played_on", "-created_at", "-pk"
    )


class MyMatchesQuery(Schema):
    """The filters of ``list_my_matches``. Repeat ``show`` for several
    values (``?show=needs-you&show=disputed``); ``format`` takes one. A
    match is listed when it meets both."""

    show: list[workflow.MyMatchState] = Field(
        default_factory=list,
        description=(
            "Which of your matches to list. Repeat it to list matches in any "
            "of several states. Leave it out to list all your matches."
        ),
    )
    format: MatchFormat | None = Field(
        default=None,
        description=(
            "List only your singles matches or only your doubles matches. "
            "doubles lists every doubles match, whoever played in it. It "
            "combines with show: a match must meet both. Leave it out to "
            "list both formats."
        ),
    )


@me_router.get(
    "/matches",
    response={200: list[MyMatchOut]},
    operation_id="list_my_matches",
)
@paginate(MyMatchPagination)
def list_my_matches(
    request: HttpRequest, filters: Query[MyMatchesQuery]
) -> QuerySet[Match]:
    """The matches you played in, newest first, filtered by state and format.

    Without show, every match you played in is listed, whatever its
    status. Each show value lists the matches whose viewer_state is that
    value, so a filter lists exactly the matches with that tag. A match
    can meet more than one of these, and then its viewer_state is the
    first it meets, in this order:

    - voided: the match is voided.
    - disputed: the match is disputed.
    - needs-you: you have something to do. The match is pending, or it
      is a confirmed self-reported match (no Event and no Club) that is
      rated only once each team has confirmed it, and
      nobody on your team has confirmed it yet, or it is held as a
      possible duplicate and neither your team nor the app that sent it
      directly has vouched for it. Only a match with no Event and no
      Club, one an app sent directly, or one recorded during its
      organizer's trial, is ever held for you to vouch for.
    - on-hold: a possible duplicate hold keeps the match from counting,
      and your team, or the app that sent it directly, has vouched for
      it, or your team cannot vouch for it.
    - waiting: the match is pending, your team has confirmed it, and the
      other team has not yet.
    - confirmed: the match is confirmed.

    Repeat show to combine values: a match with any of them is listed.
    Every value together lists every match you played in, each once.

    Add format to list only your singles or only your doubles matches. It
    takes one value and combines with show: a match is listed when it has
    the format and any of the states. Without format, both are listed.

    count is the number of matches listed. An unknown value gets a 422.
    Only matches you played in are listed. An Account with no player gets
    an empty page.

    Each match carries rating_change: the change it made to your rating in
    singles for a singles match and in overall doubles for every doubles
    match (plain, mixed, men's, or women's; overall doubles is the official
    rating, and the mixed, men's, and women's values are category stats),
    from OPEN's newest calculation of the match, with its ``provisional``
    field. No OPEN rating is live yet, so the change carries
    ``demonstration: true`` and is not final. rating_change can move when OPEN
    recalculates ratings, and it can differ from the delta your rating history
    kept from when the match was first rated. rating_change is null when the
    match does not count now (pending, disputed, voided, or on hold) and when
    no change is stored for it: OPEN has not rated it yet, or did not count it.
    """
    viewer = request_account(request)
    player = Player.objects.filter(account=viewer).first()
    if player is None:
        return Match.objects.none()
    return with_match_details(
        workflow.my_matches(player, filters.show, match_format=filters.format), viewer
    ).order_by("-played_on", "-created_at", "-pk")


# CSV results files (#71), mounted at /api/v1/organizer/.

organizer_router = Router(
    tags=["matches"], auth=account_auth, throttle=account_throttle
)

EventCode = Annotated[str, PublicCodePath(CodeType.EVENT)]
ResultsFileCode = Annotated[str, PublicCodePath(CodeType.RESULTS_FILE)]


def _sent_file(
    request: HttpRequest, code: str, file: UploadedFile
) -> tuple["_User", Event, bytes]:
    """The Account, the Event, and the content of a results file sent for an
    upload or a preview, once the Account may send it and its size passes.

    The recent two-factor step comes before the Event lookup, so every
    well-formed code gets one answer, and anyone who may not manage the
    Event's matches gets the unknown code's 404."""
    account = request_account(request)
    require_step_up(request)
    event = get_by_public_code(Event.objects.only("pk", "organizer_id"), code)
    if not can_manage_events(account, event.organizer_id):
        raise Http404
    if file.size is None or file.size > results_files.MAX_FILE_BYTES:
        raise HttpError(413, results_files.FILE_TOO_LARGE)
    content = file.read(results_files.MAX_FILE_BYTES + 1)
    if len(content) > results_files.MAX_FILE_BYTES:
        raise HttpError(413, results_files.FILE_TOO_LARGE)
    return account, event, content


@contextmanager
def _results_file_errors() -> Iterator[None]:
    """What ``results_files`` refuses an upload or a preview with, as the
    API's errors. It checks the Account's authority again: a 404."""
    try:
        yield
    except MatchPermissionDenied:
        raise Http404 from None
    except results_files.ChangeWindowClosed:
        raise Conflict(
            ConflictCode.CHANGE_WINDOW_CLOSED, results_files.WINDOW_MESSAGE
        ) from None
    except DjangoValidationError as error:
        raise model_validation_error(error, prefix=("form",)) from None


@organizer_router.post(
    "/events/{code}/results-files",
    response={
        202: ResultsFileOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
        413: ErrorResponse,
    },
    operation_id="create_results_file",
    openapi_extra=conflict_responses(ConflictCode.CHANGE_WINDOW_CLOSED),
)
def create_results_file(
    request: HttpRequest,
    code: EventCode,
    file: File[UploadedFile],
    game_target: Form[GameTarget] = GameTarget.ELEVEN,
    win_by: Form[WinBy] = WinBy.TWO,
    score_cap: Form[int | None] = None,
    location: FormEx[str, P(max_length=MATCH_LOCATION_MAX)] = "",
) -> Status[ResultsFileOut]:
    """Upload a CSV results file for an Event of your verified Organizer.

    The file is in the CSV results format (``docs/csv-format.md``), at
    most 1 MiB and 1000 match rows. Every player needs an OPEN player
    ID, which only a player 13 or older can have, so the upload asks for
    no age confirmation; a row without a known player ID fails. A
    session whose latest two-factor step (any sign-in step, without
    two-factor authentication) is older than a few minutes gets 403 with code
    `reauthentication_required`: confirm through
    `auth/2fa/reauthenticate` or `auth/webauthn/reauthenticate` (or
    `auth/reauthenticate` without two-factor authentication), then
    retry. ``game_target`` (11, 15, or 21), ``win_by`` (1 or 2, default
    2), ``score_cap`` (above the game target, or left out for none), and
    ``location`` apply to every row. Anyone who may not manage the
    Event's matches gets the same 404 as an unknown Event. A larger file
    gets 413. An Event that ended more than 30 days ago (UTC) gets 409
    with code `change_window_closed`, during the organizer's trial too,
    after the size checks; nothing is stored. The file is processed in
    the background: the response is 202 with the file pending, and
    ``get_results_file`` shows the report. Only the good rows are
    recorded. A row played more than 30 days before the upload (UTC)
    fails with `too_old`. A row that repeats a match already recorded, a pending one
    included, is reported as a duplicate, unless it is too old by then.
    Two rows with the same teams, date, and scores are two matches when
    each has its own `matchNumber`. A player's unconfirmed report of a
    row's match does not stop the row, except during the organizer's
    trial, or when you play in the match. While a match is disputed, the
    file does not tell a row apart from it: one with its scores is a
    duplicate, and one with other scores is held.
    A row may name your own player: a member may upload matches they played in.
    """
    account, event, content = _sent_file(request, code, file)
    with _results_file_errors():
        results_file = results_files.create_results_file(
            account=account,
            event=event,
            content=content,
            game_target=game_target,
            win_by=win_by,
            score_cap=score_cap,
            location=location,
        )
    stored = (
        ResultsFile.objects.select_related("submission_batch__event")
        .defer("content")
        .get(pk=results_file.pk)
    )
    return Status(202, results_file_out(stored))


@organizer_router.post(
    "/events/{code}/results-files/preview",
    response={
        200: ResultsPreviewOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
        413: ErrorResponse,
    },
    operation_id="preview_results_file",
    openapi_extra=conflict_responses(ConflictCode.CHANGE_WINDOW_CLOSED),
)
def preview_results_file(
    request: HttpRequest,
    code: EventCode,
    file: File[UploadedFile],
    game_target: Form[GameTarget] = GameTarget.ELEVEN,
    win_by: Form[WinBy] = WinBy.TWO,
    score_cap: Form[int | None] = None,
    location: FormEx[str, P(max_length=MATCH_LOCATION_MAX)] = "",
) -> ResultsPreviewOut:
    """See what uploading a CSV results file would do, without recording it.

    Takes the same file and options as create_results_file, and answers at
    once with the report that upload would give: each row's result, its
    issues, and its warnings. Nothing is stored, not even the file. To
    record the matches, send the same file to create_results_file.

    A row with the result `recorded` would be recorded. Its ``match`` is
    null, since the match does not exist yet. A duplicate of a match that an
    earlier row of the file would add names no code for the same reason.
    ``error`` is set, with no rows, for a file that would fail as a whole.

    The answer is advisory. Matches, players, and the Event can change
    before you upload, so the upload's own report is the one that counts.

    Who may use it, and what it refuses, is as for create_results_file: a
    session whose latest two-factor step is older than a few minutes gets
    403 with code `reauthentication_required`, anyone who may not manage
    the Event's matches gets the same 404 as an unknown Event, a file over
    1 MiB gets 413, and an Event that ended more than 30 days ago (UTC)
    gets 409 with code `change_window_closed`.
    """
    account, event, content = _sent_file(request, code, file)
    with _results_file_errors():
        preview = results_files.preview_results_file(
            account=account,
            event=event,
            content=content,
            game_target=game_target,
            win_by=win_by,
            score_cap=score_cap,
            location=location,
        )
    return results_preview_out(preview)


@organizer_router.get(
    "/events/{code}/results-files",
    response={200: list[ResultsFileSummaryOut], 404: ErrorResponse},
    operation_id="list_event_results_files",
)
@paginate(ResultsFilePagination)
def list_event_results_files(
    request: HttpRequest, code: EventCode
) -> QuerySet[ResultsFile]:
    """The results files uploaded for your Event, newest first.

    For a member, either role, of the verified organizer that runs the
    Event, with two-factor authentication. This works during the
    organizer's trial too. Each file has its status and how many of its
    rows were recorded, were duplicates, or failed: a pending file counts
    the rows processed so far. can_read_report is true for a file you
    uploaded: only its uploader can read the report, through
    get_results_file. To see the matches a file recorded, pass its code
    as results_file to list_event_matches. Anyone else gets 404, as for
    an unknown Event.
    """
    account = request_account(request)
    event = _managed_event(account, code)
    return with_results_file_counts(
        ResultsFile.objects.filter(submission_batch__event_id=event.pk)
    ).order_by("-created_at", "-pk")


@organizer_router.get(
    "/results-files/{code}",
    response={200: ResultsFileOut, 404: ErrorResponse},
    operation_id="get_results_file",
)
def get_results_file(request: HttpRequest, code: ResultsFileCode) -> ResultsFileOut:
    """A results file you uploaded, with its report.

    Each row shows its result (``recorded``, ``duplicate``, or
    ``failed``), the match's OPEN Code when there is one you may know,
    and issues and warnings as columns, a code, and a fixed message. The
    report never repeats a name, a player ID, or any other cell. Anyone
    but the uploader gets the same 404 as an unknown code.
    """
    account = request_account(request)
    results_file = get_by_public_code(
        ResultsFile.objects.select_related("submission_batch__event").defer("content"),
        code,
    )
    if results_file.submission_batch.submitted_by_user_id != account.pk:
        raise Http404
    return results_file_out(results_file)


# An Organizer's own matches of its Event (#566), mounted at
# /api/v1/organizer/.

TRIAL_MESSAGE = (
    "Your organizer is in its trial, or the match was recorded during it, "
    "so it cannot be changed here."
)
WINDOW_MESSAGE = results_files.WINDOW_MESSAGE

# The step-up 403 the three Organizer match changes share (#566), as
# create_results_file answers it.
_STEP_UP_403 = (
    "Code `reauthentication_required` when the session's latest two-factor "
    "step (any sign-in step, without two-factor authentication) is older "
    "than a few minutes: confirm through `auth/2fa/reauthenticate` or "
    "`auth/webauthn/reauthenticate` (or `auth/reauthenticate` without "
    "two-factor authentication), then retry. It comes before any lookup, "
    "so an unknown code gets it too."
)
_ORGANIZER_STEP_UP_OPENAPI = {
    "responses": {
        403: {
            "description": (
                f"{_STEP_UP_403} Also a signed-in browser session request "
                "without a valid CSRF token. A caller who may not change "
                "this match gets 404, as for an unknown code."
            )
        }
    }
}
_ORGANIZER_CHANGE_OPENAPI = conflict_responses(
    ConflictCode.ORGANIZER_TRIAL,
    ConflictCode.CHANGE_WINDOW_CLOSED,
    ConflictCode.CONFLICT,
    ConflictCode.DUPLICATE_MATCH,
    extra=_ORGANIZER_STEP_UP_OPENAPI,
)
_ORGANIZER_VOID_OPENAPI = conflict_responses(
    ConflictCode.ORGANIZER_TRIAL,
    ConflictCode.CHANGE_WINDOW_CLOSED,
    ConflictCode.CONFLICT,
    extra=_ORGANIZER_STEP_UP_OPENAPI,
)


def _check_organizer_change(
    account: "_User",
    *,
    event_id: int | None = None,
    match: Match | None = None,
    new_player_ids: Sequence[int] = (),
) -> None:
    """Apply ``permissions.organizer_change_refusal``: a refused actor gets
    the unknown-code 404, the trial and the closed window their 409."""
    match organizer_change_refusal(
        account, event_id=event_id, match=match, new_player_ids=new_player_ids
    ):
        case None:
            return
        case OrganizerChangeRefusal.TRIAL:
            raise Conflict(ConflictCode.ORGANIZER_TRIAL, TRIAL_MESSAGE)
        case OrganizerChangeRefusal.WINDOW_CLOSED:
            raise Conflict(ConflictCode.CHANGE_WINDOW_CLOSED, WINDOW_MESSAGE)
        case _:
            raise Http404


def _managed_event(account: "_User", code: str) -> Event:
    """The Event, for a member ``can_manage_events`` allows; anyone else
    gets the same 404 as an unknown code."""
    event = get_by_public_code(Event.objects.only("pk", "organizer_id"), code)
    if not can_manage_events(account, event.organizer_id):
        raise Http404
    return event


def _event_results_batch_id(event: Event, raw: str) -> int:
    """The Submission Batch id of the Event's Results File ``raw`` names,
    or a fixed 422.

    Another Event's file, an unknown code, and a malformed one get the
    same 422 on ``query.results_file``, never the code. Call it only after
    ``_managed_event``, so a refused actor learns nothing about a file.
    """
    canonical = normalize(raw, CodeType.RESULTS_FILE)
    batch_id = (
        ResultsFile.objects.filter(
            public_code=canonical, submission_batch__event_id=event.pk
        )
        .values_list("submission_batch_id", flat=True)
        .first()
        if canonical is not None
        else None
    )
    if batch_id is None:
        raise NinjaValidationError(
            [
                {
                    "loc": ("query", "results_file"),
                    "type": "invalid",
                    "msg": UNKNOWN_RESULTS_FILE_MESSAGE,
                }
            ]
        )
    return batch_id


# Separate query parameters, not one schema, so a refused status is
# reported at its own name, as ``list_partner_matches``'s filters are.
_EVENT_STATUS_QUERY = QueryParam(
    None,
    description=(
        "List only matches with this status. Repeat it to list matches with "
        "any of several statuses. Leave it out to list every status."
    ),
)
_EVENT_RESULTS_FILE_QUERY = QueryParam(
    None,
    description=(
        "The OPEN Code of one of the Event's results files: list only the "
        "matches it recorded, in the order of the file. A match that "
        "replaced one of them, by a correction or because a disputed void "
        "was restored, is not part of the file: the file lists the voided "
        "match and not the one that replaced it. It combines with status: a "
        "match must meet both."
    ),
)


@organizer_router.get(
    "/events/{code}/matches",
    response={200: list[EventMatchOut], 404: ErrorResponse},
    operation_id="list_event_matches",
)
@paginate(EventMatchPagination)
def list_event_matches(
    request: HttpRequest,
    code: EventCode,
    status: list[MatchStatus] | None = _EVENT_STATUS_QUERY,
    results_file: str | None = _EVENT_RESULTS_FILE_QUERY,
) -> QuerySet[Match]:
    """The matches of your Event, filtered by status and results file.

    Without a filter, every match is listed, in any status, newest first.
    With results_file, only the matches that file recorded are listed, in
    the order of the file. A code that is not one of this Event's results
    files gets 422, and so does an unknown status.

    For a member, either role, of the verified organizer that runs the
    Event, with two-factor authentication. This works during the
    organizer's trial too. Each match is shown as elsewhere, plus
    results_file, the OPEN Code of the CSV results file that recorded it,
    or null, and event_label, its label, such as a round. Anyone else
    gets 404, as for an unknown Event.
    """
    account = request_account(request)
    event = _managed_event(account, code)
    matches = Match.objects.filter(event_id=event.pk)
    order = ["-played_on", "-created_at", "-pk"]
    if results_file is not None:
        batch_id = _event_results_batch_id(event, results_file)
        matches = matches.filter(submission_batch_id=batch_id)
        order = ["sequence", "pk"]
    if status:
        matches = matches.filter(status__in=status)
    return with_event_match_details(matches, account).order_by(*order)


@organizer_router.post(
    "/events/{code}/matches",
    response={
        200: MatchOut,
        201: MatchOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="create_event_match",
    openapi_extra=conflict_responses(
        ConflictCode.ORGANIZER_TRIAL,
        ConflictCode.CHANGE_WINDOW_CLOSED,
        ConflictCode.DUPLICATE_MATCH,
        extra={
            "responses": {
                403: {
                    "description": (
                        f"{_STEP_UP_403} Also a signed-in browser session "
                        "request without a valid CSRF token. A caller who "
                        "may not manage the Event's matches gets 404, as "
                        "for an unknown Event."
                    )
                }
            }
        },
    ),
)
def create_event_match(
    request: HttpRequest, code: EventCode, payload: MatchCreateIn
) -> Status[MatchOut]:
    """Add a match to your Event. It counts at once.

    For a member, either role, of the verified organizer that runs the
    Event, with two-factor authentication, once the organizer's trial has
    ended, and until 30 days after the Event's end date (UTC). You may
    add a match you played in. The body
    is create_match's without `separate_from`; the date must be within the Event's dates, and at
    most 30 days before today (UTC). Its
    players get the recorded match notice and can dispute it. The answer
    is 201 with the new match, or 200 when it repeats a pending match
    exactly (the Event's or a player's own report), which it then
    confirms. It never confirms a match you played in when that match, or
    an earlier match it corrects, was disputed, unless the dispute was
    withdrawn: that is 409 duplicate_match, and a player on each team, or
    another member, confirms it. Refusals: 403
    reauthentication_required when the session's latest two-factor step
    is older than a few minutes, before any lookup: confirm through
    auth/2fa/reauthenticate or auth/webauthn/reauthenticate, then retry; 404
    for anyone else or an unknown Event; 409 organizer_trial during the trial; 409
    change_window_closed after the 30 days; 409 duplicate_match for a
    match already recorded; 422 for a body problem.
    """
    account = request_account(request)
    # Before the Event lookup, so every well-formed code gets one answer.
    require_step_up(request)
    event = _managed_event(account, code)
    _check_organizer_change(account, event_id=event.pk)
    teams = _resolve_teams(payload)
    try:
        with transaction.atomic():
            recorded = record_match(
                format=payload.format,
                team_a=teams["team_a"],
                team_b=teams["team_b"],
                games=[(game.team_a, game.team_b) for game in payload.games],
                played_on=payload.played_on,
                best_of=payload.best_of,
                game_target=payload.game_target,
                scoring_type=payload.scoring_type,
                win_by=payload.win_by,
                score_cap=payload.score_cap,
                submitted_by_user=account,
                event=event,
            )
    except MatchPermissionDenied:
        # Checked again under the Event and Organizer locks.
        raise Http404 from None
    except MatchValidationError as error:
        raise _in_body(error) from None
    status = 201 if recorded.created else 200
    return Status(status, match_out(_loaded(recorded.match, account), account))


@organizer_router.post(
    "/matches/{code}/correction",
    response=_CHANGE_RESPONSES,
    operation_id="correct_event_match",
    openapi_extra=_ORGANIZER_CHANGE_OPENAPI,
)
def correct_event_match(
    request: HttpRequest, code: MatchCode, payload: DisputeCorrectionIn
) -> MatchOut:
    """Correct a match of your Event. The correction counts at once.

    For a member, either role, of the verified organizer that runs the
    match's Event, with two-factor authentication, once the organizer's
    trial has ended, for a match not recorded during it, and until 30
    days after the Event's end date (UTC). You may change a match you
    played in, except one that is disputed or whose dispute was settled:
    that match, and a correction that adds you to it, is for another
    member, and you get 404 as for an unknown code. A withdrawn dispute
    does not count. A pending, confirmed, or
    disputed match may be corrected: it is voided and the correction, given as for a new
    match, is returned. The correction is confirmed, or pending when the
    match was pending. A scoring type, game target, win-by, or score cap
    left out is the match's; its location, labels, and order come from
    the match. The reason is required and is kept in the match's audit
    log, which cannot be erased, so do not name a player in it. The
    correction's players get the recorded match notice and can dispute
    it; a player of the match the correction leaves out, whose account
    is active, gets the void notice instead: an email and an in-app
    notification, and a push where the player turned it on. Refusals:
    403
    reauthentication_required when the session's latest two-factor step
    is older than a few minutes, before any lookup: confirm through
    auth/2fa/reauthenticate or auth/webauthn/reauthenticate, then retry; 404 for anyone else, a match with no Event, or an
    unknown code; 409 organizer_trial; 409 change_window_closed; 409
    conflict for a voided match; 409 duplicate_match when the correction repeats another
    match; 422 for a body problem or a missing reason.
    """
    account = request_account(request)
    # Before the match lookup, so every well-formed code gets one answer.
    require_step_up(request)
    match = get_by_public_code(Match.objects.all(), code)
    _check_organizer_change(account, match=match)
    if match.status == MatchStatus.VOIDED:
        raise workflow.MatchStateError
    teams = _resolve_teams(payload, corrected=match)
    new_player_ids = [player.pk for team in teams.values() for player in team]
    _check_organizer_change(account, match=match, new_player_ids=new_player_ids)
    corrected = _organizer_correction(match, account, payload, teams, as_organizer=True)
    return match_out(_loaded(corrected, account), account)


@organizer_router.post(
    "/matches/{code}/void",
    response=_CHANGE_RESPONSES,
    operation_id="void_event_match",
    openapi_extra=_ORGANIZER_VOID_OPENAPI,
)
def void_event_match(
    request: HttpRequest, code: MatchCode, payload: MatchVoidIn
) -> MatchOut:
    """Void a match of your Event. It stops counting at once.

    For a member, either role, of the verified organizer that runs the
    match's Event, with two-factor authentication, once the organizer's
    trial has ended, for a match not recorded during it, and until 30
    days after the Event's end date (UTC). You may change a match you
    played in, except one that is disputed or whose dispute was settled:
    that is for another member, and you get 404 as for an unknown code. A
    withdrawn dispute does not count. A pending, confirmed, or disputed match may be voided. The
    reason is required and is kept in the match's audit log, which cannot
    be erased, so do not name a player in it. Each player whose account
    is active gets the void notice: an email and an in-app notification,
    and a push where the player turned it on. For 30 days after the void,
    a player of the match can dispute it (``dispute_match_void``), unless
    the void settled a dispute of the match; it stays voided meanwhile.
    Refusals: 403
    reauthentication_required when the session's latest two-factor step
    is older than a few minutes, before any lookup: confirm through
    auth/2fa/reauthenticate or auth/webauthn/reauthenticate, then retry; 404
    for anyone else, a match with no Event, or an unknown code; 409
    organizer_trial; 409 change_window_closed; 409 conflict for a voided
    match; 422 for a missing or bad reason.
    """
    account = request_account(request)
    # Before the match lookup, so every well-formed code gets one answer.
    require_step_up(request)
    match = get_by_public_code(Match.objects.all(), code)
    _check_organizer_change(account, match=match)
    try:
        with transaction.atomic():
            workflow.void_match(
                match, actor=account, reason=payload.reason, as_organizer=True
            )
    except MatchActionDenied:
        raise Http404 from None
    return match_out(_loaded(match, account), account)


# An Organizer's void of a whole results file (#761).

_RESULTS_FILE_VOID_OPENAPI = conflict_responses(
    ConflictCode.CHANGE_WINDOW_CLOSED,
    ConflictCode.CONFLICT,
    extra={
        "responses": {
            403: {
                "description": (
                    f"{_STEP_UP_403} Also a signed-in browser session request "
                    "without a valid CSRF token. A caller who may not manage "
                    "this file's Event gets 404, as for an unknown code."
                )
            }
        }
    },
)


def _managed_results_file(account: "_User", code: str) -> ResultsFile:
    """The Results File, whoever uploaded it, for a member
    ``can_manage_events`` allows on its Event's Organizer; anyone else gets
    the same 404 as an unknown code. The raw file and the report are not
    loaded."""
    results_file = get_by_public_code(
        ResultsFile.objects.select_related("submission_batch__event").defer(
            "content", "report"
        ),
        code,
    )
    event = results_file.submission_batch.event
    if event is None or not can_manage_events(account, event.organizer_id):
        raise Http404
    return results_file


@organizer_router.post(
    "/results-files/{code}/void",
    response={
        202: ResultsFileVoidOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="void_results_file",
    openapi_extra=_RESULTS_FILE_VOID_OPENAPI,
)
def void_results_file(
    request: HttpRequest, code: ResultsFileCode, payload: ResultsFileVoidIn
) -> Status[ResultsFileVoidOut]:
    """Void every match a results file of your Event recorded.

    Use it when the wrong file was uploaded. For a member, either role, of
    the verified organizer that runs the Event, with two-factor
    authentication, whoever uploaded the file, until 30 days after the
    Event's end date (UTC). The work runs in the background: the response
    is 202, and get_results_file_void shows how far it is. Wait until its
    status is finished before you upload the corrected file: until then a
    row that repeats a match not voided yet is a duplicate. A file that is
    still being read stops first, with the error voided, and records no
    more rows.

    A match played more than 30 days before the new upload (UTC) cannot be
    recorded again: its row fails there with `too_old`, though the void
    succeeds. Correct such a match with correct_event_match instead of
    voiding the file. That is not possible during the organizer's trial,
    or for a match recorded during it.

    Each match is voided under the rules of void_event_match, and one you
    may not void is left as it is and counted as refused. That is a match
    you played in that is disputed or whose dispute was settled: another
    member can void it. During the organizer's trial, and for a match
    recorded during it, only a pending match is voided: one the players
    confirmed or disputed is refused. A disputed match that you may void
    is settled as voided.

    Only the matches the file itself recorded are voided. When one was
    corrected before, or a disputed void was restored, the match that
    replaced it keeps counting and is listed in corrected_matches: void it
    with void_event_match if it is wrong too.

    The reason is required and is kept in the audit log of each match,
    which cannot be erased, so do not name a player in it. When the void
    has finished, each player whose account is active hears about it once
    for all their matches in the file: one email, and one push where the
    player turned it on, with an in-app notification for each match. For
    30 days a player can dispute the void of a match
    (dispute_match_void), unless it settled a dispute of the match. Nobody
    can settle such a dispute for a match recorded during the organizer's
    trial, so its void stands. Refusals: 403 reauthentication_required when the session's latest
    two-factor step is older than a few minutes, before any lookup:
    confirm through auth/2fa/reauthenticate or
    auth/webauthn/reauthenticate, then retry; 404 for anyone else or an
    unknown code; 409 change_window_closed; 409 conflict while an earlier
    void of this file is still running; 422 for a missing or bad reason.
    """
    account = request_account(request)
    # Before the file lookup, so every well-formed code gets one answer.
    require_step_up(request)
    results_file = _managed_results_file(account, code)
    try:
        with transaction.atomic():
            run = workflow.start_results_file_void(
                results_file, actor=account, reason=payload.reason
            )
            queue_bulk_void(run)
    except MatchActionDenied:
        raise Http404 from None
    except results_files.ChangeWindowClosed:
        raise Conflict(ConflictCode.CHANGE_WINDOW_CLOSED, WINDOW_MESSAGE) from None
    return Status(202, results_file_void_out(results_file, run))


@organizer_router.get(
    "/results-files/{code}/void",
    response={200: ResultsFileVoidOut, 404: ErrorResponse},
    operation_id="get_results_file_void",
)
def get_results_file_void(
    request: HttpRequest, code: ResultsFileCode
) -> ResultsFileVoidOut:
    """How far the void of a results file of your Event is.

    The latest void_results_file of the file, by any member. status is
    running until every match has been handled, then finished. Each match
    is counted once: voided, already_voided, or refused, and total is how
    many there are. corrected_matches lists the matches that replaced a
    voided one of the file and still stand, in the order of the file.

    For a member, either role, of the verified organizer that runs the
    Event, with two-factor authentication. It needs no recent two-factor
    step and works after the change window too. Anyone else gets 404, as
    for an unknown code, and so does a file no member has voided.
    """
    account = request_account(request)
    results_file = _managed_results_file(account, code)
    run = (
        BulkVoidRun.objects.filter(
            scope=BulkVoidScope.ORGANIZER,
            submission_batch_id=results_file.submission_batch_id,
        )
        .order_by("-pk")
        .first()
    )
    if run is None:
        raise Http404
    return results_file_void_out(results_file, run)


# Partner match endpoints (#32), mounted at /api/v1/partner/.

partner_router = Router(tags=["partner"])

_PARTNER_SUBMIT_RESPONSES = {
    200: SubmittedMatchOut,
    201: SubmittedMatchOut,
    403: ErrorResponse,
    409: ErrorResponse,
}
_PARTNER_SUBMIT_OPENAPI = {
    "responses": {
        403: {
            "description": (
                "Code `forbidden`: your application may not submit a match for "
                "this Event, or with this Club, or, with no Event, is not "
                "approved to submit matches directly or names a Club that has "
                "not granted your application or is not available now, because "
                "an OPEN moderator took its page down. A match for an Event "
                "whose own Club is not available gets it too. The message "
                "never says which rule refused it."
            )
        }
    }
}


@partner_router.post(
    "/matches",
    response=_PARTNER_SUBMIT_RESPONSES,
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    throttle=partner_throttle,
    operation_id="submit_partner_match",
    openapi_extra=conflict_responses(
        ConflictCode.DUPLICATE_MATCH, extra=_PARTNER_SUBMIT_OPENAPI
    ),
)
def submit_partner_match(
    request: HttpRequest, payload: MatchSubmissionIn
) -> Status[SubmittedMatchOut]:
    """Submit one match in the open submission format, version 1.

    A new match answers 201. Its status is `confirmed`, or `pending` while
    the Event's Organizer is in its trial period. An application approved
    to submit matches directly may leave out `event` and label the match
    with `match_type` instead. Such a match may name a `club` only while
    that Club grants your application: a Club admin adds the grant. A Club that
    is not available now, because an OPEN moderator took its page down, is
    refused as if it had not granted you, and its grant works again once its
    page is back. It is
    `confirmed`, or, while your application is in its trial period,
    `pending` until a player on each team confirms it or an OPEN
    moderator releases it. After your trial period it is still `pending`
    when it repeats a result that its players decide: a match of yours
    that was recorded `pending` for them, or a match that is disputed now,
    or was voided, with a dispute that was never withdrawn. The second
    kind is a match of yours, or one the players reported that your
    submission confirmed, with or without an Event. A match repeats
    it with the same players on the same date, or with the same teams and
    scores at most 30 days apart, also after that match was voided. Only
    a player on each team can confirm such a match: a moderator releases
    only matches recorded during your trial period.

    The same two teams can play more than once on one day. Two matches
    you send with different `external_id` values are two matches, also
    with the same scores. So give each match one `external_id`, store it
    before you send, and retry with the same one: a retry with a new one
    counts the match twice. A match another organizer or application
    already sent with the same teams, date, and scores is a 409. So is
    one of your own while your earlier match with those scores is
    disputed, and no `external_id` clears a match against a disputed one:
    with other scores it is held.

    When the players reported the same match themselves and it is still
    unconfirmed, your match is recorded beside their report and counts;
    the report never counts as well. With an Event, it is the 409 instead
    while the Event's Organizer is in its trial period. With no Event, it
    is the 409 instead while your application is in its trial period, when your
    match repeats a match as above, or when the report is disputed now or
    replaced a disputed one. A 200 answers only a match the players
    reported that an earlier submission of yours confirmed, under an
    older rule: it is returned as stored, with an empty `external_id`,
    no Event, and its players' team order, and the reads do not list it.

    The checks run in this order: the body, then the Event (an unknown
    Event is a 422 on `body.event`, and nothing else is checked), then
    your application's authority for that Event (403 before any player,
    Club, or platform player ID is looked up), then the players and the
    Club (422), then the match itself (403, 422, or 409). With no Event,
    the Event step is skipped, and the authority check is your
    application's approval to submit directly and, when the match names
    a `club`, that Club's grant to your application. Without either, it is the
    same 403, also for a Club code that does not exist and for a Club that is
    not available now, because an OPEN moderator took its page down. A
    platform player ID then finds only a player who linked it through Log
    in with OPEN. A repeated `external_id` is a 409 that names the earlier
    match. A match sent again more than 30 days after it was played (UTC)
    gets 422 `too_old` instead of a 200 or a 409,
    recorded or not: list your matches by `external_id` to see whether
    it was recorded. The list leaves out a match the players reported
    themselves that your submission confirmed (the 200).
    """
    application = partner_application(request)
    submitted = submit_partner_submission(
        application,
        payload,
        resolver=lambda: platform_player_resolver(application),
        prefix="body",
    )
    resolved, recorded = submitted.resolved, submitted.recorded
    match = partner_matches(application).get(pk=recorded.match.pk)
    (out,) = partner_matches_out(
        application,
        [match],
        # None for a direct match: its own, with no Organizer (#555).
        organizer_id=(
            resolved.event.organizer_id if resolved.event is not None else None
        ),
        show_correction=False,
    )
    return Status(201 if recorded.created else 200, out)


_BULK_DESCRIPTION_RESPONSES = {
    200: {
        "description": (
            "Each match is listed in `succeeded` (your external ID and the new "
            "match's OPEN Code) or in `failed` (your external ID, null when the "
            "item has none that passes the `external_id` rules, and the error "
            "body the single endpoint returns for that match, with field paths "
            "under `body.matches.<index>`), both in request order."
        )
    },
}


# Before ``/matches/{code}``: Django matches paths in order, and that path
# would take ``bulk`` as a code and answer this POST with 405.
@partner_router.post(
    "/matches/bulk",
    response={200: PartnerBulkSubmissionOut},
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    throttle=partner_throttle,
    operation_id="submit_partner_matches_bulk",
    exclude_unset=True,
    openapi_extra={"responses": _BULK_DESCRIPTION_RESPONSES},
)
def submit_partner_matches_bulk(
    request: HttpRequest, payload: PartnerBulkSubmissionIn
) -> dict[str, object]:
    """Submit from 1 to 100 matches in one request, each in the open
    submission format, version 1.

    Each match is checked and recorded on its own, in request order, with
    the single endpoint's checks in the same order (the Event, your
    application's authority for it, or with no Event your approval to
    submit directly and, for a match that names a Club, that Club's grant
    to your application, before any player is looked up, the players and
    Club, then the match), and each recorded in its own transaction. It is
    never all or nothing: one invalid match fails only itself, and the
    others are still recorded. The answer is 200 with a `succeeded` and a
    `failed` list. An empty list or more than 100 matches is a 422 on
    `body.matches`, and nothing is checked or recorded.

    A repeated `external_id`, from an earlier request or earlier in this
    one, fails with `duplicate_match` and names the earlier match, so
    sending the same request again records nothing new and lists every
    match as a duplicate. The exception is a match played more than 30
    days ago (UTC) by then: it fails with `too_old`, recorded or not, so
    list it by external ID. A match the players also reported themselves
    is recorded or refused as the single endpoint would. A
    match with no Event gets the status the single endpoint gives it.
    The matches one request records form one batch, and each player gets
    one notice for the whole batch. The request counts once against your
    application's rate limit. Rating updates run after the request, not
    in it. To re-check a request's matches later, list them by external
    ID (`GET /api/v1/partner/matches`).
    """
    application = partner_application(request)
    result = submit_partner_bulk(
        application,
        payload.matches,
        resolver=shared_resolver(lambda: platform_player_resolver(application)),
    )
    # The answer is a 200, so the counters cannot see these (#808).
    note_failures(request, result.failed)
    # With ``exclude_unset``, a failure item without an earlier match's
    # code has no ``existing_code`` key, as in ``ErrorResponse``.
    return result.model_dump(exclude_unset=True)


_CHECK_DESCRIPTION_RESPONSES = {
    200: {
        "description": (
            "Each match is listed in `passed` (your external ID) or in `failed` "
            "(your external ID, null when the item has none that passes the "
            "`external_id` rules, and the error body the bulk endpoint gives "
            "that match, with field paths under `body.matches.<index>`), both "
            "in request order. Nothing is recorded."
        )
    },
}


# Before ``/matches/{code}``, like the bulk submission.
@partner_router.post(
    "/matches/bulk/check",
    response={200: PartnerBulkCheckOut},
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    throttle=partner_throttle,
    operation_id="check_partner_matches_bulk",
    exclude_unset=True,
    openapi_extra={"responses": _CHECK_DESCRIPTION_RESPONSES},
)
def check_partner_matches_bulk(
    request: HttpRequest, payload: PartnerBulkSubmissionIn
) -> dict[str, object]:
    """Check from 1 to 100 matches without submitting them: the body of
    `POST /api/v1/partner/matches/bulk`, answered with what that request
    would do now.

    Each match runs the bulk endpoint's checks in the same order (the
    Event, your application's authority for it, or with no Event your
    approval to submit directly and, for a match that names a Club, that
    Club's grant to your application, before any player is looked up, the
    players and Club, the match rules, then the duplicates), and nothing
    is recorded. The answer is 200 with a
    `passed` and a `failed` list; each failure has the bulk endpoint's
    error body for that match. An empty list or more than 100 matches is
    a 422 on `body.matches`.

    A match that repeats the `external_id` of an earlier match in this
    request that passed fails as it would in the bulk request, but
    without `existing_code`: that match is not recorded yet, so it has no
    code. Two matches with different `external_id` values both pass, also
    with the same teams, date, and scores. A match that another sender's
    match with other scores would hold passes, as the bulk request
    records it.

    A pass is advisory. The Ledger, the Organizer's verification and
    grants, your approval to submit directly, a Club's grant to your
    application, whether a Club is available, platform player links, Event
    dates, and players can
    change between the check and the submission, and another submission
    can land first, so the submission's own answer is the one that counts.
    The check counts once against your application's rate limit, like a
    submission.
    """
    application = partner_application(request)
    result = check_partner_bulk(
        application,
        payload.matches,
        resolver=shared_resolver(lambda: platform_player_resolver(application)),
    )
    # With ``exclude_unset``, a failure item without an earlier match's
    # code has no ``existing_code`` key, as in ``ErrorResponse``.
    return result.model_dump(exclude_unset=True)


@partner_router.get(
    "/matches/{code}",
    response={200: SubmittedMatchOut, 404: ErrorResponse},
    auth=PartnerAuth(scopes=[Scope.MATCHES_READ]),
    throttle=partner_throttle,
    operation_id="get_partner_match",
)
def get_partner_match(request: HttpRequest, code: MatchCode) -> SubmittedMatchOut:
    """One match your application submitted, by its OPEN Code, in any
    status.

    `status` and `held` are read now, so a match disputed, held, or
    voided after you submitted it shows that. A voided match names its
    `correction` when your application submitted that correction too. A
    match your application submitted with no Event shows `event` null,
    and stays readable after your approval to submit directly ends.
    Another application's match, any other match, a match for an Event
    whose Organizer no longer owns or grants your application, and an
    unknown code all get the same 404. A grant given again restores the
    read.
    """
    application = partner_application(request)
    match = get_by_public_code(own_matches(application), code)
    (out,) = partner_matches_out(application, [match])
    return out


_REASON_FIELD = "body.reason"


def _reason_error(error: ValueError) -> MatchValidationError:
    """A refused or missing reason as a 422 on ``body.reason``, with the
    workflow's fixed text."""
    if isinstance(error, workflow.ReasonRequired):
        code = "reason_required"
    else:
        code = "reason_refused"
    return MatchValidationError([MatchIssue(_REASON_FIELD, code, str(error))])


def _changeable_match(application: "PartnerApplication", code: str) -> Match:
    """The application's own match it may still change, else the
    unknown-code 404.

    Only a match the application submitted, whose Event's Organizer still
    owns or grants it (``own_matches``) and is verified
    (``can_submit_for_event``), or its own direct match with no Event
    (#555, ADR 0128) while it has direct authority now
    (``can_change_match``: a direct label, ``has_direct_authority``; the
    read stays, decision D5). A Club that removed its grant, or is taken down
    (#888), refuses the correction and the vouch in the workflow (#556), never
    the void.
    Checked before any body field is read. The workflow checks again under its locks.
    """
    match = get_by_public_code(own_matches(application), code)
    if match.event is None:
        if not can_change_match(application, match):
            raise Http404
    elif not can_submit_for_event(application, match.event):
        raise Http404
    return match


def _corrected_start_time(
    payload: PartnerMatchCorrectionIn, match: Match
) -> tuple[datetime | None, int | None]:
    """The start time and UTC offset of a partner's correction: the given
    one, else the stored one while the date stays, else none (ADR 0179).
    Null is the same as left out, so it never clears a stored time."""
    if payload.played_at is not None:
        return payload.played_at, offset_minutes(payload.played_at)
    if payload.played_on == match.played_on:
        return match.played_at, match.played_at_utc_offset
    return None, None


_PARTNER_CHANGE_RESPONSES = {
    200: SubmittedMatchOut,
    404: ErrorResponse,
    409: ErrorResponse,
}


@partner_router.patch(
    "/matches/{code}",
    response=_PARTNER_CHANGE_RESPONSES,
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    throttle=partner_throttle,
    operation_id="update_partner_match",
    openapi_extra=conflict_responses(
        ConflictCode.CONFLICT, ConflictCode.DUPLICATE_MATCH
    ),
)
def update_partner_match(
    request: HttpRequest, code: MatchCode, payload: PartnerMatchCorrectionIn
) -> SubmittedMatchOut:
    """Correct a match your application submitted.

    OPEN never edits a match in place. The match is voided and a
    correction is recorded with a new OPEN Code, which this answers with.
    The old match then names it as its `correction`. The correction keeps
    the match's `external_id`, Event, and Club, and, for a match with no
    Event, its `match_type`. The correction of a match with no Event is
    `pending` when the old match was, when the old match was disputed or
    recorded for its players to decide, or when the corrected match
    repeats one its players decide (see `submit_partner_match`), and
    `confirmed` otherwise. A `pending` correction of a match with no Event
    counts only once a player on each team confirms it. Give the date,
    format, and games whole. A team left out keeps the match's players on that
    team, including a player OPEN no longer shares with you (shown with a
    null `code`). A location, scoring type, game target, or label left out
    keeps the match's value, and a missing best-of is inferred from the
    games. A start time left out is kept while the date stays the same, and
    cleared when it changes. The correction is checked like a new submission: invalid scores
    get 422, and a correction that repeats another match gets 409.

    A disputed match is corrected only with a `reason`, which is kept in
    the match's audit log and cannot be erased, so do not name a player in
    it. The correction of a disputed match is confirmed for a match with an
    Event, and waits for the players for one with no Event. While the
    Event's Organizer is in its
    trial period, or for a match recorded during it, a disputed match gets
    409: the players settle it. Any other match takes no reason (422). A
    voided match gets 409. While your application is in its trial period,
    every match with no Event gets 409, whatever its status: its players
    confirm or dispute it. Another application's match, a match for an
    Event whose Organizer no longer owns or grants your application, or
    is no longer verified, a match with no Event after your approval to
    submit directly ends, and an unknown code all get the same 404. So
    does a correction of a match whose Club, or whose Event's Club, has
    since removed its grant to the Organizer, and, for a match with no
    Event, of a match whose Club has since removed its grant to your
    application. A Club that is not available now, because an OPEN moderator
    took its page down, counts as one that removed its grant, until its page is
    back.
    """
    application = partner_application(request)
    match = _changeable_match(application, code)
    if match.status == MatchStatus.VOIDED:
        # Before any player is resolved: a voided match never changes.
        raise workflow.MatchStateError
    if match.event is None and in_direct_trial(application):
        # In its trial an application changes none of its direct matches
        # (#558). Before any player is resolved too.
        raise workflow.MatchStateError
    if match.status == MatchStatus.DISPUTED and not (
        settles_dispute(application, match)
        or settles_direct_dispute(application, match)
    ):
        # Only the Organizer level settles an Event match's dispute; during
        # the Organizer's trial the players do (ADR 0064). Out of its own
        # trial the application corrects its disputed direct match (#558).
        # Checked before the players are resolved and before the reason
        # rule, as the void does. An application has no Player, so the new
        # teams cannot change the answer; edit_match checks again with them.
        raise workflow.MatchStateError
    try:
        resolved = resolve_correction(
            payload,
            match,
            resolve_platform_player=platform_player_resolver(application),
        )
    except MatchValidationError as error:
        raise located(error, "body") from None
    played_at, played_at_utc_offset = _corrected_start_time(payload, match)
    try:
        with transaction.atomic():
            corrected = workflow.edit_match(
                match,
                actor=application,
                reason=payload.reason or "",
                format=payload.format,
                team_a=resolved.team_a,
                team_b=resolved.team_b,
                games=[(game.team_a, game.team_b) for game in payload.games],
                played_on=payload.played_on,
                best_of=payload.best_of,
                # A setting left out is the stored match's, not the default
                # for a new match. best_of is inferred as usual.
                game_target=(
                    payload.game_target
                    if payload.game_target is not None
                    else match.game_target
                ),
                scoring_type=(
                    payload.scoring_type
                    if payload.scoring_type is not None
                    else match.scoring_type
                ),
                win_by=payload.win_by if payload.win_by is not None else match.win_by,
                score_cap=_kept_score_cap(payload, match),
                played_at=played_at,
                played_at_utc_offset=played_at_utc_offset,
                location=(
                    payload.location if payload.location is not None else match.location
                ),
                event_label=(
                    payload.event_label
                    if payload.event_label is not None
                    else match.event_label
                ),
                bracket_label=(
                    payload.bracket_label
                    if payload.bracket_label is not None
                    else match.bracket_label
                ),
                sequence=match.sequence,
            )
    except MatchActionDenied:
        raise Http404 from None
    except (workflow.ReasonRefused, workflow.ReasonRequired) as error:
        raise _reason_error(error) from None
    except MatchValidationError as error:
        # Every issue under body, as the submission does.
        raise located(error, "body") from None
    loaded = partner_matches(application).get(pk=corrected.pk)
    (out,) = partner_matches_out(application, [loaded])
    return out


@partner_router.delete(
    "/matches/{code}",
    response={204: None, 404: ErrorResponse, 409: ErrorResponse},
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    throttle=partner_throttle,
    operation_id="void_partner_match",
    openapi_extra=conflict_responses(ConflictCode.CONFLICT),
)
def void_partner_match(
    request: HttpRequest,
    code: MatchCode,
    payload: PartnerMatchVoidIn | None = None,
) -> Status[None]:
    """Void a match your application submitted. Answers 204.

    The match stays in OPEN as voided, and a read of its code shows that;
    it no longer counts. The body is optional. A disputed match is voided
    only with a `reason` in a JSON body (`{"reason": "..."}`), which is
    kept in the match's audit log and cannot be erased, so do not name a
    player in it. While the Event's Organizer is in its trial period, or
    for a match recorded during it, a disputed match gets 409: the players
    settle it. While your application is in its trial period, every match
    with no Event gets 409, whatever its status. Any other
    match takes no reason (422). A voided match gets 409. Voiding a match
    its players decide and sending it again does not confirm it: the new
    one is `pending` until a player on each team confirms it (see
    `submit_partner_match`). Another
    application's match, a match for an Event whose Organizer no longer
    owns or grants your application, or is no longer verified, a match
    with no Event after your approval to submit directly ends, and an
    unknown code all get the same 404.
    """
    application = partner_application(request)
    match = _changeable_match(application, code)
    reason = payload.reason if payload is not None and payload.reason else ""
    try:
        with transaction.atomic():
            workflow.void_match(match, actor=application, reason=reason)
    except MatchActionDenied:
        raise Http404 from None
    except (workflow.ReasonRefused, workflow.ReasonRequired) as error:
        raise _reason_error(error) from None
    return Status(204, None)


@partner_router.post(
    "/matches/{code}/vouch",
    response=_PARTNER_CHANGE_RESPONSES,
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    throttle=partner_throttle,
    operation_id="vouch_for_partner_match",
    openapi_extra=conflict_responses(ConflictCode.CONFLICT),
)
def vouch_for_partner_match(request: HttpRequest, code: MatchCode) -> SubmittedMatchOut:
    """Vouch that a held match your application sent is not a duplicate.

    Only for a match with no Event. A match with the same teams and date
    as another, with other scores, is `held`: neither counts until each is
    vouched for. Your vouch covers your match. The other match needs its
    own, from its players, its organizer, or the application that sent it.
    Once both have one, each counts again once it is confirmed and nothing
    else holds it. The response is your match only: the other one is never
    named. A vouch cannot be undone. Vouching again records nothing new
    unless another hold has opened on the match since.

    Your players may vouch for the match too. Only they may while your
    application is in its trial period, and for a match that waited for
    its players when it was recorded: those get 409. So do a voided match
    and one that no other match may repeat. You may vouch before your match
    is `held`, while the other one is a player's report that the other team
    has not confirmed. When that report has the same scores, it is your
    match told again: it never holds yours, and a vouch is a 409. A match
    with an Event, another application's
    match, a match after your approval to submit directly ends, a match whose
    Club has since removed its grant to your application, or is not available
    now because an OPEN moderator took its page down (its players still may),
    and an unknown code all get the same 404.
    """
    application = partner_application(request)
    match = _changeable_match(application, code)
    if match.event is not None:
        # Its Organizer's members vouch for it (#270).
        raise Http404
    if match.application_trial or in_direct_trial(application):
        # The app may read this match, so it learns why: the players
        # decide. The service refuses both too.
        raise workflow.MatchStateError
    try:
        with transaction.atomic():
            workflow.vouch_for_match(match, actor=application)
    except MatchActionDenied:
        raise Http404 from None
    loaded = partner_matches(application).get(pk=match.pk)
    (out,) = partner_matches_out(application, [loaded])
    return out


# The list's filters are separate query parameters, not one schema, so a
# refused value is reported at its own name (``query.status.1``), like
# every other query parameter.
_EXTERNAL_ID_DESCRIPTION = (
    "Your external IDs. Repeat it, up to "
    f"{PARTNER_EXTERNAL_ID_FILTER_MAX} times, to list the matches with any "
    "of them, voided ones and their corrections included. The request line "
    f"(method, path, query, and version) must fit in {REQUEST_LINE_MAX} "
    "bytes, or the server answers 414 before OPEN reads it. That fits "
    f"{PARTNER_EXTERNAL_ID_FILTER_MAX} external IDs of up to "
    f"{EXTERNAL_ID_FILTER_ID_LENGTH} characters that need no percent "
    "encoding. Longer IDs fit fewer per request: split the check into "
    "several reads."
)
_STATUS_DESCRIPTION = (
    "A match status: pending, confirmed, disputed, or voided. Repeat it to "
    "list matches in any of several statuses."
)
_HELD_DESCRIPTION = (
    "true lists only matches a possible duplicate holds from counting, "
    "false only matches none holds. A voided match is never held."
)
_EXTERNAL_ID_QUERY = QueryParam(None, description=_EXTERNAL_ID_DESCRIPTION)
_STATUS_QUERY = QueryParam(None, description=_STATUS_DESCRIPTION)
_HELD_QUERY = QueryParam(None, description=_HELD_DESCRIPTION)


@partner_router.get(
    "/matches",
    response={200: list[SubmittedMatchOut]},
    auth=PartnerAuth(scopes=[Scope.MATCHES_READ]),
    throttle=partner_throttle,
    operation_id="list_partner_matches",
)
@paginate(PartnerMatchPagination)
def list_partner_matches(
    request: HttpRequest,
    external_id: ExternalIdFilter = _EXTERNAL_ID_QUERY,
    status: list[PartnerMatchStatus] | None = _STATUS_QUERY,
    held: bool | None = _HELD_QUERY,
) -> QuerySet[Match]:
    """The matches your application submitted, newest first, in any
    status.

    Filter by your external IDs, by status, and by whether a possible
    duplicate holds the match. Each list filter may be repeated
    (`?status=pending&status=disputed`), and a match with any of its
    values is listed. Different filters combine: a match must pass each
    one given. Only your application's own submissions are listed, and
    only while the Event's Organizer owns or grants your application,
    or, for a match with no Event, also after your approval to submit
    directly ends: a match the players reported themselves that your
    submission once confirmed is not one.
    """
    check_external_id_count(external_id)
    application = partner_application(request)
    matches = own_matches(application)
    if external_id:
        matches = matches.filter(external_id__in=external_id)
    if status:
        matches = matches.filter(status__in=status)
    if held is not None:
        matches = filter_held(matches, held=held)
    return matches
