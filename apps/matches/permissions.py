"""Who may create a Match, and who may change one (#79).

This is a security-sensitive area (CLAUDE.md, hard rule 8): these rules
decide who may put a match in the ledger and who may change one.

An actor is an Account or a Partner Application. An Account counts only
when it is saved and active. An application counts only when it is
approved and neither suspended nor revoked (#29), and, while still
marked ``is_sandbox``, only in a sandbox deployment (``OPEN_SANDBOX``,
#74, ADR 0114). Scopes (#28) are not checked here.
Anything else (an anonymous user, another type) is refused.

A verified Organizer is a trusted submitter (ADR 0021, amending ADR
0012), and so is an approved application with direct authority, for
matches with no Event (ADR 0128, #555, below). Event authority over an
Event:

- an Account that is a member (either role) of the Event's Organizer,
  while that Organizer is verified, the Account has MFA, and no New
  Member Hold applies to the member (below);
- an application that the Event's Organizer owns, or that the Organizer
  granted an Organizer Application Grant, while that Organizer is
  verified.

Organizer authority needs MFA (issue #99, ADR 0043): a member's Account
acts for its Organizer only while it has a method
(``apps.accounts.mfa.has_mfa``, TOTP or a passkey; recovery codes
alone do not count). Every Account rule that grants Organizer authority reads
membership through ``_account_acts_for``, which checks it:
``can_create_match`` for a match with an Event, ``can_change_match``,
``can_manage_events``, ``can_confirm_as_organizer``, ``settles_dispute``
(through the last two), and ``vouch_level``'s Organizer level (through
``settles_dispute``). The queries that mirror these rules,
``apps.matches.workflow.organizer_disputes`` and ``vouchable_holds`` and
the notice recipients in ``apps.matches.notices``, filter the same way.
A self-submission needs no MFA, and applications are not affected.

A member who joined a verified Organizer by invite has no Organizer
authority until its New Member Hold ends (#232, ADR 0057).
``_account_acts_for`` and the mirroring queries add
``apps.clubs.models.not_held()``.

A Club Role gives no authority to submit or change a match.

Club consent: a match with an Event that names a Club, or whose Event
names one, needs a Club Organizer Grant from each such Club to the Event's
Organizer. The grant is consent, not trust: the Organizer must still be
verified. A taken-down Club's grants, of either kind, give no consent until it
is put back (#888). Both Clubs are read from the database (the Event's by the
Event's id). A direct match that names a Club needs that Club's Club
Application Grant to the application instead (#556,
``club_grants_application``). It gives an application with direct
authority that one right, and nothing on a match with an Event.

Self-submission, for a match with no Event and no Club (decision F1): an
Account whose Player plays in the match. An application may never
self-submit.

Direct authority (ADR 0128, #554, #555): ``has_direct_authority``, an
application that may act now, with a completed direct submission
approval and a stored Scope Set that holds ``matches:write``. Such an
application records a direct match: no Event, an application submitter
(``apps.matches.models.direct_match_q``), and the app's label as its
type. It reads its own direct matches (``partner_readable``) even after
its direct authority ends, and changes or voids one only while it has
direct authority and is out of its trial (``in_direct_trial``, #558). What
puts a result under a Club's name needs the Club's grant each time: a new
match, a correction, the application's vouch, and a moderator's release of
its trial match. A void files nothing under the Club's name, so the
application voids a match that names a Club also after the Club removed
its grant. The players' actions and the application's reads never need it.

``can_create_match`` needs event authority and club consent for a match
with an Event. ``can_submit_for_event`` is event authority alone, which
the partner match endpoints (#32) check before they resolve a
submission's codes; ``can_submit_direct`` is its counterpart for a match
with no Event. A match with no Event needs direct authority from an
application, and the Club's grant when it names one (#556), or
self-submission from an Account, which never names a Club.

``can_manage_events`` decides who may create, change, and delete an
Organizer's Events through the API (#125): an Account that is a member
(either role) of that Organizer while it is verified, the same Account
rule as event authority. An application may not.

``can_change_match`` decides who may edit one match (``edit_match``); the
edit voids the old match as part of the correction. On its own it lets
no one void a match (#327). ``can_void_match`` decides who may void one
match that is not disputed (``workflow.void_match``, #33): an actor
``can_change_match`` allows that has event authority over the match's
Event now, and, for an Account, no Player in the match's correction
chain. A disputed Match is voided only by ``resolve_dispute`` (which
``void_match`` calls for one), ``edit_match``, expiry, or the bulk void,
and an Organizer settling it needs ``settles_dispute`` and a reason. An
application may change only a match it submitted, while it is approved
and has event authority over the stored match's Event now: removing its
Organizer Application Grant, or unverifying the Organizer, ends the right
(ADR 0118, amending ADR 0021). For its own direct match (no Event) it
needs direct authority now instead (ADR 0128); it never changes a match with
no Event that another submitter sent.
An Account may change a match whose Event's verified Organizer it is a
member of. A Club admin, a self-submitter, a participant, and a
moderator (as such) may not. An edit also needs ``can_create_match`` for
the corrected match.

The confirmation workflow (#26, ``apps.matches.workflow``) adds:

- ``participant_player``: the actor's Player when the actor is an active
  Account whose Player plays in the match. A participant may confirm or
  dispute it. The first-party API also uses it to decide who may read one
  match (``get_match``).
- ``can_confirm_as_organizer``: event authority over the stored match's
  Event (as above, a granted application included). Such an actor's
  confirmation confirms a pending match alone. Never for a trial match
  (``Match.organizer_trial``) or while the Organizer is in its trial
  (#371, ADR 0064), which also refuses ``settles_dispute`` and the
  Organizer level of ``vouch_level`` for those matches. ``record_match``'s
  duplicate path confirms one too, for a submission with no external id
  (so a member's single match, #712), except for an Organizer in its trial,
  a pending trial match, a pending direct match (ADR 0128, #555), or an
  Account that plays in a match whose chain had a settled dispute
  (``settled_own_dispute``, #596, ADR 0130): a permitted submitter of a match with
  an Event, so one with event authority and the Clubs' consent, whose
  exact duplicate matches a pending match confirms it (ADR 0013, ADR
  0021), except in a Submission Batch (ADR 0036). Any other trusted match
  is recorded beside a player's unconfirmed report (ADR 0148).
- ``settles_dispute``: the Event's verified Organizer settling a dispute
  (ADR 0034): an actor ``can_change_match`` allows that also passes
  ``can_confirm_as_organizer``, and, for an Account, has no Player in the
  match's correction chain or, for a correction, in the new teams. Such an actor resolves a
  dispute or corrects a disputed match, with a required reason. A match
  with no Event, a trial match, and any match of an Organizer in its
  trial have no Organizer level.
- ``settles_direct_dispute``: the application that submitted a direct
  match ending its dispute by voiding or correcting it, with a required
  reason, only out of its trial (#558). It never confirms one.
  A correction also needs the grant of a Club the match names (#556).
- ``can_correct_as_player`` and ``corrects_as_player``: a participant
  correcting a self-reported match (no Event, no Club, type
  ``self_reported``, so never a direct match, #555) with the same two
  teams, in either order (#267). The correction is pending until the
  other team confirms it. A player never corrects a match with an Event,
  and never changes who played. The match's status is checked by
  ``edit_match``, not here.
- ``vouch_level``: the level at which an actor vouches for a match held
  by a possible duplicate flag (ADR 0034, #270). An Event match is
  vouched for by its Event's verified Organizer, with the actors and
  conflict rule of ``settles_dispute`` (``VouchLevel.ORGANIZER``). A
  self-reported match, and a trial match (#371), are vouched for by
  their players (``participant_player``, ``VouchLevel.PLAYER``), and so is
  a direct match, with or without a Club (#555). The application that
  submitted a direct match vouches for it too (``ORGANIZER``, #558), out
  of its trial, never for a trial match, and for one with a Club only
  while the Club grants it (#556); that one vouch covers the match's whole
  side (``direct_app_vouch_q``). A legacy club-only match, which an
  Account submitted, and an Event match whose Organizer is not verified,
  have no level: nobody vouches for them.
- ``settles_void_dispute``: who settles the players' dispute of a void the
  Event's Organizer made itself (#586, ADR 0131): ``settles_dispute``'s
  rule, for a member only. ``organizer_voided_at`` says which void that
  is, and ``void_disputable_until`` until when it may be disputed.
- ``is_moderator``: an active Account with the ``matches.moderate_match``
  permission. A moderator's only match actions are the bulk void
  (``void_submission_batch``, ``void_submitter_matches``) and the bulk
  release of pending trial matches, an Organizer's or an application's
  (``release_submission_batch``, ``release_organizer_matches``, #371,
  ``release_application_matches``, #557):
  moderators do not confirm, resolve, edit, or void a single match, and
  resolve no flag (#273, ADR 0034).
- ``moderates``: the bulk void's rule for each match, and part of the
  bulk release's (``workflow._releases`` adds the moderator's own
  Organizer and submissions, and an application's trial matches that wait
  for their players only, #558). A moderator whose
  Account has a Player in any match of the match's correction chain (the
  match, the matches it corrects, and the matches that correct it) does
  not moderate it, so no one voids their own result as moderator (hard
  rule 8). The bulk void services check ``is_moderator`` first, then
  apply ``moderates`` to each match. The one exception is the run a
  revoked application's trial matches need (#559, ADR 0128): it asks
  neither, since its voids follow from the revocation
  (``workflow._void_for_revocation``).

``organizer_change_refusal`` decides who adds, corrects, and voids an
Event's matches as its Organizer (#566), and why it refuses: a member
(either role) of the Event's verified Organizer, with MFA and no New
Member Hold, that ``can_change_match`` allows for a stored match, and,
for a match with a dispute, open or settled, whose Player is in no match
of its correction chain and not among the new players (``DENIED``
otherwise; an application is always denied); then not while the Organizer is in its
trial nor for a trial match (``TRIAL``); then only until
``ORGANIZER_CHANGE_WINDOW_DAYS`` days after the Event's end date, in UTC
(``WINDOW_CLOSED``). Organizers are vetted, so a member may add,
correct, and void a match they played in (#585, #596); changing a
disputed match settles it, and changing it once another member settled
it overturns that, and no one settles a dispute on their own result
(``settles_dispute``'s rule, ADR 0034). A dispute its players withdrew
does not count. ``manages_event_matches``
is True when it refuses nothing. ``workflow.edit_match`` and
``workflow.void_match`` apply it with ``as_organizer=True``. The void of
a whole results upload (#761, ``pending_in_trial``) is the one caller the
trial does not stop for a match that is still pending. Its window
rule (``window_closed_after``, on the end date it reads with the trial in
one query) is a public helper. The CSV upload and its preview
(``apps.matches.results_files``) apply only the window, through
``change_window_closed``, not the trial rule.

A refused workflow action raises ``MatchActionDenied``, with fixed text
that never says which rule failed or what state the match is in.

No rule reads payment status or paid entitlements, and no function takes
such input (hard rule 7).

Each rule reads roles, grants, verification, approval, and an Account's
``is_active`` from the database by id, never from an in-memory instance,
so a stale instance cannot pass. An unsaved actor, Event, or Club is
refused. The reads take no row locks: a role or grant removed while a
submission is in flight can let that one submission through. Locking role
and grant rows would serialize unrelated submissions, so this is accepted.
A direct match is the exception: its application row, and its Club and the
Club's grant when it names one, are share-locked and read again before the
write (``apps.matches.services.hold_direct_authority``).
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, cast

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db.models import Exists, F, OuterRef, Q, QuerySet
from oauth2_provider.models import get_application_model

from apps.accounts.mfa import accounts_with_mfa
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import (
    Club,
    ClubOrganizerGrant,
    Organizer,
    OrganizerMember,
    not_held,
)
from apps.clubs.visibility import shown_club_q
from apps.events.models import Event
from apps.matches.models import (
    DIRECT_MATCH_TYPES,
    Match,
    MatchParticipant,
    MatchStatus,
    MatchType,
    direct_match_q,
)
from apps.partners.models import ClubApplicationGrant, OrganizerApplicationGrant
from apps.partners.scopes import SCOPE_SETS, Scope
from apps.players.models import Player
from apps.public_ids.codes import CodeType, normalize

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.partners.models import PartnerApplication

type Actor = _User | AnonymousUser | PartnerApplication


@dataclass(frozen=True)
class MatchSubmission:
    """What a permission check needs to know about a new Match.

    ``player_ids`` holds the primary keys of every Player in the match.
    """

    event: Event | None
    club: Club | None
    player_ids: frozenset[int]


class MatchPermissionDenied(PermissionError):
    """The actor may not submit this match.

    The message is fixed text. It never says which rule failed.
    """

    message: ClassVar[str] = "You are not allowed to submit this match."

    def __init__(self) -> None:
        super().__init__(self.message)


def _account(actor: object) -> "_User | None":
    """The actor as a saved, active Account, else None.

    ``is_active`` is read from the database, not from the instance.
    """
    if not isinstance(actor, get_user_model()) or actor.pk is None:
        return None
    # The model, not type(actor): the admin passes request.user, a lazy
    # proxy whose type is not the Account model.
    if not get_user_model().objects.filter(pk=actor.pk, is_active=True).exists():
        return None
    return actor


def _application(actor: object) -> "PartnerApplication | None":
    """The actor as an approved application that may act now, else None:
    approved, not suspended, and not revoked (#29), and not marked
    ``is_sandbox`` unless the deployment is a sandbox (#74, ADR 0114), the
    rule of ``PartnerApplication.is_approved``.

    Approval is read from the database, not from the instance.
    """
    application = _saved_application(actor)
    if application is None:
        return None
    return application if _acting(application).exists() else None


def _saved_application(actor: object) -> "PartnerApplication | None":
    """The actor as a saved application, else None. Reads nothing."""
    if not isinstance(actor, get_application_model()) or actor.pk is None:
        return None
    # The application model is PartnerApplication (CLAUDE.md ordering rules).
    return cast("PartnerApplication", actor)


def _acting(application: "PartnerApplication") -> "QuerySet[PartnerApplication]":
    """The stored row of ``application`` while it may act now, as one lazy
    filter: approved, not suspended or revoked, and the sandbox rule."""
    stored = type(application).objects.filter(
        pk=application.pk,
        approved_at__isnull=False,
        suspended_at__isnull=True,
        revoked_at__isnull=True,
    )
    if not settings.OPEN_SANDBOX:
        stored = stored.filter(is_sandbox=False)
    return stored


def has_direct_authority(actor: object) -> bool:
    """True when ``actor`` is an application with direct authority now
    (#554, ADR 0128): it may act (``_application``: approved, not
    suspended or revoked, the sandbox rule), and, read from the database
    by id, two moderators completed its direct submission approval
    (``direct_approved_at``; a pending first approval is not enough) and
    its stored Scope Set holds ``matches:write``, so narrowing the set
    ends it at once. False for anything else, an unsaved application
    included. One query, so every condition comes from one snapshot of the
    row and a suspension that commits meanwhile cannot pass half of it.

    ``can_create_match``, ``can_submit_direct``, ``can_change_match``,
    ``can_void_match``, ``settles_direct_dispute``, and ``vouch_level``
    need it for a match with no Event (#555, #558).
    """
    application = _saved_application(actor)
    if application is None:
        return False
    writing_sets = [
        scope_set
        for scope_set, scopes in SCOPE_SETS.items()
        if Scope.MATCHES_WRITE in scopes
    ]
    return (
        _acting(application)
        .filter(direct_approved_at__isnull=False, scope_set__in=writing_sets)
        .exists()
    )


def in_direct_trial(application: "PartnerApplication") -> bool:
    """True while the stored ``application`` is in its direct submission
    trial (#557): approved for it, with an empty ``direct_trial_ended_at``.

    Read from the database by id. Not a check of direct authority
    (``has_direct_authority``). ``services.hold_direct_authority`` reads
    the same under the row's share lock.
    """
    return (
        type(application)
        .objects.filter(
            pk=application.pk,
            direct_approved_at__isnull=False,
            direct_trial_ended_at__isnull=True,
        )
        .exists()
    )


def _verified_organizer_id(event_id: int | None) -> int | None:
    """The Event's Organizer id when that Organizer is verified, else None."""
    if event_id is None:
        return None
    organizer_id: int | None = (
        Event.objects.filter(
            pk=event_id,
            organizer__in=Organizer.objects.filter(verified_at__isnull=False),
        )
        .values_list("organizer_id", flat=True)
        .first()
    )
    return organizer_id


def _account_acts_for(account: "_User", organizer_id: int) -> bool:
    """True when ``account`` is a member (either role) of ``organizer_id``
    with no New Member Hold in force (#232) and has a method (ADR 0043).
    One query."""
    acts: bool = OrganizerMember.objects.filter(
        not_held(),
        organizer_id=organizer_id,
        account=account,
        account_id__in=accounts_with_mfa(),
    ).exists()
    return acts


def _account_event_authority(account: "_User", event_id: int | None) -> bool:
    organizer_id = _verified_organizer_id(event_id)
    if organizer_id is None:
        return False
    return _account_acts_for(account, organizer_id)


def _application_event_authority(
    application: "PartnerApplication", event_id: int | None
) -> bool:
    organizer_id = _verified_organizer_id(event_id)
    if organizer_id is None:
        return False
    return _application_acts_for(application, organizer_id)


def organizers_acting_for(application: "PartnerApplication") -> QuerySet[Organizer]:
    """The Organizers ``application`` acts for: the one that owns it and
    each that granted it an Organizer Application Grant (ADR 0021).

    A lazy queryset read from the database by the application's id, so it
    can be a subquery. Verification is not part of it: the callers that
    need it check it themselves.
    """
    return organizers_acting_for_id(application.pk)


def organizers_acting_for_id(application_id: "int | OuterRef") -> QuerySet[Organizer]:
    """``organizers_acting_for`` by row id. Pass an ``OuterRef`` to check
    many applications in one query: it is read one subquery deeper than
    this queryset, so the caller's own field is ``OuterRef(OuterRef(...))``.
    """
    applications = cast(
        "type[PartnerApplication]", get_application_model()
    ).objects.filter(pk=application_id)
    return Organizer.objects.filter(
        Q(pk__in=applications.values("organizer_id"))
        | Q(
            pk__in=OrganizerApplicationGrant.objects.filter(
                application_id=application_id
            ).values("organizer_id")
        )
    )


def _application_acts_for(application: "PartnerApplication", organizer_id: int) -> bool:
    """True when ``organizer_id`` owns ``application`` or granted it an
    Organizer Application Grant (ADR 0021). Read from the database."""
    return organizers_acting_for(application).filter(pk=organizer_id).exists()


def partner_readable(application: "PartnerApplication") -> Q:
    """The Matches ``application`` may read back (#32, owner's decision on
    ADR 0085): its own submissions whose Event's Organizer it still acts
    for (``organizers_acting_for``), and its own direct matches, with no
    Event (ADR 0128, #555). A grant removed hides the Event matches until
    it is given again; verification is not part of the rule. Direct
    authority is not either: the app keeps reading its direct matches
    after it ends (decision D5 on #555). For a ``Match`` queryset, as one
    filter, so a read's query count stays fixed."""
    return Q(
        submitted_by_application_id=application.pk,
        event__organizer__in=organizers_acting_for(application),
    ) | Q(submitted_by_application_id=application.pk, event__isnull=True)


def _clubs_consent(organizer_id: int, club_ids: Collection[int | None]) -> bool:
    """True when every Club in ``club_ids`` granted ``organizer_id`` a Club
    Organizer Grant (ADR 0021). Consent is independent of the actor and of
    verification; ``None`` entries name no Club. A taken-down Club's grant
    gives no consent (#888), here and in the functions below.
    """
    named: set[int] = {club_id for club_id in club_ids if club_id is not None}
    if not named:
        return True
    granted = set(
        ClubOrganizerGrant.objects.filter(
            shown_club_q("club__"), organizer_id=organizer_id, club_id__in=named
        ).values_list("club_id", flat=True)
    )
    return granted == named


def club_grants_application(application: "PartnerApplication", club_id: int) -> bool:
    """True when the Club lets ``application`` name it on a direct match
    (its Club Application Grant, #556). Read from the database by ids.
    Not a check of direct authority, which every use needs too."""
    return ClubApplicationGrant.objects.filter(
        shown_club_q("club__"), club_id=club_id, application_id=application.pk
    ).exists()


def may_name_its_club_q() -> Q:
    """For a queryset of direct matches: the ones that name no Club, or a
    Club that grants the application that submitted them now (#556)."""
    return Q(club__isnull=True) | Q(
        Exists(
            ClubApplicationGrant.objects.filter(
                shown_club_q("club__"),
                club_id=OuterRef("club_id"),
                application_id=OuterRef("submitted_by_application_id"),
            )
        )
    )


def can_create_match(actor: Actor, submission: MatchSubmission) -> bool:
    """True when ``actor`` may submit a Match of this shape.

    See the module docstring for the rules.
    """
    event, club = submission.event, submission.club
    account = _account(actor)
    application = None if account is not None else _application(actor)
    if account is None and application is None:
        return False
    if event is None:
        if application is not None:
            # A direct match (ADR 0128), under the Club's grant when it
            # names one (#556). An application never self-submits.
            return has_direct_authority(application) and (
                club is None
                or (
                    club.pk is not None
                    and club_grants_application(application, club.pk)
                )
            )
        # A self-submission (decision F1), which never names a Club.
        return (
            account is not None
            and club is None
            and Player.objects.filter(
                account=account, pk__in=submission.player_ids
            ).exists()
        )
    if event.pk is None or (club is not None and club.pk is None):
        return False
    # One read of the Event decides both checks, so an Event moved to
    # another Organizer mid-check cannot pass authority on one Organizer
    # and consent on another.
    stored = (
        Event.objects.filter(
            pk=event.pk,
            organizer__in=Organizer.objects.filter(verified_at__isnull=False),
        )
        .values("organizer_id", "club_id")
        .first()
    )
    if stored is None:
        return False
    organizer_id: int = stored["organizer_id"]
    authorized = (
        _account_acts_for(account, organizer_id)
        if account is not None
        else application is not None
        and _application_acts_for(application, organizer_id)
    )
    return authorized and _clubs_consent(
        organizer_id, (stored["club_id"], club.pk if club is not None else None)
    )


def can_submit_for_event(actor: Actor, event: Event) -> bool:
    """True when ``actor`` has event authority over the saved ``event``.

    That is an approved application that the Event's verified Organizer
    owns or granted, or an active Account with MFA that is a member of
    that verified Organizer (as for ``can_create_match``). Club consent
    is not checked: ``record_match()`` checks every rule again. The
    partner match endpoints (#32, #72) call it before they resolve any
    Player, Club, or platform player ID, so a refused application learns
    nothing about them. Read from the database by id.
    """
    if event.pk is None:
        return False
    organizer_id = _verified_organizer_id(event.pk)
    if organizer_id is None:
        return False
    account = _account(actor)
    if account is not None:
        return _account_acts_for(account, organizer_id)
    application = _application(actor)
    return application is not None and _application_acts_for(application, organizer_id)


def can_submit_direct(actor: Actor, *, club: str | None) -> bool:
    """True when ``actor`` may submit a match with no Event (#555, ADR
    0128): an application with direct authority now
    (``has_direct_authority``) and, when the match names a Club, that
    Club's grant (#556). ``club`` is the code as submitted, or None for a
    match that names none.

    The direct counterpart of ``can_submit_for_event``: the partner match
    endpoints call it before they resolve any Player, Club, or platform
    player ID, so a refused application learns nothing about them. The
    grant is looked up by the application and the Club's code, so a
    malformed code, an unknown one, a taken-down one (#888), and a Club that
    does not grant the application are one refusal. ``record_match()`` checks
    every rule
    again. Read from the database by id.
    """
    application = _saved_application(actor)
    if application is None or not has_direct_authority(application):
        return False
    if club is None:
        return True
    code = normalize(club, CodeType.CLUB)
    return (
        code is not None
        and ClubApplicationGrant.objects.filter(
            shown_club_q("club__"),
            application_id=application.pk,
            club__public_code=code,
        ).exists()
    )


def check_can_create_match(actor: Actor, submission: MatchSubmission) -> None:
    """Raise ``MatchPermissionDenied`` unless ``actor`` may submit it."""
    if not can_create_match(actor, submission):
        raise MatchPermissionDenied


def can_change_match(actor: Actor, match: Match) -> bool:
    """True when ``actor`` may edit ``match`` (``edit_match``).

    See the module docstring for the rules.
    """
    if match.pk is None:
        return False
    application = _application(actor)
    if application is not None:
        return _application_changes(application, match.pk)
    account = _account(actor)
    if account is None:
        return False
    event_id: int | None = (
        Match.objects.filter(pk=match.pk).values_list("event_id", flat=True).first()
    )
    return _account_event_authority(account, event_id)


def _application_changes(application: "PartnerApplication", match_pk: int) -> bool:
    """True when ``application`` submitted the stored match and may change
    it now: event authority over its Event (a removed grant or an unverify
    ends it, ADR 0118), or, for its direct match with no Event, direct
    authority (ADR 0128, #555). A Club on a direct match changes nothing
    here: a void needs no grant, and ``can_create_match`` asks for it on a
    correction (#556). No row (a match it did not submit, or none) is
    refused, and is never read as a match with no Event."""
    submitted = (
        Match.objects.filter(pk=match_pk, submitted_by_application_id=application.pk)
        .values("event_id", "match_type")
        .first()
    )
    if submitted is None:
        return False
    event_id: int | None = submitted["event_id"]
    if event_id is None:
        # Only a direct match: an older app match with no Event and the
        # self_reported type is never the app's to change (#555).
        return submitted["match_type"] in DIRECT_MATCH_TYPES and has_direct_authority(
            application
        )
    return _application_event_authority(application, event_id)


def can_void_match(actor: Actor, match: Match) -> bool:
    """True when ``actor`` may void the saved ``match`` on its own
    (``workflow.void_match``, #33).

    That is an actor ``can_change_match`` allows that also has event
    authority over the stored match's Event now: the approved application
    that submitted the match while the Event's verified Organizer owns or
    granted it, or a member of that verified Organizer whose Account has
    no Player in any match of the match's correction chain (the
    own-result rule of ``settles_dispute`` and ``moderates``). A match
    with no Event has no Organizer: only the application that submitted
    it, while it has direct authority, voids it this way (ADR 0128, #555),
    with no Event read, also when the Club it names removed its grant
    (#556). The match's status is not checked here: a disputed match is
    voided only through ``resolve_dispute``. Everything is read from the
    database by ids.
    """
    if match.pk is None:
        return False
    application = _application(actor)
    if application is not None:
        # The same rule as can_change_match, read once.
        return _application_changes(application, match.pk)
    if not can_change_match(actor, match):
        return False
    event_id: int | None = (
        Match.objects.filter(pk=match.pk).values_list("event_id", flat=True).first()
    )
    account = _account(actor)
    if account is None or not _account_event_authority(account, event_id):
        return False
    return not _plays_in(account.pk, match.pk, ())


def can_manage_events(actor: Actor, organizer_id: int) -> bool:
    """True when ``actor`` may create, change, and delete the Organizer's Events.

    An active Account with MFA that is a member (either role) of
    ``organizer_id``, with no New Member Hold in force, while that
    Organizer is verified (ADR 0021, #125, ADR 0043, ADR 0057). An application, a
    Club admin, and anyone else may not. Verification, membership, and
    ``is_active`` are read from the database by id.
    """
    account = _account(actor)
    if account is None:
        return False
    if not Organizer.objects.filter(
        pk=organizer_id, verified_at__isnull=False
    ).exists():
        return False
    return _account_acts_for(account, organizer_id)


def can_link_platform_players(
    actor: Actor, organizer_id: int, application_id: int
) -> bool:
    """True when ``actor`` may create and confirm the Organizer's platform
    player ID links for the application (#82, interim).

    An active Account with MFA that is a member (either role) of
    ``organizer_id``, with no New Member Hold in force, while that
    Organizer is verified, and while the Organizer owns the application or
    granted it an Organizer Application Grant (ADR 0021). The application
    need not be approved: a link is only used for a submission, which
    needs approval. Identity linking is security-sensitive (hard rule 8).
    Everything is read from the database by id.
    """
    if not can_manage_events(actor, organizer_id):
        return False
    application_model = get_application_model()
    application = application_model._default_manager.filter(pk=application_id).first()
    if application is None:
        return False
    return _application_acts_for(cast("PartnerApplication", application), organizer_id)


def is_organizer_member(actor: Actor, organizer_id: int) -> bool:
    """True when ``actor`` is an active Account with MFA that is a member
    (either role) of ``organizer_id``, with no New Member Hold in force,
    verified or not. Who may read the Organizer's Partner Applications
    (#231) and the Clubs that granted it (#776). Read from the database by
    id."""
    account = _account(actor)
    if account is None:
        return False
    return _account_acts_for(account, organizer_id)


def can_remove_platform_links(actor: Actor, organizer_id: int) -> bool:
    """True when ``actor`` may remove the Organizer's platform player ID
    links (#82, interim): an active Account with MFA that is a member
    (either role) of ``organizer_id``, with no New Member Hold in force.
    The Organizer need not be verified, nor still act for the application:
    removing a link only takes trust away."""
    account = _account(actor)
    if account is None:
        return False
    return _account_acts_for(account, organizer_id)


MODERATE_PERMISSION = "matches.moderate_match"

# The auth Group a data migration creates for moderators (#40), and its
# exact permissions. The migration copies these literals; it never imports
# them, since a migration must not change when this module does.
MODERATOR_GROUP = "Moderator"
MODERATOR_PERMISSIONS: tuple[str, ...] = (
    "matches.moderate_match",
    "matches.view_match",
    "matches.view_matchflag",
    "clubs.verify_organizer",
    "clubs.view_organizer",
    "clubs.view_organizerreport",
    "clubs.view_organizerverificationrequest",
    "clubs.view_organizerverificationquestion",
    "clubs.view_organizerrereview",
    "clubs.moderate_club",
    "clubs.view_club",
    "clubs.view_clubreport",
    "clubs.view_clubpicturereport",
    "players.remove_underage_player",
    "players.view_player",
    "players.remove_picture",
    "players.view_picturereport",
    "partners.review_partnerapplication",
    "partners.view_partnerapplication",
    "partners.view_applicationreview",
    "webhooks.view_webhookdelivery",
)


class MatchActionDenied(PermissionError):
    """The actor may not confirm, dispute, or change this match.

    The message is fixed text. It never says which rule failed, or
    anything about the match's state.
    """

    message: ClassVar[str] = "You are not allowed to change this match."

    def __init__(self) -> None:
        super().__init__(self.message)


def participant_player(actor: Actor, match: Match) -> Player | None:
    """The actor's Player when the actor is an active Account that plays in
    the saved ``match``, else None."""
    account = _account(actor)
    if account is None or match.pk is None:
        return None
    player: Player | None = Player.objects.filter(
        account=account, match_participations__match_id=match.pk
    ).first()
    return player


def can_confirm_as_organizer(actor: Actor, match: Match) -> bool:
    """True when ``actor`` has event authority over the stored match's Event.

    That is a member (either role) of the Event's Organizer while it is
    verified, or an approved application that Organizer owns or granted an
    Organizer Application Grant. A match with no Event has no organizer to
    confirm it. Club consent is not checked: confirming files nothing new
    under a Club's name.

    Never for a trial match (``Match.organizer_trial``, stored), nor for
    any match while its Event's Organizer is in its trial (#371, ADR
    0064): such a match counts only once a player on each team confirms
    it or a moderator releases it. So ``settles_dispute`` and the
    Organizer level of ``vouch_level`` refuse them too: a dispute or a
    hold on such a match ends by the players or by expiry.
    """
    if match.pk is None:
        return False
    stored = (
        Match.objects.filter(pk=match.pk).values("event_id", "organizer_trial").first()
    )
    if stored is None or stored["event_id"] is None or stored["organizer_trial"]:
        return False
    event_id: int = stored["event_id"]
    if Event.objects.filter(
        pk=event_id,
        organizer__verified_at__isnull=False,
        organizer__trial_ended_at__isnull=True,
    ).exists():
        return False
    account = _account(actor)
    if account is not None:
        return _account_event_authority(account, event_id)
    application = _application(actor)
    if application is not None:
        return _application_event_authority(application, event_id)
    return False


def is_moderator(actor: Actor) -> bool:
    """True when ``actor`` is an active Account with ``matches.moderate_match``.

    The Account is loaded again, so neither a stale ``is_active`` nor a
    cached permission set on the instance counts.
    """
    account = _account(actor)
    if account is None:
        return False
    fresh = get_user_model().objects.get(pk=account.pk)
    return fresh.has_perm(MODERATE_PERMISSION)


def _correction_chain(match_pk: int) -> set[int]:
    """The ids of ``match_pk``'s correction chain, read from the database.

    The match, every match it corrects going back through ``corrects``,
    and every match that corrects it going forward.
    """
    chain = {match_pk}
    frontier = {match_pk}
    while frontier:
        back = Match.objects.filter(
            pk__in=frontier, corrects_id__isnull=False
        ).values_list("corrects_id", flat=True)
        forward = Match.objects.filter(corrects_id__in=frontier).values_list(
            "pk", flat=True
        )
        frontier = {pk for pk in (*back, *forward) if pk is not None} - chain
        chain |= frontier
    return chain


def moderates(actor: Actor, match: Match) -> bool:
    """True when ``actor`` may void the saved ``match`` in a bulk void.

    That is a moderator (``is_moderator``) whose Account has no Player in
    any match of ``match``'s correction chain. Participation is read from
    the database by ids, never from cached relations. An unsaved actor or
    match is refused.
    """
    if match.pk is None or not is_moderator(actor):
        return False
    account = _account(actor)
    if account is None:
        return False
    return not _plays_in(account.pk, match.pk, ())


def _plays_in(account_pk: int, match_pk: int, new_player_ids: Collection[int]) -> bool:
    """True when the Account has a Player in any match of ``match_pk``'s
    correction chain or among ``new_player_ids``. Read from the database."""
    if MatchParticipant.objects.filter(
        match_id__in=_correction_chain(match_pk), player__account_id=account_pk
    ).exists():
        return True
    return Player.objects.filter(
        pk__in=list(new_player_ids), account_id=account_pk
    ).exists()


def plays_in_chain(account_pk: int, match_pk: int) -> bool:
    """True when the Account has a Player in any match of ``match_pk``'s
    correction chain. Read from the database."""
    return _plays_in(account_pk, match_pk, ())


def dispute_settled(match_pk: int) -> bool:
    """True when a dispute on any match of ``match_pk``'s correction chain
    was settled (#596).

    The record is the append-only audit log, since a match's status says
    nothing once its dispute ends: a ``dispute.outcome`` event (the
    dispute was resolved), or a ``match.edit`` event whose ``before``
    status is disputed (a correction ended it, the Organizer's or a
    player's), or a ``match.void_dispute_outcome`` event (a member settled
    the players' dispute of a void, #586). Each is written in the
    transaction that settled the dispute. A withdrawn or expired dispute
    writes none of them, so it does not count.
    """
    return (
        AuditEvent.objects.filter(
            target_content_type__app_label=Match._meta.app_label,
            target_content_type__model=Match._meta.model_name,
            target_object_id__in=[str(pk) for pk in _correction_chain(match_pk)],
        )
        .filter(
            Q(
                action__in=(
                    AuditAction.DISPUTE_OUTCOME,
                    AuditAction.MATCH_VOID_DISPUTE_OUTCOME,
                )
            )
            | Q(
                action=AuditAction.MATCH_EDIT,
                before__status=MatchStatus.DISPUTED.value,
            )
        )
        .exists()
    )


def settled_own_dispute(actor: Actor, match: Match) -> bool:
    """True when ``actor`` is an Account that plays in the saved ``match``'s
    correction chain, and a dispute on that chain was settled (#596).

    ``record_match``'s duplicate path then never lets it confirm the
    match alone. Read from the database by ids; the audit log only for an
    Account that plays.
    """
    account = _account(actor)
    return (
        account is not None
        and match.pk is not None
        and _plays_in(account.pk, match.pk, ())
        and dispute_settled(match.pk)
    )


def settles_dispute(
    actor: Actor, match: Match, *, new_player_ids: Collection[int] = ()
) -> bool:
    """True when ``actor`` settles a dispute on the saved ``match`` as its
    Event's verified Organizer (ADR 0034, the level after the players).

    That is an actor ``can_change_match`` allows (a member of the Event's
    verified Organizer, or the approved application that submitted the
    match) that also has event authority over the match's Event
    (``can_confirm_as_organizer``), so an application whose Organizer is no
    longer verified, or whose grant was removed, is refused. A member whose
    Account has a Player in any match of the match's correction chain or,
    for a correction, among ``new_player_ids`` is refused; another member
    is not. A match
    with no Event has no Organizer level. The match's status is not
    checked here. Everything is read from the database by ids.
    """
    if match.pk is None:
        return False
    if not (can_change_match(actor, match) and can_confirm_as_organizer(actor, match)):
        return False
    account = _account(actor)
    if account is None:
        # An application: it has no Player.
        return True
    return not _plays_in(account.pk, match.pk, new_player_ids)


def settles_direct_dispute(actor: Actor, match: Match) -> bool:
    """True when ``actor`` ends a dispute on its own direct ``match`` by
    voiding or correcting it (#558, ADR 0128).

    That is the application that submitted it, while ``can_change_match``
    allows it (no Event, a direct label, direct authority now), and only
    out of its trial. A correction also needs the grant of a Club the
    match names (``can_create_match``, #556), and a void does not. It is the
    app taking its own result back,
    never the Organizer level (``settles_dispute``): no one confirms a
    disputed direct match this way, and the correction waits for the
    players. The match's status is not checked here. Everything is read
    from the database by ids.
    """
    if match.pk is None:
        return False
    application = _application(actor)
    return (
        application is not None
        and _direct(match)
        and _application_changes(application, match.pk)
        and not in_direct_trial(application)
    )


def settles_void_dispute(
    actor: Actor, match: Match, *, new_player_ids: Collection[int] = ()
) -> bool:
    """True when ``actor`` may settle the players' dispute of the Event's
    Organizer's void of ``match`` (#586, ADR 0131).

    ``settles_dispute``'s rule, for a member only, never an application: a
    member of the Event's verified Organizer out of its trial, with MFA and
    no New Member Hold, not for a trial match, and with no Player in the
    match's correction chain or among ``new_player_ids``. The member who
    voided the match may settle it. The change window does not apply.
    Whether a dispute is open is not checked here.
    """
    return _account(actor) is not None and settles_dispute(
        actor, match, new_player_ids=new_player_ids
    )


def _self_reported_q() -> Q:
    """A self-reported match: no Event, no Club, and the ``self_reported``
    type, so never a direct match (#555)."""
    return Q(
        event_id__isnull=True,
        club_id__isnull=True,
        match_type=MatchType.SELF_REPORTED,
    )


def _self_reported(match: Match) -> bool:
    """True when the stored ``match`` is self-reported (``_self_reported_q``)."""
    return Match.objects.filter(_self_reported_q(), pk=match.pk).exists()


def _direct(match: Match) -> bool:
    """True when the stored ``match`` is a direct match (``direct_match_q``,
    ADR 0128, #555)."""
    return Match.objects.filter(direct_match_q(), pk=match.pk).exists()


def can_correct_as_player(actor: Actor, match: Match) -> bool:
    """True when ``actor`` is a participant of the saved, self-reported
    ``match`` (no Event, no Club, type ``self_reported``), so may correct
    it as a player (#267). Never a direct match: its application
    corrects it, and its players dispute it (#555, #558).

    The teams of the correction are checked by ``corrects_as_player``.
    Read from the database by ids.
    """
    if match.pk is None or participant_player(actor, match) is None:
        return False
    return _self_reported(match)


def _stored_teams(match_pk: int) -> set[frozenset[int]]:
    teams: dict[str, set[int]] = {}
    for player_id, team in MatchParticipant.objects.filter(
        match_id=match_pk
    ).values_list("player_id", "team"):
        teams.setdefault(team, set()).add(player_id)
    return {frozenset(players) for players in teams.values()}


def corrects_as_player(
    actor: Actor,
    match: Match,
    *,
    team_a_ids: Collection[int],
    team_b_ids: Collection[int],
) -> Player | None:
    """The actor's Player when it may correct ``match`` with these teams.

    That is a participant of the saved, self-reported ``match``
    (``can_correct_as_player``) whose correction has the stored two teams,
    in either order (#267). Else None. The match's status is not checked
    here. Everything is read from the database by ids.
    """
    if match.pk is None:
        return None
    player = participant_player(actor, match)
    if player is None or not _self_reported(match):
        return None
    wanted = {frozenset(team_a_ids), frozenset(team_b_ids)}
    if len(wanted) != 2 or wanted != _stored_teams(match.pk):
        return None
    return player


# The rule a member's own void of an undisputed match stores in its
# ``match.void`` event's ``after`` (``workflow.void_match`` with
# ``as_organizer=True``). No other void has it: a moderator's bulk void, a
# partner's void, and voids from before #586 have none, so they are never
# taken for one (ADR 0131).
ORGANIZER_VOID_RULE = "organizer_void"

# The rule in the ``match.confirm`` event's ``after`` when an application's
# direct submission confirmed a player's pending self-report (#558). No
# Organizer confirmed it, so its notice claims none (``matches.emails``).
DIRECT_DUPLICATE_RULE = "direct_duplicate"

# How long after an Event's end date its Organizer may still add, correct,
# or void its matches (#566). After that, changes go through disputes.
ORGANIZER_CHANGE_WINDOW_DAYS = 30


# How long after an Organizer's own void a player of the match may dispute
# it (#586, ADR 0131), counted from the void's Audit Event by UTC date.
VOID_DISPUTE_WINDOW_DAYS = 30


def void_disputable_until(voided_at: datetime) -> date:
    """The last UTC day a void made at ``voided_at`` may be disputed (#586)."""
    return voided_at.astimezone(UTC).date() + timedelta(days=VOID_DISPUTE_WINDOW_DAYS)


def organizer_void_events() -> QuerySet[AuditEvent]:
    """The ``match.void`` events of Organizers' own voids
    (``ORGANIZER_VOID_RULE``), the only voids players may dispute (#586)."""
    return AuditEvent.objects.filter(
        target_content_type__app_label=Match._meta.app_label,
        target_content_type__model=Match._meta.model_name,
        action=AuditAction.MATCH_VOID,
        after__rule=ORGANIZER_VOID_RULE,
    )


def organizer_voided_at(match: Match) -> datetime | None:
    """When the Event's Organizer voided the stored ``match``, if that void
    is one its players may dispute, else None (#586, ADR 0131).

    The match is voided, no match corrects it, and its ``match.void`` event
    names the Organizer's own void. Anything else (a partner's void, a
    moderator's bulk void, an expiry, a settled dispute, a corrected match,
    and any void from before the rule was stored) gives None. The window is
    not checked here (``void_disputable_until``). Read by id.
    """
    if not Match.objects.filter(
        pk=match.pk, status=MatchStatus.VOIDED, corrected_by__isnull=True
    ).exists():
        return None
    voided_at: datetime | None = (
        organizer_void_events()
        .filter(target_object_id=str(match.pk))
        .values_list("created_at", flat=True)
        .first()
    )
    return voided_at


def window_closed_after(end_date: date, today: date | None = None) -> bool:
    """True when ``today`` (UTC, today by default) is more than
    ``ORGANIZER_CHANGE_WINDOW_DAYS`` days after ``end_date`` (#566, #585).
    Reads nothing: the caller passes the Event's stored end date."""
    if today is None:
        today = datetime.now(UTC).date()
    return today > end_date + timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS)


def change_window_closed(event_id: int, *, today: date | None = None) -> bool:
    """True when ``today`` (UTC, today by default) is more than
    ``ORGANIZER_CHANGE_WINDOW_DAYS`` days after the Event's stored end date
    (#566, #585). Read from the database by id; a missing Event is closed.

    The CSV upload and its preview (``create_results_file`` and
    ``preview_results_file`` in ``apps.matches.results_files``) call it.
    ``organizer_change_refusal`` reads the end date with the
    trial in one query and applies the same rule, ``window_closed_after``.
    """
    end_date = (
        Event.objects.filter(pk=event_id).values_list("end_date", flat=True).first()
    )
    if end_date is None:
        return True
    return window_closed_after(end_date, today)


class OrganizerChangeRefusal(StrEnum):
    """Why ``organizer_change_refusal`` refuses an Organizer's change (#566)."""

    DENIED = "denied"
    TRIAL = "trial"
    WINDOW_CLOSED = "window_closed"


def organizer_change_refusal(
    actor: Actor,
    *,
    event_id: int | None = None,
    match: Match | None = None,
    new_player_ids: Collection[int] = (),
    today: date | None = None,
    pending_in_trial: bool = False,
) -> OrganizerChangeRefusal | None:
    """Why ``actor`` may not change an Event's matches as its Organizer, or
    None when it may (#566).

    For a change of the saved ``match`` (a correction or a void), the
    Event is the stored match's; for a new match, ``event_id``. Checked in
    this order:

    - ``DENIED``: not an active Account (an application is always
      refused: this is a first-party rule); no Event; not a member (either
      role) of the Event's verified Organizer with MFA and no New Member
      Hold (``_account_event_authority``); for a match, ``can_change_match``
      refuses it; for a match with a dispute, open or settled, the
      Account has a Player in its correction chain or among
      ``new_player_ids`` (the own-result rule of ``settles_dispute``: a
      change of a disputed match settles it, and a later change overturns
      what another member settled, ADR 0034). Settled means settled on
      any match of the chain (``dispute_settled``); a withdrawn dispute
      does not count. A member may otherwise add, correct, and void a
      match they play in (#596), so a new match's ``new_player_ids`` are
      not read.
    - ``TRIAL``: the Organizer is in its trial, or the stored match is a
      trial match. With ``pending_in_trial`` (only the void of a whole
      results upload passes it, #761) this does not refuse a stored
      ``match`` that is pending: it counts for nothing yet. A confirmed
      or disputed one, which its players spoke on, is refused as ever.
    - ``WINDOW_CLOSED``: ``today`` (UTC, today by default) is more than
      ``ORGANIZER_CHANGE_WINDOW_DAYS`` days after the Event's end date.

    Everything is read from the database by ids, the stored status
    included, so a check under the match's row lock sees a dispute that
    committed after an earlier check.
    """
    account = _account(actor)
    if account is None:
        return OrganizerChangeRefusal.DENIED
    trial_match = False
    disputed = False
    trial_allowed = False
    if match is not None:
        if match.pk is None:
            return OrganizerChangeRefusal.DENIED
        stored = (
            Match.objects.filter(pk=match.pk)
            .values("event_id", "organizer_trial", "status")
            .first()
        )
        if stored is None or stored["event_id"] is None:
            return OrganizerChangeRefusal.DENIED
        if event_id is not None and event_id != stored["event_id"]:
            return OrganizerChangeRefusal.DENIED
        event_id = stored["event_id"]
        trial_match = bool(stored["organizer_trial"])
        disputed = stored["status"] == MatchStatus.DISPUTED
        trial_allowed = pending_in_trial and stored["status"] == MatchStatus.PENDING
    if event_id is None or not _account_event_authority(account, event_id):
        return OrganizerChangeRefusal.DENIED
    if match is not None:
        if not can_change_match(actor, match):
            return OrganizerChangeRefusal.DENIED
        # Changing a disputed match settles the dispute, and changing it
        # later overturns the settlement: neither for a member who plays in
        # it or joins it (ADR 0034; #596 keeps this). The audit log is read
        # only for such a member.
        if _plays_in(account.pk, match.pk, new_player_ids) and (
            disputed or dispute_settled(match.pk)
        ):
            return OrganizerChangeRefusal.DENIED
    stored_event = (
        Event.objects.filter(pk=event_id)
        .values("end_date", "organizer__trial_ended_at")
        .first()
    )
    if stored_event is None:
        return OrganizerChangeRefusal.DENIED
    in_trial = trial_match or stored_event["organizer__trial_ended_at"] is None
    if in_trial and not trial_allowed:
        # Event authority above needs the Organizer verified, so an empty
        # trial end means it is in its trial (#371).
        return OrganizerChangeRefusal.TRIAL
    if window_closed_after(stored_event["end_date"], today):
        return OrganizerChangeRefusal.WINDOW_CLOSED
    return None


def manages_event_matches(
    actor: Actor,
    *,
    event_id: int | None = None,
    match: Match | None = None,
    new_player_ids: Collection[int] = (),
    today: date | None = None,
    pending_in_trial: bool = False,
) -> bool:
    """True when ``organizer_change_refusal`` refuses nothing (#566)."""
    return (
        organizer_change_refusal(
            actor,
            event_id=event_id,
            match=match,
            new_player_ids=new_player_ids,
            today=today,
            pending_in_trial=pending_in_trial,
        )
        is None
    )


class VouchLevel(StrEnum):
    """The level at which an actor vouches for a held match (ADR 0034)."""

    ORGANIZER = "organizer"
    PLAYER = "player"


def direct_app_vouch_q() -> Q:
    """For a ``MatchVouch`` queryset: the vouch of the application that
    submitted the direct match, not a trial match (#558). One covers that
    match's whole side, so no player of it is asked to vouch again. Every
    reader of vouches uses this one rule."""
    return Q(
        match__event__isnull=True,
        match__application_trial=False,
        application_id=F("match__submitted_by_application_id"),
    )


def vouch_level(actor: Actor, match: Match) -> VouchLevel | None:
    """The level at which ``actor`` vouches for the saved ``match``, or None.

    ``ORGANIZER`` for a match with an Event when ``settles_dispute``
    allows the actor: a member of the Event's verified Organizer whose
    Player is not in the match's correction chain, or the approved
    application that submitted the match and still acts for that
    Organizer. ``PLAYER`` for a self-reported match (no Event, no Club),
    and for a trial match (``organizer_trial``, #371, which has no
    Organizer level), and for a direct match, with or without a Club
    (``direct_match_q``, ADR 0128, #555),
    when the actor is a participant (``participant_player``).
    ``ORGANIZER`` also for the application that submitted a direct match
    it may settle a dispute of (``settles_direct_dispute``: out of its
    trial, direct authority now) and, when the match names a Club, while
    that Club grants it (``may_name_its_club_q``, #556), since the vouch
    makes the match count under the Club's name. Never for a trial match:
    that one stays with its players, also after the trial (#558). None for
    everyone else, and for every actor on a legacy club-only match. The
    match's status and flags are not checked here. Everything is read from
    the database by ids.
    """
    if match.pk is None:
        return None
    if settles_dispute(actor, match):
        return VouchLevel.ORGANIZER
    if (
        settles_direct_dispute(actor, match)
        and Match.objects.filter(
            may_name_its_club_q(), pk=match.pk, application_trial=False
        ).exists()
    ):
        return VouchLevel.ORGANIZER
    if participant_player(actor, match) is not None and (
        _self_reported(match)
        or Match.objects.filter(pk=match.pk, organizer_trial=True).exists()
        or _direct(match)
    ):
        return VouchLevel.PLAYER
    return None
