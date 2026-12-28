"""Which Clubs are shown (#888, ADR 0171): the one rule for a Club a
moderator took down.

A taken-down Club (``Club.taken_down_at`` set, only by
``apps.clubs.club_moderation``) reads as one that does not exist to
everyone but its own admins, who still read it and can remove its admins,
grants, and picture (#885), but change nothing else. It gives no consent: its grants stay stored and count again after a put back.
Recorded matches, existing Events, and a player's own data export keep
naming it.

Read Clubs only through this module:

- ``shown_clubs()`` for a Club somebody names or looks up;
- ``shown_club_q("club__")`` on a grant, or on any other row that is worth
  something only while its Club is shown;
- ``clubs_readable_by(account)`` where the Club's own admins read it too;
- ``hold_shown_club(club_id)`` in a transaction that makes a row naming the
  Club, so a take down at the same moment is waited for.

A test lists every other use of the Club and Club grant tables.
"""

from typing import TYPE_CHECKING

from django.db import connection
from django.db.models import Exists, OuterRef, Q, QuerySet

from apps.clubs.models import Club, ClubRole, ClubRoleKind

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


def shown_club_q(prefix: str = "") -> Q:
    """Clubs that are not taken down, as a filter. ``prefix`` is the lookup
    path to the Club (``"club__"`` on a grant), empty on Clubs."""
    return Q(**{f"{prefix}taken_down_at__isnull": True})


def shown_clubs() -> QuerySet[Club]:
    """Every Club that is not taken down."""
    return Club.objects.filter(shown_club_q())


def clubs_readable_by(account: "_User") -> QuerySet[Club]:
    """The Clubs ``account`` may read: every shown one, and any it is an
    admin of, with or without MFA, as in ``list_my_clubs``."""
    own = ClubRole.objects.filter(
        club_id=OuterRef("pk"), account_id=account.pk, role=ClubRoleKind.ADMIN
    )
    return Club.objects.filter(shown_club_q() | Exists(own))


def hold_shown_club(club_id: int) -> bool:
    """Hold the Club row ``FOR KEY SHARE`` until the transaction ends, and
    return whether it exists and is shown.

    Call it in the transaction that makes a row naming the Club. A take down
    and a delete hold the row ``FOR UPDATE``, so one that came first is
    waited for and then read (Postgres checks the condition again), and one
    that comes later waits for this transaction. Django has no share modes,
    so this is raw SQL, as in ``apps.accounts.locks``.
    """
    table = connection.ops.quote_name(Club._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {table} WHERE id = %s AND taken_down_at IS NULL "  # noqa: S608 - table name from the model, value is a parameter
            "FOR KEY SHARE",
            [club_id],
        )
        return cursor.fetchone() is not None
