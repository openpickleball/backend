"""Signals the match workflow sends (#26): two when what counts changes,
two for each correction and void, whether or not the match counted, and
one when a confirmed self-reported match gets its last team's
confirmation.

``match_confirmed`` is sent with ``sender=Match`` and ``match``, the Match
that became confirmed: a pending match confirmed by both teams or by an
organizer, a trial match a moderator released (#371), a match created
confirmed by ``record_match()``, an existing
pending match confirmed by an Organizer member's same single submission, a disputed
match the Event's verified Organizer resolved as confirmed, and a
confirmed correction of a match that was not counting (such as a
disputed match corrected by the Organizer), and a disputed
match that is confirmed again because its last open dispute was withdrawn
(``withdraw_dispute``). It is sent once per confirmation, never for a
repeated confirm.

``match_changed`` is sent with ``sender=Match``, ``match``,
``earliest_date`` (the earliest ``played_on`` whose ratings the change can
affect), and ``change``, a ``MatchChange``:

- ``void``, ``edit``, ``dispute``: a match that was counting was voided,
  corrected (``match`` is the old one; ``earliest_date`` is the earlier of
  the old and new dates), or disputed;
- ``hold``: a match that was counting is now held by a possible
  duplicate flag: a new one, or one to a player's report that was
  confirmed since, or that wakes because its last twin (a trusted match
  with the same scores) was voided or corrected (#712);
- ``release``: a match held by a possible duplicate flag counts again,
  because the match that held it was voided, because both its matches
  were vouched for (``vouch_for_match``), because the sender of one sent
  the other one too (``settle_restated``, #712), because the player's
  report that held it is disputed, or because a trusted match with that
  report's scores arrived, by a submission or a correction: the report is
  told again, so it holds nothing (#712).

The workflow sends at most one ``match_changed`` per match per call.

Those two say what counts. The next two say what happened to a match,
whether or not it was counting (the webhook events, #85, ADR 0135):

``match_corrected`` is sent with ``sender=Match``, ``match`` (the old
match, now voided), and ``correction`` (the new one, confirmed or
pending), once for each ``edit_match()``. When the correction is created
confirmed and the old match was not counting, ``match_confirmed`` is sent
for it too, with ``correction=True``, so a receiver of both can tell it
is one change. A correction created pending is confirmed later by its own
``match_confirmed``, without the flag: that is a second change.

``match_voided`` is sent with ``sender=Match`` and ``match``, once for
each match voided with no correction: ``void_match()``, a dispute
resolved as voided, a moderator's bulk void, a revocation's void, and
expiry. It is not sent for a correction.

``match_teams_confirmed`` is sent with ``sender=Match`` and ``match``,
once, when a participant's confirmation completes both teams on a
self-reported match that was already confirmed (a trusted submitter's
exact duplicate confirmed it, #647, ADR 0024). The engine rates a
self-reported match only once a player on each team confirmed it, so
this is when it can be rated. ``match_confirmed`` is not sent, since the
status does not change. It is for the rating update only, not a webhook
event.

Timing contract: every signal is sent synchronously with ``Signal.send``
inside the transaction that made the change, after the rows and the Audit
Event are written. A receiver may write rows in that transaction (the
webhook outbox, #85) and should enqueue work with
``transaction.on_commit`` (rating recalculation, #46 and #47). A receiver
that raises rolls the whole change back, and a rolled back change leaves
nothing of its receivers' work.
"""

from enum import StrEnum

from django.dispatch import Signal


class MatchChange(StrEnum):
    """Why ``match_changed`` was sent."""

    VOID = "void"
    EDIT = "edit"
    DISPUTE = "dispute"
    HOLD = "hold"
    RELEASE = "release"


match_confirmed = Signal()
match_changed = Signal()
match_corrected = Signal()
match_voided = Signal()
match_teams_confirmed = Signal()
