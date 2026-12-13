"""The signal the rating services send when a stored rating changes (#85).

``rating_changed`` is sent with ``sender=RatingHistory`` and:

- ``history``: the ``RatingHistory`` row the change appended;
- ``previous``: the rating before the change as an unsaved
  ``RatingState``, or None for a first rating;
- ``state``: the stored ``RatingState`` after it, or None when a replay
  removed the rating.

It is sent once for each history row, by ``apply_rating()`` and the
replay's removal, and never when nothing was written. A replay moves
``calculated_as_of`` on every rating it produces, so many of its changes
hold the same rating: a receiver decides what matters to it.

Timing contract: as in ``apps.matches.signals``. It is sent synchronously
inside the transaction that made the change, after the rows and the Audit
Event, while the Player row is locked. A receiver that raises rolls the
change back, and for a replay the whole replay. It enqueues work only with
``transaction.on_commit``.
"""

from django.dispatch import Signal

rating_changed = Signal()
