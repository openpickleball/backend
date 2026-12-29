"""A Club's Events, on ``club_events_router`` (#260, ADR 0147), mounted at
/api/v1/clubs beside ``apps.clubs.club_api``'s router.

- ``GET /clubs/{code}/events`` (``list_club_events``): the Events a Club
  hosts, for any signed-in Account, with no role or MFA, like
  ``get_club``.

The router is here because ``apps.events`` imports ``apps.clubs``, never
the other way round.

An Event shows only while its Organizer is verified, holds this Club's
Club Organizer Grant, and has a member in either role, all read on each
request. Account deletion can leave a verified Organizer with no member,
and then nobody can rename or delete its Events. The answer never says
that an Event was left out, and never names an Organizer, by name or by
OPEN Code.
"""

from django.db.models import Exists, OuterRef, QuerySet
from django.http import HttpRequest
from ninja import Router
from ninja.pagination import paginate

from apps.clubs.club_api import ClubCode
from apps.clubs.models import ClubOrganizerGrant, OrganizerMember
from apps.clubs.visibility import clubs_readable_by
from apps.events.api import EventPagination
from apps.events.models import Event
from apps.events.schemas import ClubEventOut, club_event_out
from apps.matches.api import request_account
from apps.public_ids.api import get_by_public_code
from config.api_errors import ErrorResponse
from config.auth import account_auth
from config.throttling import account_throttle

club_events_router = Router(
    tags=["events"], auth=account_auth, throttle=account_throttle
)


class ClubEventPagination(EventPagination):
    """The same paging, with each Event as ``ClubEventOut``."""

    to_out = staticmethod(club_event_out)


@club_events_router.get(
    "/{code}/events",
    response={200: list[ClubEventOut], 404: ErrorResponse},
    operation_id="list_club_events",
)
@paginate(ClubEventPagination)
def list_club_events(request: HttpRequest, code: ClubCode) -> QuerySet[Event]:
    """The Events at a Club, past and future. Newest start date first.

    For any signed-in Account. Lists the Events of verified organizers
    that the Club allows to name it and that still have a member. An
    Event's organizer is not shown.
    An unknown code gets 404, and so does a Club OPEN moderators took down,
    except for its own admins.
    """
    readable = clubs_readable_by(request_account(request))
    club = get_by_public_code(readable.only("pk"), code)
    # Exists, not joins: an Organizer has several grants and members.
    granted = ClubOrganizerGrant.objects.filter(
        club_id=OuterRef("club_id"), organizer_id=OuterRef("organizer_id")
    )
    has_member = OrganizerMember.objects.filter(organizer_id=OuterRef("organizer_id"))
    return Event.objects.filter(
        Exists(granted),
        Exists(has_member),
        club_id=club.pk,
        organizer__verified_at__isnull=False,
    ).order_by("-start_date", "-pk")
