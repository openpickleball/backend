"""How the partner match endpoints (#32) load and show matches.

A partner sees a match in the open submission format's
``SubmittedMatchOut``. Each match is loaded with its Event, Club,
participants (with each Player's Account), and games, and annotated with
two values computed in SQL:

- ``partner_held``: an open possible duplicate flag holds it
  (``workflow.held_condition``, the rule ``counted()`` applies). The
  other match of a flag is never named (ADR 0011).
- ``partner_correction``: the OPEN Code of the match that corrects it
  (``Match.corrects``), only when the same application submitted that
  correction; else null.

A Player is named by OPEN Code only when ``shared_with_partners`` allows
it, and by the application's own platform player ID only through
``shared_platform_player_ids`` for the Organizer of the match's Event.
No rating, name, or birth date is ever shown. A page of matches runs one
platform ID query per distinct Organizer on it, so the query count does
not grow with the number of matches or players.
"""

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Annotated, Any

from django.db.models import (
    BooleanField,
    ExpressionWrapper,
    OuterRef,
    Prefetch,
    QuerySet,
    Subquery,
)
from django.http import HttpRequest
from ninja import Field, Schema
from ninja.pagination import LimitOffsetPagination
from pydantic import BeforeValidator

from apps.matches.models import Match, MatchParticipant
from apps.matches.schemas import _at_most
from apps.matches.submission_format import (
    PlayerRefOut,
    SubmittedMatchOut,
    submitted_match_out,
)
from apps.matches.workflow import held_condition
from apps.platform_links.services import shared_platform_player_ids
from apps.players.sharing import shared_with_partners

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

PARTNER_PAGE_SIZE = 20
# The bulk endpoint's limit (#72): a platform re-checks one bulk request's
# matches with one read.
PARTNER_EXTERNAL_ID_FILTER_MAX = 100
EXTERNAL_ID_FILTER_MESSAGE = (
    f"Enter at most {PARTNER_EXTERNAL_ID_FILTER_MAX} external IDs."
)

ExternalIdFilter = Annotated[
    list[str],
    BeforeValidator(
        _at_most(PARTNER_EXTERNAL_ID_FILTER_MAX, EXTERNAL_ID_FILTER_MESSAGE)
    ),
    Field(json_schema_extra={"maxItems": PARTNER_EXTERNAL_ID_FILTER_MAX}),
]
PARTNER_MAX_PAGE_SIZE = 100
# Postgres takes a bigint OFFSET: a larger one would fail in the database.
PARTNER_MAX_OFFSET = 2**63 - 1


def partner_matches(application: "PartnerApplication") -> QuerySet[Match]:
    """Every Match, loaded and annotated for a response to ``application``.

    Not limited to the application's own submissions: the submission
    endpoint also loads a self-reported match it confirmed. The reads
    use ``own_matches``.
    """
    return (
        Match.objects.select_related("event", "club")
        .prefetch_related(
            Prefetch(
                "participants",
                queryset=MatchParticipant.objects.select_related("player__account"),
            ),
            "games",
        )
        .annotate(
            partner_held=ExpressionWrapper(
                held_condition(), output_field=BooleanField()
            ),
            partner_correction=Subquery(
                Match.objects.filter(
                    corrects_id=OuterRef("pk"),
                    submitted_by_application_id=application.pk,
                )
                .order_by("pk")
                .values("public_code")[:1]
            ),
        )
    )


def own_matches(application: "PartnerApplication") -> QuerySet[Match]:
    """The matches ``application`` submitted, in any status, newest first."""
    return partner_matches(application).filter(
        submitted_by_application_id=application.pk
    )


def partner_matches_out(
    application: "PartnerApplication",
    matches: Sequence[Match],
    *,
    organizer_id: int | None = None,
    show_correction: bool = True,
) -> list[SubmittedMatchOut]:
    """``matches`` (loaded by ``partner_matches``) as ``application`` sees
    them.

    Platform player IDs come from the links of each match's Event's
    Organizer, none for a match with no Event. ``organizer_id`` replaces
    that Organizer for every match: the submission endpoint passes the
    resolved Event's Organizer, since a self-reported match it confirmed
    has no Event of its own, and ``show_correction=False``, since its
    response never names a correction.
    """

    def organizer_of(match: Match) -> int | None:
        if organizer_id is not None:
            return organizer_id
        return match.event.organizer_id if match.event is not None else None

    players: dict[int, list[Any]] = {}
    for match in matches:
        owner = organizer_of(match)
        if owner is not None:
            players.setdefault(owner, []).extend(
                participant.player for participant in match.participants.all()
            )
    shared = {
        owner: shared_platform_player_ids(application, owner, named)
        for owner, named in players.items()
    }

    def out(match: Match) -> SubmittedMatchOut:
        owner = organizer_of(match)
        ids = shared.get(owner, {}) if owner is not None else {}

        def player_ref(participant: MatchParticipant) -> PlayerRefOut:
            player = participant.player
            return PlayerRefOut(
                code=player.public_code if shared_with_partners(player) else None,
                platform_player_id=ids.get(player.pk),
            )

        return submitted_match_out(
            match,
            held=bool(getattr(match, "partner_held", False)),
            player_ref=player_ref,
            correction=(
                getattr(match, "partner_correction", None) if show_correction else None
            ),
        )

    return [out(match) for match in matches]


class PartnerMatchPagination(LimitOffsetPagination):
    """Limit and offset paging of a partner's own matches.

    Each page's matches become ``SubmittedMatchOut`` as the token's
    application sees them.
    """

    class Input(Schema):
        limit: int = Field(PARTNER_PAGE_SIZE, ge=1, le=PARTNER_MAX_PAGE_SIZE)
        offset: int = Field(0, ge=0, le=PARTNER_MAX_OFFSET)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(max_limit=PARTNER_MAX_PAGE_SIZE, **kwargs)

    def paginate_queryset(
        self,
        queryset: QuerySet[Match],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        page = super().paginate_queryset(queryset, pagination, request, **params)
        # The token's application, as ``partner_application`` reads it.
        application = request.auth.application  # type: ignore[attr-defined]
        items: Iterable[Match] = page[self.items_attribute]
        page[self.items_attribute] = partner_matches_out(application, list(items))
        return page
