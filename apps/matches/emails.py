"""The match emails: the confirmation request (issue #36), the dispute
and hold notices (#272), the recorded match notice (#208), the void
notice (#566), the void dispute notice (#586), and the notice digest (#37).

They render only. ``apps.matches.notices`` stores each notice for the
digest, and the digest task (``apps.matches.digest``) renders one email
per Account with these functions and queues it with
``apps.emails.services.queue_email`` (ADR 0127): the notice's own email
when the Account has only one kind of notice that email can list, else
the notice digest.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import F

from apps.audit.models import AuditAction, AuditEvent
from apps.emails.rendering import render_email
from apps.matches.models import (
    ConfirmationDecision,
    Match,
    MatchConfirmation,
    MatchStatus,
    MatchType,
    Team,
    VoidDispute,
    VoidDisputeOutcome,
    direct_match_q,
)
from apps.matches.permissions import (
    DIRECT_DUPLICATE_RULE,
    may_name_its_club_q,
    organizer_voided_at,
    participant_player,
    void_disputable_until,
)
from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

TEMPLATE_PREFIX = "matches/email/confirmation_request"
DISPUTE_NOTICE = "matches/email/dispute_notice"
HOLD_NOTICE = "matches/email/hold_notice"
RECORDED_NOTICE = "matches/email/recorded_notice"
VOID_NOTICE = "matches/email/void_notice"
VOID_DISPUTE_NOTICE = "matches/email/void_dispute_notice"
NOTICE_DIGEST = "matches/email/notice_digest"

# The digest's sections, in the order the email lists them: the kinds of
# apps.matches.models.NoticeKind.
DIGEST_SECTION_ORDER = (
    "match_voided",
    "match_void_disputed",
    "match_disputed",
    "match_held",
    "match_confirmation_requested",
    "match_recorded",
)


@dataclass(frozen=True)
class PendingMatchLine:
    """One Match as the email lists it. No player is named."""

    code: str
    played_on: date
    scores: str
    url: str


def match_url(match: Match) -> str:
    """The web app's page for a Match, where a player confirms or disputes it.

    The ``/matches/{code}`` route is a new web app route; #37 and the web
    app adopt it.
    """
    return f"{settings.FRONTEND_URL}/matches/{match.public_code}"


def settings_url() -> str:
    """The web app's settings page, where a player turns the recorded match
    emails (#303) and the rating change emails (#58) off or on."""
    return f"{settings.FRONTEND_URL}/settings"


def _line(player: Player, match: Match) -> PendingMatchLine:
    team = (
        match.participants.filter(player=player).values_list("team", flat=True).first()
    )
    if team is None:
        raise ValueError("The player did not play in every match.")
    if match.status != MatchStatus.PENDING:
        raise ValueError("A confirmation request is only for pending matches.")
    return _line_for(match, team, "A confirmation request needs a match with games.")


def _line_for(match: Match, team: str, no_games: str) -> PendingMatchLine:
    scores = _scores(match, team)
    if not scores:
        raise ValueError(no_games)
    return PendingMatchLine(
        code=str(match.public_code),
        played_on=match.played_on,
        scores=scores,
        url=match_url(match),
    )


def _scores(match: Match, team: str | None) -> str:
    """The game scores in game order, ``team``'s score first.

    With no team (an Organizer member, who plays on no side), team A's
    score comes first. Empty for a match with no games.
    """
    scores = []
    for game in match.games.order_by("game_number"):
        mine, theirs = game.team_a_score, game.team_b_score
        if team == Team.B:
            mine, theirs = theirs, mine
        scores.append(f"{mine}-{theirs}")
    return ", ".join(scores)


def render_confirmation_request(
    player: Player, matches: Sequence[Match]
) -> EmailMultiAlternatives:
    """Ask a Player to confirm one or more Matches they played in.

    Each Match is listed in the order given, with its OPEN Code, the date
    it was played, the game scores from the Player's side (their team
    first), and a link to it in the web app (``match_url``). The email
    names no player, location, or submitter, so no other player's details
    reach the mailbox or the provider's logs.

    Refuses, with fixed text that names no address or code: a Player
    whose Account is inactive, an empty list, the same Match more than
    once, a Match the Player did not play in, a Match that is not
    pending, and a Match with no games.
    """
    if not player.account.is_active:
        raise ValueError("A confirmation request needs an active account.")
    if not matches:
        raise ValueError("A confirmation request needs at least one match.")
    if len({match.pk for match in matches}) != len(matches):
        raise ValueError("A confirmation request lists each match once.")
    lines = [_line(player, match) for match in matches]
    return render_email(TEMPLATE_PREFIX, player.account.email, {"matches": lines})


def _organizer_settles(match: Match) -> bool:
    """True when the stored ``match`` has an Organizer level now: its Event's
    Organizer is verified and out of its trial, and the match was not
    recorded during one (#371, ADR 0064).

    Otherwise ``settles_dispute`` and ``settles_void_dispute`` refuse every
    member, so an email must not say that the organizer settles a dispute.
    """
    return Match.objects.filter(
        pk=match.pk,
        organizer_trial=False,
        event__organizer__verified_at__isnull=False,
        event__organizer__trial_ended_at__isnull=False,
    ).exists()


def _notice(
    prefix: str,
    account: "_User",
    match: Match,
    *,
    team: str | None,
    ends_on: date,
) -> EmailMultiAlternatives:
    scores = _scores(match, team)
    if not scores:
        name = "dispute" if prefix == DISPUTE_NOTICE else "hold"
        raise ValueError(f"A {name} notice needs a match with games.")
    context: dict[str, object] = {
        "code": str(match.public_code),
        "played_on": match.played_on,
        "scores": scores,
        "url": match_url(match),
        "ends_on": ends_on,
        "as_organizer": team is None,
    }
    if prefix == DISPUTE_NOTICE:
        # Read from the stored match, so the email offers only what
        # someone can do: the Event's verified Organizer settles a
        # dispute, and the players correct a self-reported match. Only
        # the dispute notice uses them.
        context["organizer_level"] = _organizer_settles(match)
        # As permissions._self_reported: the self_reported type too, so
        # never a direct match, which its players do not correct (#555).
        context["self_reported"] = Match.objects.filter(
            pk=match.pk,
            event__isnull=True,
            club__isnull=True,
            match_type=MatchType.SELF_REPORTED,
        ).exists()
    else:
        # The app that sent a direct match can vouch for it, unless it is
        # a trial match or names a Club that does not grant the app
        # (permissions.vouch_level, #558, #556).
        context["app_can_vouch"] = Match.objects.filter(
            direct_match_q(),
            may_name_its_club_q(),
            pk=match.pk,
            application_trial=False,
        ).exists()
    return render_email(prefix, account.email, context)


def render_dispute_notice(
    account: "_User", match: Match, *, team: str | None, ends_on: date
) -> EmailMultiAlternatives:
    """Tell ``account`` that ``match`` was disputed (#272).

    ``team`` is the recipient's team in the match, whose scores come
    first, or None for a member of the Event's Organizer, who sees team A
    first and the Organizer's wording. ``ends_on`` is the date the dispute
    ends on its own (the match is voided then). The email lists the
    match's OPEN Code, date, scores, and a link to it (``match_url``). It
    names no player, location, submitter, Event, Club, or Organizer, and
    quotes no text another person wrote.

    Refuses, with fixed text that names no address or code: an inactive
    Account (``is_active`` is read from the instance given, so pass a
    freshly fetched row), a match that is not disputed, and a match with
    no games.
    """
    if not account.is_active:
        raise ValueError("A dispute notice needs an active account.")
    if match.status != MatchStatus.DISPUTED:
        raise ValueError("A dispute notice is only for disputed matches.")
    return _notice(DISPUTE_NOTICE, account, match, team=team, ends_on=ends_on)


def render_hold_notice(
    account: "_User", match: Match, *, team: str | None, ends_on: date
) -> EmailMultiAlternatives:
    """Tell ``account`` that a possible duplicate flag holds ``match`` (#272).

    As ``render_dispute_notice``, with ``ends_on`` the date from which the
    hold ends on its own when the earlier of the two matches is confirmed
    (ADR 0034). The other match is never named. For a direct match its app
    can vouch for (#558), the email says so, and never names the app.
    Refuses an inactive
    Account, a voided match, and a match with no games, with fixed text.
    """
    if not account.is_active:
        raise ValueError("A hold notice needs an active account.")
    if match.status == MatchStatus.VOIDED:
        raise ValueError("A hold notice is not for a voided match.")
    return _notice(HOLD_NOTICE, account, match, team=team, ends_on=ends_on)


def _is_direct(match: Match) -> bool:
    """True when an app, not an organizer, made ``match`` count: a direct
    match (``direct_match_q``, #557, ADR 0128), or a player's report an
    app's direct submission confirmed (``DIRECT_DUPLICATE_RULE``, #558)."""
    if match.event_id is not None:
        return False
    if match.submitted_by_application_id is not None:
        return True
    return AuditEvent.objects.filter(
        target_content_type__app_label=Match._meta.app_label,
        target_content_type__model=Match._meta.model_name,
        target_object_id=str(match.pk),
        action=AuditAction.MATCH_CONFIRM,
        after__rule=DIRECT_DUPLICATE_RULE,
    ).exists()


def _rating_waits(matches: Sequence[Match]) -> dict[int, set[str]]:
    """The ``self_reported`` ones of ``matches``, by row id, each with the
    teams whose confirmation OPEN still waits for to rate it (#558).

    The engine rates a self-reported match only once a player on each team
    has a ``confirm`` row (ADR 0024, ``self_reported_unconfirmed``), also
    when an organizer's or an app's exact duplicate made it confirmed. The
    set is empty once both teams confirmed. One query for all of them, and
    none when no match is self-reported.
    """
    waits: dict[int, set[str]] = {
        match.pk: {Team.A.value, Team.B.value}
        for match in matches
        if match.match_type == MatchType.SELF_REPORTED
    }
    if not waits:
        return waits
    confirmed = MatchConfirmation.objects.filter(
        match__in=waits,
        decision=ConfirmationDecision.CONFIRM,
        match__participants__player=F("player"),
    ).values_list("match_id", "match__participants__team")
    for match_id, team in confirmed:
        waits[match_id].discard(team)
    return waits


_RATED_ONCE = "OPEN rates this match once a player on each team confirms it."
_CONFIRM_IT = "If the score is right, confirm it from its page."
_BOTH_CONFIRMED = "Both teams confirmed this match."


def _rating_note(
    match: Match, team: str | None, waits: Mapping[int, set[str]], *, mixed: bool
) -> str:
    """The recorded notice's line on rating ``match``, a player's report
    (``_rating_waits``); empty for any other match.

    One that still waits for a team says so, and asks ``team`` to confirm
    it when it has not and still can: a disputed match cannot be
    confirmed. One both teams confirmed has a line only in a ``mixed``
    list, whose introduction says the other matches count without a
    confirmation.
    """
    if match.pk not in waits:
        return ""
    missing = waits[match.pk]
    if not missing:
        return _BOTH_CONFIRMED if mixed else ""
    if match.status == MatchStatus.CONFIRMED and team in missing:
        return f"{_RATED_ONCE} {_CONFIRM_IT}"
    return _RATED_ONCE


def render_recorded_notice(
    player: Player, matches: Sequence[Match]
) -> EmailMultiAlternatives:
    """Tell a Player that a trusted submitter recorded matches for them (#208).

    A match from a verified Organizer's Event (or an approved application
    acting for it) counts at once, without the players' confirmation, and
    so does a direct match out of its application's trial (#557) and a
    trial match a moderator released (#371), so the players are
    told and can dispute a wrong one (ADR 0041). They are told too of a
    player's report that an organizer's or an application's exact
    duplicate confirmed (#558), which OPEN rates only once a player on
    each team confirms it. A pending trial match
    gets the confirmation request instead. No organizer stands behind a
    direct match, so for one the email claims none and offers no report
    (``_is_direct``); it never names the app. The
    introduction claims "without your confirmation" only for matches that
    are not a player's report, and a report gets its own line
    (``_rating_note``). Each
    Match is listed in the order given, as in the confirmation request:
    its OPEN Code, date, scores from the Player's side, and a link to it
    (``match_url``). The email says where the player turns it off
    (``settings_url``, #303); this only renders, so ``apps.matches.notices``
    and the digest decide who gets it. It names no player, location,
    submitter, Event, Club, or Organizer, and quotes no text another person
    wrote.

    Refuses, with fixed text that names no address or code: a Player
    whose Account is inactive (``is_active`` is read from the instance
    given, so pass a freshly fetched row), an empty list, the same Match
    more than once, a Match the Player did not play in, a Match that is
    neither confirmed nor disputed, and a Match with no games.
    """
    if not player.account.is_active:
        raise ValueError("A recorded match notice needs an active account.")
    if not matches:
        raise ValueError("A recorded match notice needs at least one match.")
    if len({match.pk for match in matches}) != len(matches):
        raise ValueError("A recorded match notice lists each match once.")
    waits = _rating_waits(matches)
    mixed = 0 < len(waits) < len(matches)
    lines: list[dict[str, object]] = []
    for match in matches:
        team = (
            match.participants.filter(player=player)
            .values_list("team", flat=True)
            .first()
        )
        if team is None:
            raise ValueError("The player did not play in every match.")
        if match.status not in (MatchStatus.CONFIRMED, MatchStatus.DISPUTED):
            raise ValueError(
                "A recorded match notice is only for confirmed or disputed matches."
            )
        line = _line_for(
            match, team, "A recorded match notice needs a match with games."
        )
        note = _rating_note(match, team, waits, mixed=mixed)
        lines.append({**vars(line), "rating_note": note})
    direct = [_is_direct(match) for match in matches]
    return render_email(
        RECORDED_NOTICE,
        player.account.email,
        {
            "matches": lines,
            "any_direct": any(direct),
            "all_direct": all(direct),
            "any_reports": bool(waits),
            "mixed_reports": mixed,
            "settings_url": settings_url(),
        },
    )


def render_void_notice(
    account: "_User", match: Match, *, team: str | None
) -> EmailMultiAlternatives:
    """Tell ``account`` that its Event's Organizer voided ``match`` (#566).

    ``team`` is the recipient's team in the match, whose scores come
    first. The email lists the match's OPEN Code, date, scores, and a link
    to it (``match_url``), says it no longer counts, and tells the player
    how to raise a wrong void: by disputing it until the date shown, when
    they can (#586), else with the organizer, or by reporting the
    organizer to OPEN. It says so when the organizer reviewed a dispute and
    kept the void. When no member can settle a dispute of it
    (``_organizer_settles``), it says that the organizer cannot bring it
    back right now, and
    promises no review. All of it is read from the stored match, so the same
    notice is right whenever it is sent. It names no player, location, submitter, Event,
    Club, or Organizer, and never quotes the Organizer's reason.

    Refuses, with fixed text that names no address or code: an inactive
    Account (``is_active`` is read from the instance given, so pass a
    freshly fetched row), a match that is not voided, and a match with no
    games.
    """
    if not account.is_active:
        raise ValueError("A void notice needs an active account.")
    if match.status != MatchStatus.VOIDED:
        raise ValueError("A void notice is only for voided matches.")
    scores = _scores(match, team)
    if not scores:
        raise ValueError("A void notice needs a match with games.")
    context: dict[str, object] = {
        "code": str(match.public_code),
        "played_on": match.played_on,
        "scores": scores,
        "url": match_url(match),
        "organizer_settles": _organizer_settles(match),
        **_void_context(account, match),
    }
    return render_email(VOID_NOTICE, account.email, context)


def _void_context(account: "_User", match: Match) -> dict[str, object]:
    """What a void notice says about disputing the void of ``match`` (#586).

    ``dispute_until`` is the last day ``account`` can dispute it, by
    ``dispute_void``'s rules, else None. ``upheld`` is true once the
    Organizer reviewed a dispute and kept the void."""
    rows = list(
        VoidDispute.objects.filter(match_id=match.pk).values_list(
            "player_id", "outcome"
        )
    )
    upheld = any(outcome == VoidDisputeOutcome.UPHELD for _, outcome in rows)
    context: dict[str, object] = {"dispute_until": None, "upheld": upheld}
    if any(outcome not in ("", VoidDisputeOutcome.WITHDRAWN) for _, outcome in rows):
        return context
    player = participant_player(account, match)
    if player is None or any(player_id == player.pk for player_id, _ in rows):
        return context
    voided_at = organizer_voided_at(match)
    if voided_at is not None:
        until = void_disputable_until(voided_at)
        if datetime.now(UTC).date() <= until:
            context["dispute_until"] = until
    return context


def render_void_dispute_notice(
    account: "_User", match: Match, *, team: str | None, ends_on: date
) -> EmailMultiAlternatives:
    """Tell ``account`` that a player disputed the Organizer's void of
    ``match`` (#586, ADR 0131).

    As ``render_dispute_notice``: ``team`` is None for a member of the
    Event's Organizer who may settle it. ``ends_on`` is the date the
    dispute ends on its own; the void then stands. When no member can
    settle it (``_organizer_settles``), a player is told that the
    organizer cannot bring the match back right now. It names no player,
    location, Event, Club, or Organizer, never says who disputed, and
    quotes no reason.

    Refuses, with fixed text: an inactive Account, a match with no open
    dispute of its void, and a match with no games.
    """
    if not account.is_active:
        raise ValueError("A void dispute notice needs an active account.")
    if (
        match.status != MatchStatus.VOIDED
        or not VoidDispute.objects.filter(match_id=match.pk, outcome="").exists()
    ):
        raise ValueError("A void dispute notice needs a void with an open dispute.")
    scores = _scores(match, team)
    if not scores:
        raise ValueError("A void dispute notice needs a match with games.")
    context: dict[str, object] = {
        "code": str(match.public_code),
        "played_on": match.played_on,
        "scores": scores,
        "url": match_url(match),
        "ends_on": ends_on,
        "as_organizer": team is None,
        "organizer_settles": _organizer_settles(match),
    }
    return render_email(VOID_DISPUTE_NOTICE, account.email, context)


@dataclass(frozen=True)
class DigestLine:
    """One match as the notice digest lists it. No player is named.

    ``team`` is the recipient's team in the match, or None for a member
    of the Event's Organizer, who sees team A first. ``ends_on`` is the
    date a dispute or hold ends on its own, or None.
    """

    match: Match
    team: str | None
    ends_on: date | None = None


def render_notice_digest(
    account: "_User", sections: Mapping[str, Sequence[DigestLine]]
) -> EmailMultiAlternatives:
    """One email listing an Account's waiting match notices (#37, ADR 0127).

    ``sections`` maps a notice kind (``DIGEST_SECTION_ORDER``) to its
    matches, in the order to list them. Each section has one fixed
    paragraph drawn from its notice's own email, then each match's OPEN
    Code, date, scores (the recipient's team first, or team A first for
    an Organizer member), the date a dispute or hold ends on its own, the
    last day to dispute a void (#586), that the organizer cannot
    bring a match back right now when no member can settle its dispute
    (``_organizer_settles``), the line
    on rating a
    recorded report (``_rating_note``), and ``match_url``. Only the
    recorded section says where to turn its emails off (``settings_url``,
    #303). It names no player, location, submitter, Event,
    Club, or Organizer, and quotes no text another person wrote.

    Refuses, with fixed text: an inactive Account, no matches, an unknown
    kind, and a match with no games.
    """
    if not account.is_active:
        raise ValueError("A notice digest needs an active account.")
    if set(sections) - set(DIGEST_SECTION_ORDER):
        raise ValueError("A notice digest lists match notices only.")
    if not any(sections.values()):
        raise ValueError("A notice digest needs at least one match.")
    rendered = []
    any_player = any_organizer = False
    for kind in DIGEST_SECTION_ORDER:
        lines = []
        # The disputed voids no member can settle, by row id (#761).
        final = (
            {
                line.match.pk
                for line in sections.get(kind, ())
                if not _organizer_settles(line.match)
            }
            if kind == "match_void_disputed"
            else set()
        )
        # Only the recorded section says when a match is rated (#558).
        waits = (
            _rating_waits([line.match for line in sections.get(kind, ())])
            if kind == "match_recorded"
            else {}
        )
        mixed = 0 < len(waits) < len(sections.get(kind, ()))
        for line in sections.get(kind, ()):
            any_player |= line.team is not None
            any_organizer |= line.team is None
            scores = _scores(line.match, line.team)
            if not scores:
                raise ValueError("A notice digest needs matches with games.")
            lines.append(
                {
                    "code": str(line.match.public_code),
                    "played_on": line.match.played_on,
                    "scores": scores,
                    "url": match_url(line.match),
                    "ends_on": line.ends_on,
                    "as_organizer": line.team is None,
                    "cannot_return": line.match.pk in final,
                    "rating_note": _rating_note(
                        line.match, line.team, waits, mixed=mixed
                    ),
                    **(
                        _void_context(account, line.match)
                        if kind == "match_voided"
                        else {}
                    ),
                }
            )
        if lines:
            rendered.append(
                {
                    "kind": kind,
                    "matches": lines,
                    # The recorded section claims an organizer only when
                    # one recorded every match in it (#557). No other
                    # section asks, so none reads the audit log for it.
                    "any_direct": kind == "match_recorded"
                    and any(_is_direct(line.match) for line in sections[kind]),
                    "any_reports": bool(waits),
                    "mixed_reports": mixed,
                    "any_final": any(line["cannot_return"] for line in lines),
                    "all_final": all(line["cannot_return"] for line in lines),
                }
            )
    context = {
        "sections": rendered,
        "any_player": any_player,
        "any_organizer": any_organizer,
        "settings_url": settings_url(),
    }
    return render_email(NOTICE_DIGEST, account.email, context)
