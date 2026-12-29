"""Which Events a Club's page shows (#260, ADR 0147): one rule, in
``club_events()``.

Two operations use it, so they always agree: the Club's list of Events
(``list_club_events``) and its list of matches (``list_club_matches``, #905,
ADR 0177), which lists a match for its Event only while this rule shows that
Event.

It imports only models, so ``apps.matches`` can use it.
"""

from django.db.models import Exists, OuterRef, QuerySet

from apps.clubs.models import ClubOrganizerGrant, OrganizerMember
from apps.events.models import Event


def club_events(club_id: int) -> QuerySet[Event]:
    """The Club's Events that every signed-in Account may be shown, in no
    order: those whose Organizer is verified, holds this Club's Club
    Organizer Grant, and has a member in either role.

    It takes no viewer, on purpose: everyone gets the same answer. It does
    not look at a take down: find the Club first with
    ``apps.clubs.visibility.clubs_readable_by``.
    """
    # Exists, not joins: an Organizer has several grants and members.
    granted = ClubOrganizerGrant.objects.filter(
        club_id=OuterRef("club_id"), organizer_id=OuterRef("organizer_id")
    )
    has_member = OrganizerMember.objects.filter(organizer_id=OuterRef("organizer_id"))
    return Event.objects.filter(
        Exists(granted),
        Exists(has_member),
        club_id=club_id,
        organizer__verified_at__isnull=False,
    )
