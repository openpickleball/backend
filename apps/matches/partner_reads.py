"""How the partner match endpoints (#32) load and show matches.

A partner sees a match in the open submission format's
``SubmittedMatchOut``. Each match is loaded with its Event, Club,
participants (with each Player's Account), and games, and annotated with
two values computed in SQL:

- ``partner_held``: it is not voided, and an open possible duplicate
  flag holds it (``workflow.held_condition``, the rule ``counted()``
  applies). The
  other match of a flag is never named (ADR 0011).
- ``partner_correction``: the OPEN Code of the match that corrects it
  (``Match.corrects``), only when the same application submitted that
  correction; else null.

A Player is named by OPEN Code only when ``shared_with_partners`` allows
it, and by the application's own platform player ID only when that also
holds and the player linked the ID through Log in with OPEN (#75) or the
Organizer of the match's Event has a confirmed, unsuperseded link. A
match with no Event (a direct match, #555, ADR 0128) shows only the
player's own link: its players are listed under no Organizer (``None``).
No rating, name, or birth date is ever shown. A page of matches reads
every platform ID with one ``shared_platform_player_ids_by_organizer``
query, keyed by Organizer and Player, whatever its matches, players, and
Organizers, so the query count does not grow with them.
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
from ninja.errors import ValidationError as NinjaValidationError
from ninja.pagination import LimitOffsetPagination
from pydantic import WithJsonSchema

from apps.matches.models import Match, MatchParticipant, MatchStatus
from apps.matches.permissions import partner_readable
from apps.matches.submission_format import (
    PARTNER_BULK_MAX,
    ExternalId,
    PlayerRefOut,
    SubmittedMatchOut,
    submitted_match_out,
)
from apps.matches.workflow import held_condition
from apps.partners.auth import partner_application
from apps.platform_links.services import shared_platform_player_ids_by_organizer
from apps.players.sharing import shared_with_partners

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

PARTNER_PAGE_SIZE = 20
PARTNER_MAX_PAGE_SIZE = 100
# Postgres takes a bigint OFFSET: a larger one would fail in the database.
PARTNER_MAX_OFFSET = 2**63 - 1
# The bulk endpoint's limit (#72): a platform re-checks one bulk request's
# matches with one read.
PARTNER_EXTERNAL_ID_FILTER_MAX = PARTNER_BULK_MAX
# gunicorn's request line limit (``limit_request_line`` in gunicorn.conf.py,
# its non-zero maximum, ADR 0091). gunicorn answers a longer request line
# (method, path, query, and version) with its own 414 before Django runs.
REQUEST_LINE_MAX = 8190
# The longest external ID, in ASCII characters that need no percent
# encoding, of which 100 still fit that request line in a GET of the match
# list. Longer IDs fit fewer per request. A test pins it against the real
# gunicorn.
EXTERNAL_ID_FILTER_ID_LENGTH = 68
EXTERNAL_ID_FILTER_MESSAGE = (
    f"Enter at most {PARTNER_EXTERNAL_ID_FILTER_MAX} external IDs."
)

# Each value passes the submitted ``external_id``'s own rule (no control
# character, not blank, no space at either end, at most 128 characters),
# with the same fixed text, so a NUL never reaches Postgres. The count is
# checked by ``check_external_id_count``: ninja reads a repeated query
# parameter only when its type is a plain list.
ExternalIdFilter = list[ExternalId] | None

# A match status as a partner filters by it: the values only, so the
# OpenAPI document shows no internal description of ``MatchStatus``.
PartnerMatchStatus = Annotated[
    MatchStatus,
    WithJsonSchema({"type": "string", "enum": [str(v) for v in MatchStatus]}),
]


def check_external_id_count(values: list[str] | None) -> None:
    """Refuse more than ``PARTNER_EXTERNAL_ID_FILTER_MAX`` external IDs
    with a fixed-text 422 on ``query.external_id``."""
    if values is not None and len(values) > PARTNER_EXTERNAL_ID_FILTER_MAX:
        raise NinjaValidationError(
            [
                {
                    "loc": ("query", "external_id"),
                    "type": "too_long",
                    "msg": EXTERNAL_ID_FILTER_MESSAGE,
                }
            ]
        )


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
    """The matches ``application`` submitted and may still read
    (``permissions.partner_readable``: its Event's Organizer still owns it
    or grants it, or it has no Event, #555), in any status, newest first
    (``-created_at``, then ``-pk``)."""
    return (
        partner_matches(application)
        .filter(partner_readable(application))
        .order_by("-created_at", "-pk")
    )


def filter_held(matches: QuerySet[Match], *, held: bool) -> QuerySet[Match]:
    """``matches`` a possible duplicate holds (``held``), or the others."""
    condition = held_condition()
    return matches.filter(condition) if held else matches.exclude(condition)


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
    Organizer and the player's own link; for a match with no Event, only
    the player's own link (``None``, #555). ``organizer_id`` replaces
    that Organizer for every match: the submission endpoint passes the
    resolved Event's Organizer, since a self-reported match it confirmed
    has no Event of its own (None for a direct match, which uses its
    own), and ``show_correction=False``, since its response never names
    a correction.
    """

    def organizer_of(match: Match) -> int | None:
        if organizer_id is not None:
            return organizer_id
        return match.event.organizer_id if match.event is not None else None

    players: dict[int | None, list[Any]] = {}
    for match in matches:
        players.setdefault(organizer_of(match), []).extend(
            participant.player for participant in match.participants.all()
        )
    shared = shared_platform_player_ids_by_organizer(application, players)

    def out(match: Match) -> SubmittedMatchOut:
        owner = organizer_of(match)

        def player_ref(participant: MatchParticipant) -> PlayerRefOut:
            player = participant.player
            # A player whose code is hidden never gets a platform ID; the
            # link query applies the same rule (``apps.players.sharing``).
            if not shared_with_partners(player):
                return PlayerRefOut(code=None, platform_player_id=None)
            return PlayerRefOut(
                code=player.public_code,
                platform_player_id=shared.get((owner, player.pk)),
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
        application = partner_application(request)
        items: Iterable[Match] = page[self.items_attribute]
        page[self.items_attribute] = partner_matches_out(application, list(items))
        return page
