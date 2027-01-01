"""Unusual submission rules: signal flags on trusted submitters' matches (#206).

A match with an Event comes from a trusted submitter (its verified
Organizer's member, or an approved application acting for it, ADR 0021)
and counts at once, or, during its Organizer's trial, once a player on
each team confirms it (ADR 0064). A direct match (no Event, from an
application with direct authority, ADR 0128, #555) is a trusted
submission too, and counts the same way: at once, or, during the
application's trial, once its players confirm it (#557).
``record_match()`` calls ``flag_unusual_submission``
on each new one, last in its write transaction, under the submitter's
advisory lock, and it writes one ``unusual_submission`` flag per rule
that fires (ADR 0049):

- ``first_matches``: the match is among the first
  ``UNUSUAL_SUBMISSION_FIRST_MATCHES`` on its Organizer's Events created
  since the Organizer's current ``verified_at`` (so a new verification
  restarts the count), or, for an application, among its first that many
  since its ``approved_at``. One flag when both fire. A direct
  match has no Organizer, so it never uses up an Organizer's count.
- ``large_batch``: the match's Submission Batch expects more than
  ``UNUSUAL_SUBMISSION_BATCH_SIZE`` matches (its stored
  ``expected_size``), so every match of a large upload is flagged from
  the first row.
- ``daily_volume``: the submitter (Account or application) has recorded
  more than ``UNUSUAL_SUBMISSION_DAILY_MATCHES`` matches on the new
  match's UTC ``created_at`` day; the match past that number and every
  later one that day are flagged.
- ``player_daily_matches`` (#207, ADR 0052): one of the match's players
  has more than ``UNUSUAL_SUBMISSION_PLAYER_DAILY_MATCHES`` matches on the
  match's ``played_on``, the new match included. One flag, however many
  players are past the number.
- ``same_scores`` (#712, ADR 0148): the same sender already has a match
  with the same teams, date, and scores that is not voided: the same
  application, or a member who sent one for the same Event. It may be a
  real second match, or one match sent twice under two external ids or
  two match numbers.

Except for ``player_daily_matches`` and ``same_scores``, every count includes only new
trusted submissions that correct nothing (``_new_submissions``). For a
match with an Event they are matches with an Event, as before #555, so
an application's direct matches never flag its Event matches (the
Organizer review and Re-reviews count those flags); a direct match's
counts take both, the application's whole daily volume, since the
application is one submitter (decision D4 on #555, kept by #560)
(``_counted_with``). An ``edit_match()``
correction keeps its original's submitter and Event with a new
``created_at``, but it is not a new submission, so it never uses up a
first count or raises a daily number; a player's self-submission (no
Event) is not a trusted submission. Matches in any status count, voided
ones too, and the new match itself. ``player_daily_matches`` counts
every match a player played that day that is not voided, in any other
status, self-reported matches included, so a player's own submissions
count toward it. A correction counts in place of the original it voided,
so each real match counts once and editing it does not drop it from the
count; the correction itself is never flagged. It takes no per-player lock:
the submitter lock does not make it exact, and two concurrent
submissions of one player's matches may each miss the other, which errs
toward no flag (ADR 0052). Values are read from the database by id, and
thresholds from settings at call time.

A flag is a signal only (``SIGNAL_FLAG_REASONS``): it never holds a match
from counting (``Match.objects.counted()`` ignores it), changes no
rating or status, sends no signal or notice, writes no Audit Event, and
no API response shows it. The submitter is never refused or limited.
Moderators see these flags only as counts: in the Organizer review
(``apps.clubs.reports.organizer_review``, ADR 0037), on a review that they
opened and in its email (``apps.clubs.review_emails``, ADR 0184), and as
daily totals of OPEN by rule on the Operations pages (#813). All but
``first_matches`` flags also count toward a Re-review of a verified
Organizer, for a match with an Event (``apps.clubs.rereviews``, ADR 0064
as amended on #394), or toward an app review of the application, for a
direct match (``apps.partners.reviews``, #560, ADR 0128).

Nothing here reads payment status (CLAUDE.md, hard rule 7).
"""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

from django.conf import settings
from django.db.models import Q, QuerySet
from oauth2_provider.models import get_application_model

from apps.events.models import Event
from apps.matches.models import (
    FlagReason,
    FlagRule,
    Match,
    MatchFlag,
    MatchParticipant,
    MatchStatus,
    SubmissionBatch,
    direct_match_q,
)

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication


def _new_submissions() -> QuerySet[Match]:
    """Matches recorded as new trusted submissions: with an Event, or
    direct (ADR 0128, #555), and not a correction. Any status, voided
    included."""
    return Match.objects.filter(
        Q(event__isnull=False) | direct_match_q(), corrects__isnull=True
    )


def _counted_with(match: Match) -> QuerySet[Match]:
    """The new submissions ``match``'s counts take: for a match with an
    Event, only matches with an Event, as before #555, so an app's direct
    matches never flag its Event matches, whose flags the Organizer review
    and Re-reviews count; for a direct match, every new trusted submission,
    since the application is one submitter (decision D4 on #555, kept by
    #560, whose app reviews count only the flags on direct matches)."""
    if match.event_id is not None:
        return _new_submissions().filter(event__isnull=False)
    return _new_submissions()


def _trusted(match: Match) -> bool:
    """True for a match with an Event, or a direct match."""
    return match.event_id is not None or match.submitted_by_application_id is not None


def _within_first(
    rows: QuerySet[Match] | QuerySet[MatchParticipant], number: int
) -> bool:
    """True when ``rows``, the new match among them, are at most ``number``.

    Reads at most ``number + 1`` rows.
    """
    return rows.values("pk")[: number + 1].count() <= number


def _first_matches(match: Match) -> bool:
    number = settings.UNUSUAL_SUBMISSION_FIRST_MATCHES
    if not _trusted(match):
        return False
    # A direct match has no Event, so no Organizer count (#555).
    organizer = (
        Event.objects.filter(pk=match.event_id)
        .values("organizer_id", "organizer__verified_at")
        .first()
        if match.event_id is not None
        else None
    )
    if organizer is not None and organizer["organizer__verified_at"] is not None:
        since: datetime = organizer["organizer__verified_at"]
        if _within_first(
            _new_submissions().filter(
                event__organizer_id=organizer["organizer_id"], created_at__gte=since
            ),
            number,
        ):
            return True
    if match.submitted_by_application_id is None:
        return False
    # The application model is PartnerApplication (CLAUDE.md ordering rules).
    applications = cast("type[PartnerApplication]", get_application_model())
    approved_at = (
        applications.objects.filter(pk=match.submitted_by_application_id)
        .values_list("approved_at", flat=True)
        .first()
    )
    if approved_at is None:
        return False
    return _within_first(
        _counted_with(match).filter(
            submitted_by_application_id=match.submitted_by_application_id,
            created_at__gte=approved_at,
        ),
        number,
    )


def _large_batch(match: Match) -> bool:
    if match.submission_batch_id is None:
        return False
    expected = (
        SubmissionBatch.objects.filter(pk=match.submission_batch_id)
        .values_list("expected_size", flat=True)
        .first()
    )
    return expected is not None and expected > settings.UNUSUAL_SUBMISSION_BATCH_SIZE


def _daily_volume(match: Match) -> bool:
    number = settings.UNUSUAL_SUBMISSION_DAILY_MATCHES
    day = match.created_at.astimezone(UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    if match.submitted_by_user_id is not None:
        submitted = _counted_with(match).filter(
            submitted_by_user_id=match.submitted_by_user_id
        )
    elif match.submitted_by_application_id is not None:
        submitted = _counted_with(match).filter(
            submitted_by_application_id=match.submitted_by_application_id
        )
    else:
        return False
    return not _within_first(
        submitted.filter(created_at__gte=day, created_at__lt=day + timedelta(days=1)),
        number,
    )


def _player_daily_matches(match: Match) -> bool:
    number = settings.UNUSUAL_SUBMISSION_PLAYER_DAILY_MATCHES
    player_ids = MatchParticipant.objects.filter(match_id=match.pk).values_list(
        "player_id", flat=True
    )
    for player_id in player_ids:
        played = MatchParticipant.objects.filter(
            player_id=player_id,
            match__played_on=match.played_on,
        ).exclude(match__status=MatchStatus.VOIDED)
        if not _within_first(played, number):
            return True
    return False


def _same_scores(match: Match) -> bool:
    if not match.fingerprint:
        return False
    same = (
        Match.objects.filter(fingerprint=match.fingerprint)
        .exclude(pk=match.pk)
        .exclude(status=MatchStatus.VOIDED)
    )
    if match.submitted_by_application_id is not None:
        return same.filter(
            submitted_by_application_id=match.submitted_by_application_id
        ).exists()
    if match.event_id is None:
        return False
    return same.filter(
        event_id=match.event_id, submitted_by_user__isnull=False
    ).exists()


def unusual_rules(match: Match) -> list[FlagRule]:
    """The rules that fire for ``match``, a new stored match with an Event
    or a new direct match."""
    rules: list[FlagRule] = []
    if _first_matches(match):
        rules.append(FlagRule.FIRST_MATCHES)
    if _large_batch(match):
        rules.append(FlagRule.LARGE_BATCH)
    if _daily_volume(match):
        rules.append(FlagRule.DAILY_VOLUME)
    if _player_daily_matches(match):
        rules.append(FlagRule.PLAYER_DAILY_MATCHES)
    if _same_scores(match):
        rules.append(FlagRule.SAME_SCORES)
    return rules


def flag_unusual_submission(match: Match) -> list[MatchFlag]:
    """Write one ``unusual_submission`` flag per rule that fires for ``match``.

    Call it only from ``record_match()``, for a new match with an Event
    or a new direct match (#555), last in its write transaction and under
    the submitter's advisory lock
    (``apps.matches.services.submitter_lock_key``), so one submitter's
    concurrent submissions count each other. Returns the flags written; a
    self-submission (no Event, an Account) gets none.
    """
    if not _trusted(match):
        return []
    return MatchFlag.objects.bulk_create(
        [
            MatchFlag(match=match, reason=FlagReason.UNUSUAL_SUBMISSION, rule=rule)
            for rule in unusual_rules(match)
        ]
    )
