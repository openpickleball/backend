"""Platform player ID links (#82, #75).

They name OPEN players by a Partner Application's own player IDs. Every
other module reads and changes links only through this one.

An Organizer's link (``organizer_confirmed``) counts only once a member
of a verified Organizer confirms it, and only while no player's own link
supersedes it. A player's own link (``oauth_linked``) is made by the
application only with a Log in with OPEN token the player approved, and
is confirmed at once. A Partner Application never makes or confirms an
Organizer's link, and nothing matches players by name or email (ADR
0002, decision F5). Identity linking is security-sensitive (CLAUDE.md,
hard rule 8).

- ``create_link`` makes an unconfirmed ``organizer_confirmed`` link for
  an Organizer whose member may link players for the application
  (``apps.matches.permissions.can_link_platform_players``).
  ``confirm_link`` confirms it, by the same rule. ``remove_link`` deletes
  it (``can_remove_platform_links``: a member of the link's Organizer,
  verified or not). Each records one Audit Event in its transaction,
  with the acting Account as actor and the Player as target, so the
  player's data export lists it. No event holds the platform player ID,
  which is an identifying field (ADR 0009): only the application's
  ``client_id``, the Organizer's OPEN Code, the source, and whether the
  link is confirmed.
- ``link_by_player_token`` (#75) makes the player's own confirmed
  ``oauth_linked`` link, for the Account a Log in with OPEN token was
  issued for, with the platform player ID the application sends. It wins
  over an Organizer's: every ``organizer_confirmed`` link of the
  application with that ID to another Player gets ``superseded_at``, is
  kept, and is recorded (``platform_player_link.supersede``, no actor, the
  application), and an Organizer's link made later for that ID is made
  superseded. A superseded link never counts again.
- ``platform_player_resolver`` is the ``PlatformPlayerResolver`` the
  open submission format's ``resolve_submission`` takes (#80, #32, #72).
  ``resolve_submission`` calls it with the Organizer of the submission's
  Event, never one the caller picks. It finds a Player only through the
  player's own confirmed ``oauth_linked`` link of that application, for
  any Organizer, or a confirmed ``organizer_confirmed`` link of that
  application made by that Organizer and not superseded, the player's
  own link first, and only while the Player's Account is active. An unconfirmed link, another
  Organizer's link, and a removed link resolve nothing, so the
  submission fails with ``unmapped_player`` at the reference's field
  path. Removing a link changes no past Match: a Match stores its
  Players, never a platform player ID. For a match with no Event (#555,
  ADR 0128) it is called with no Organizer (``None``), and only the
  player's own link resolves.
- ``shared_platform_player_ids`` gives the application's own IDs for
  Players in a response to that application. It leaves out every Player
  whose birth year and month were removed and every Player whose Account
  is inactive: they are left out of all partner sharing
  (``apps.players.sharing``). A player aged 13 to 17 is shared like an
  adult (ADR 0123).
- ``players_for_platform_player_ids`` finds the Players a partner's
  rating lookup names by platform player ID (#83), by the resolver's
  rules, for an Organizer the caller has checked acts for the
  application. The caller applies the partner sharing rule
  (``apps.players.sharing.ratings_shared_with_partners``) to every Player
  it returns.
- ``player_link_dates`` and ``remove_player_link`` (#77, ADR 0117) are
  the player's linked apps: when each of the player's own links was made,
  and the removal of one when the player removes the app. The removal
  records ``platform_player_link.remove`` like ``remove_link``, with the
  player's Account as actor. An Organizer's link it superseded stays as
  it is: never restored, never removed.
- ``links_of_player`` is the data export's section (ADR 0051), and
  ``delete_links_for_player`` is Account deletion's step (ADR 0048).

Lock order: the acting Account (``hold_active_account``), then the
Player ``FOR KEY SHARE`` (create, confirm, and the player's own link),
then the Organizer ``FOR KEY SHARE`` (create and confirm), then the
application's platform player ID (a transaction advisory lock, create
and the player's own link), then the link rows ``FOR UPDATE``.
Account deletion takes the Account and the Player ``FOR UPDATE`` before
any Organizer, and verify and unverify take only the Organizer, so
neither cycles with these. The Organizer lock serializes the re-check
with verify and unverify only: an Organizer Application Grant removed
while a create or confirm runs does not wait for it. That link then
names an application the Organizer no longer acts for, and the partner
endpoints' own authority check refuses its submissions.

Decisions on #82 (project owner, 2026-11-30): an ``organizer_confirmed``
link is unique per application and Organizer, so Organizers that share
an application each keep their own links, and none can claim a platform
player ID or a Player for another, or learn from a 409 whether another
linked it. ``oauth_linked`` links (#75) stay unique per application. The
member who created a link may also confirm it.
"""

import hashlib
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from django.db import IntegrityError, connection, models, transaction
from django.db.models import OuterRef, Q
from django.utils import timezone
from oauth2_provider.models import get_application_model

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.models import Organizer
from apps.matches.permissions import (
    can_link_platform_players,
    can_manage_events,
    can_remove_platform_links,
    organizers_acting_for_id,
)
from apps.matches.submission_format import PlatformPlayerResolver
from apps.partners.player_tokens import holds_live_player_token
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.models import Player
from apps.players.sharing import shares_with_partners
from apps.public_ids.codes import CodeType, normalize
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.partners.models import PartnerApplication

__all__ = [
    "Conflict",
    "LinkView",
    "LinkWriteFailed",
    "NotFound",
    "PlatformLinkTaken",
    "PlatformPlayerLink",
    "PlayerLinkView",
    "PlayerNotLinkable",
    "UnknownApplication",
    "UnknownPlayer",
    "applications_linked_to",
    "confirm_link",
    "create_link",
    "delete_links_for_player",
    # The Account hold every write here takes first; named so a test can
    # wrap it to land a change just before it.
    "hold_active_account",
    "link_by_player_token",
    "links_of_player",
    "list_links",
    "platform_player_resolver",
    "player_link_dates",
    "players_for_platform_player_ids",
    "remove_link",
    "remove_player_link",
    "shared_platform_player_ids",
    "shared_platform_player_ids_by_organizer",
]

# Fixed texts, never a submitted value.
UNKNOWN_APPLICATION_MESSAGE = (
    "No partner application that this organizer owns or granted has this client ID."
)
UNKNOWN_PLAYER_MESSAGE = "No player has this OPEN Code."
CONFLICT_MESSAGE = (
    "This organizer already links this platform player ID or this player"
    " for this application."
)
PLATFORM_LINK_TAKEN_MESSAGE = (
    "This player already links another platform player ID for your"
    " application, or another player links this one."
)


class NotFound(Exception):
    """The actor may not act here, or the link does not exist. One answer."""


class UnknownApplication(ValueError):
    def __init__(self) -> None:
        super().__init__(UNKNOWN_APPLICATION_MESSAGE)


class UnknownPlayer(ValueError):
    def __init__(self) -> None:
        super().__init__(UNKNOWN_PLAYER_MESSAGE)


class LinkWriteFailed(RuntimeError):
    """A link insert failed on a rule other than uniqueness. Fixed text:
    the database's own message can hold the platform player ID."""

    def __init__(self) -> None:
        super().__init__("The platform player link could not be saved.")


class Conflict(Exception):
    """The Organizer already links this platform player ID or this Player
    for the application (the API's 409). Fixed text."""

    code = ConflictCode.LINK_EXISTS

    def __init__(self) -> None:
        super().__init__(CONFLICT_MESSAGE)


class PlatformLinkTaken(Exception):
    """The player already has an ``oauth_linked`` link to the application
    with another platform player ID, or another Player has one with this
    ID (the API's 409). Nothing is written. Fixed text."""

    code = ConflictCode.PLATFORM_LINK_TAKEN

    def __init__(self) -> None:
        super().__init__(PLATFORM_LINK_TAKEN_MESSAGE)


class PlayerNotLinkable(Exception):
    """The token's Account has no Player, or one not shared with partners
    (birth year and month removed, or an inactive Account). One answer,
    never which."""


@dataclass(frozen=True)
class LinkView:
    """A link as an Organizer member sees it. ``superseded_at`` is set
    once a player's own link for the same platform player ID names
    another Player (#75): the link then never resolves."""

    application: str
    player: str
    platform_player_id: str
    source: str
    confirmed_at: Any
    created_at: Any
    superseded_at: Any = None


def _application_for(organizer_id: int, client_id: str) -> "PartnerApplication":
    """The application with ``client_id`` that ``organizer_id`` owns or
    granted, else ``UnknownApplication``."""
    model: Any = get_application_model()
    application = (
        model._default_manager.filter(client_id=client_id)
        .filter(
            models.Q(organizer_id=organizer_id)
            | models.Q(organizer_grants__organizer_id=organizer_id)
        )
        .distinct()
        .first()
    )
    if application is None:
        raise UnknownApplication
    return cast("PartnerApplication", application)


def _player_for(code: str) -> Player:
    """The Player with OPEN Code ``code`` whose Account is active."""
    canonical = normalize(code, CodeType.PLAYER)
    player = (
        Player.objects.filter(public_code=canonical, account__is_active=True).first()
        if canonical is not None
        else None
    )
    if player is None:
        raise UnknownPlayer
    return player


def _share_lock(model: type[models.Model], pk: int, columns: str = "1") -> Any:
    """Lock one row ``FOR KEY SHARE`` and return the first column, or None
    when the row is gone. Django has no share modes, so this is raw SQL."""
    quote = connection.ops.quote_name
    pk_column = model._meta.pk.column
    assert pk_column is not None  # noqa: S101 - for mypy: a saved model's key has a column
    table, column = quote(model._meta.db_table), quote(pk_column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {columns} FROM {table} WHERE {column} = %s FOR KEY SHARE",  # noqa: S608 - names from the model, columns is never passed
            [pk],
        )
        row = cursor.fetchone()
    return None if row is None else row[0]


def _hold_player(player: Player) -> None:
    """Hold the Player ``FOR KEY SHARE`` and check its Account is active."""
    _share_lock(Player, player.pk)
    if not Player.objects.filter(pk=player.pk, account__is_active=True).exists():
        raise UnknownPlayer


def _hold_organizer(organizer_id: int) -> None:
    """Hold the Organizer ``FOR KEY SHARE``, so verification cannot change
    until the transaction ends."""
    if _share_lock(Organizer, organizer_id) is None:
        raise NotFound


def _hold_platform_id(application_id: int, platform_player_id: str) -> None:
    """Serialize every link write for one application and platform player
    ID until the transaction ends (a transaction advisory lock), so a
    player's own link and an Organizer's link made at the same time never
    both miss the other, and the superseded flag always holds. Taken
    after every row lock but the link rows; nothing waits on it while
    holding a link row. The key is one signed 64-bit value from a SHA-256
    of both, never the ID itself."""
    digest = hashlib.sha256(
        f"platform-link:{application_id}:{platform_player_id}".encode()
    ).digest()
    key = int.from_bytes(digest[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])


def _audit_values(link: PlatformPlayerLink) -> dict[str, Any]:
    """The values an event records: never the platform player ID."""
    stored = (
        PlatformPlayerLink.objects.filter(pk=link.pk)
        .values("application__client_id", "organizer__public_code", "source")
        .get()
    )
    return {
        "application": stored["application__client_id"],
        "organizer": stored["organizer__public_code"],
        "source": stored["source"],
        "confirmed": link.confirmed_at is not None,
    }


def create_link(
    actor: "_User",
    organizer_id: int,
    *,
    client_id: str,
    platform_player_id: str,
    player_code: str,
) -> PlatformPlayerLink:
    """Make an unconfirmed link for the Organizer, by an actor
    ``can_link_platform_players`` allows.

    Raises ``NotFound`` for a refused actor (before reading the
    application or the Player), ``UnknownApplication``, ``UnknownPlayer``
    (an unknown code or an inactive Account), and ``Conflict`` when the
    Organizer already links the platform player ID or the Player for the
    application, confirmed or not. Another Organizer's links never
    conflict.
    """
    if not _may_link_any(actor, organizer_id):
        raise NotFound
    application = _application_for(organizer_id, client_id)
    player = _player_for(player_code)
    with transaction.atomic():
        if not hold_active_account(actor.pk):
            raise NotFound
        _hold_player(player)
        _hold_organizer(organizer_id)
        if not can_link_platform_players(actor, organizer_id, application.pk):
            raise NotFound
        _hold_platform_id(application.pk, platform_player_id)
        # A player's own link for this ID to another Player wins (#75): the
        # new link is made already superseded.
        superseded = (
            PlatformPlayerLink.objects.filter(
                application_id=application.pk,
                source=LinkSource.OAUTH_LINKED,
                platform_player_id=platform_player_id,
            )
            .exclude(player_id=player.pk)
            .exists()
        )
        try:
            with transaction.atomic():
                link = PlatformPlayerLink.objects.create(
                    application=application,
                    platform_player_id=platform_player_id,
                    player=player,
                    source=LinkSource.ORGANIZER_CONFIRMED,
                    organizer_id=organizer_id,
                    superseded_at=timezone.now() if superseded else None,
                )
        except IntegrityError as error:
            if _constraint_name(error) in _UNIQUE_CONSTRAINTS:
                raise Conflict from None
            # Postgres's detail for a failed check names the row, platform
            # player ID included, so it never reaches a log (ADR 0009).
            raise LinkWriteFailed from None
        record_event(
            action=AuditAction.PLATFORM_PLAYER_LINK_CREATE,
            target=player,
            actor=actor,
            before=None,
            after=_audit_values(link),
        )
        if superseded:
            _record_supersede(link, application)
        return _with_related(link.pk)


_UNIQUE_CONSTRAINTS = frozenset(
    {
        "platform_link_organizer_unique_platform_id",
        "platform_link_organizer_unique_player",
    }
)


def _constraint_name(error: IntegrityError) -> str | None:
    """The violated constraint's name, from psycopg's diagnostics."""
    diag = getattr(error.__cause__, "diag", None)
    name = getattr(diag, "constraint_name", None)
    return name if isinstance(name, str) else None


def _with_related(pk: int) -> PlatformPlayerLink:
    """The link with its application and Player, read in the caller's
    transaction, so the response never needs a read after commit."""
    return PlatformPlayerLink.objects.select_related("application", "player").get(pk=pk)


def _may_link_any(actor: "_User", organizer_id: int) -> bool:
    """The member part of ``can_link_platform_players``, before any
    application is read, so a refused actor learns nothing about one."""
    return can_manage_events(actor, organizer_id)


def _link_for(
    organizer_id: int,
    client_id: str,
    player_code: str,
    platform_player_id: str | None = None,
) -> int:
    """The row id of the Organizer's link for the application and Player,
    and, when given, for that platform player ID."""
    canonical = normalize(player_code, CodeType.PLAYER)
    if canonical is None:
        raise NotFound
    links = PlatformPlayerLink.objects.filter(
        organizer_id=organizer_id,
        source=LinkSource.ORGANIZER_CONFIRMED,
        application__client_id=client_id,
        player__public_code=canonical,
    )
    if platform_player_id is not None:
        links = links.filter(platform_player_id=platform_player_id)
    pk = links.values_list("pk", flat=True).first()
    if pk is None:
        raise NotFound
    return int(pk)


def confirm_link(
    actor: "_User",
    organizer_id: int,
    *,
    client_id: str,
    player_code: str,
    platform_player_id: str,
) -> PlatformPlayerLink:
    """Confirm the Organizer's link for the application and Player, only
    while it names ``platform_player_id``: the ID the member saw, so a link
    removed and made again with another ID meanwhile is never confirmed.

    ``NotFound`` for a refused actor, an unknown link, a link with another
    platform player ID, and a link whose Player's Account is inactive
    alike. Confirming a confirmed link
    changes nothing and records nothing.
    """
    if not _may_link_any(actor, organizer_id):
        raise NotFound
    pk = _link_for(organizer_id, client_id, player_code, platform_player_id)
    with transaction.atomic():
        if not hold_active_account(actor.pk):
            raise NotFound
        found = PlatformPlayerLink.objects.filter(pk=pk).only("player_id").first()
        if found is None:
            raise NotFound
        player = Player.objects.only("pk").filter(pk=found.player_id).first()
        if player is None:
            raise NotFound
        try:
            _hold_player(player)
        except UnknownPlayer:
            raise NotFound from None
        _hold_organizer(organizer_id)
        link = PlatformPlayerLink.objects.select_for_update().filter(pk=pk).first()
        if link is None or not can_link_platform_players(
            actor, organizer_id, link.application_id
        ):
            raise NotFound
        if link.confirmed_at is not None:
            return _with_related(link.pk)
        before = _audit_values(link)
        link.confirmed_by_id = actor.pk
        link.confirmed_at = timezone.now()
        link.save(update_fields=["confirmed_by", "confirmed_at"])
        record_event(
            action=AuditAction.PLATFORM_PLAYER_LINK_CONFIRM,
            target=player,
            actor=actor,
            before=before,
            after=_audit_values(link),
        )
        return _with_related(link.pk)


def remove_link(
    actor: "_User",
    organizer_id: int,
    *,
    client_id: str,
    player_code: str,
) -> None:
    """Delete the Organizer's link for the application and Player.

    ``NotFound`` for a refused actor and an unknown link alike. Records
    the removal before the delete. Past Matches do not change.
    """
    if not can_remove_platform_links(actor, organizer_id):
        raise NotFound
    pk = _link_for(organizer_id, client_id, player_code)
    with transaction.atomic():
        if not hold_active_account(actor.pk):
            raise NotFound
        link = PlatformPlayerLink.objects.select_for_update().filter(pk=pk).first()
        if link is None or not can_remove_platform_links(actor, organizer_id):
            raise NotFound
        player = Player.objects.only("pk").get(pk=link.player_id)
        record_event(
            action=AuditAction.PLATFORM_PLAYER_LINK_REMOVE,
            target=player,
            actor=actor,
            before=_audit_values(link),
            after=None,
        )
        link.delete()


def list_links(actor: "_User", organizer_id: int) -> list[LinkView]:
    """The Organizer's links, for a member ``can_remove_platform_links``
    allows (else ``NotFound``), oldest first."""
    if not can_remove_platform_links(actor, organizer_id):
        raise NotFound
    rows = (
        PlatformPlayerLink.objects.filter(
            organizer_id=organizer_id, source=LinkSource.ORGANIZER_CONFIRMED
        )
        .values(
            "application__client_id",
            "player__public_code",
            "platform_player_id",
            "source",
            "confirmed_at",
            "created_at",
            "superseded_at",
        )
        .order_by("created_at", "pk")
    )
    return [
        LinkView(
            application=row["application__client_id"],
            player=row["player__public_code"],
            platform_player_id=row["platform_player_id"],
            source=row["source"],
            confirmed_at=row["confirmed_at"],
            created_at=row["created_at"],
            superseded_at=row["superseded_at"],
        )
        for row in rows
    ]


def _counting_links(
    application: "PartnerApplication", organizer_ids: Collection[int | None]
) -> "models.QuerySet[PlatformPlayerLink]":
    """The links of ``application`` that count for ``organizer_ids``: a
    confirmed ``oauth_linked`` link counts for every Organizer, a
    confirmed ``organizer_confirmed`` link only for its own Organizer and
    only while it is not superseded (#75). Only Players whose Account is
    active. ``None`` is no Organizer, a match with no Event (#555, ADR
    0128): only the player's own link counts for it, never an
    Organizer's."""
    organizers = {
        organizer_id for organizer_id in organizer_ids if organizer_id is not None
    }
    by_organizer = Q(organizer_id__in=organizers) if organizers else None
    return _counting(by_organizer).filter(application_id=application.pk)


def _counting(by_organizer: Q | None) -> "models.QuerySet[PlatformPlayerLink]":
    """The confirmed links that count, of every application: each
    ``oauth_linked`` one, and each ``organizer_confirmed`` one that is not
    superseded and whose Organizer passes ``by_organizer`` (None: none
    does)."""
    counting = Q(source=LinkSource.OAUTH_LINKED)
    if by_organizer is not None:
        counting |= by_organizer & Q(
            source=LinkSource.ORGANIZER_CONFIRMED, superseded_at__isnull=True
        )
    return PlatformPlayerLink.objects.filter(
        counting, confirmed_at__isnull=False, player__account__is_active=True
    )


def applications_linked_to(
    player_id: int,
) -> "models.QuerySet[PlatformPlayerLink, int]":
    """The row ids of the applications with a link that counts to this
    Player: the player's own, or one of an Organizer that still acts for
    the application (``organizers_acting_for``). None for an inactive
    Account. Lazy, so a caller uses it as a subquery. It says nothing
    about what the application may read: the caller checks its scopes and
    ``apps.players.sharing``."""
    acts = Q(
        organizer__in=organizers_acting_for_id(OuterRef(OuterRef("application_id")))
    )
    return (
        _counting(acts)
        .filter(player_id=player_id)
        .values_list("application_id", flat=True)
    )


def _oauth_first(link: PlatformPlayerLink) -> int:
    """Sort key: a player's own link before an Organizer's."""
    return 0 if link.source == LinkSource.OAUTH_LINKED else 1


def platform_player_resolver(
    application: "PartnerApplication",
) -> PlatformPlayerResolver:
    """The resolver for submissions by ``application``.

    ``resolve_submission`` calls it with the Organizer of the Event it
    found, so one resolver serves every Event of a bulk request. A
    confirmed ``oauth_linked`` link of this application (the player's own,
    #75) resolves for every Organizer; otherwise only a confirmed
    ``organizer_confirmed`` link of this application made by that
    Organizer and not superseded. Either way only to a Player whose
    Account is active, and the player's own link wins when both name the
    ID. It does not check that the Organizer is still verified or still
    acts for the application: the caller (#32, #72) checks the
    application's authority for the Event. One query per reference.

    With ``organizer_id`` None, a match with no Event from an application
    with direct authority (#555, ADR 0128), only the player's own
    ``oauth_linked`` link of this application resolves. An Organizer's
    link never does, even confirmed and not superseded: no Organizer
    stands behind the match. The caller checks direct authority first.
    """

    def resolve(organizer_id: int | None, platform_player_id: str) -> Player | None:
        links = list(
            _counting_links(application, [organizer_id])
            .filter(platform_player_id=platform_player_id)
            .select_related("player")
        )
        if not links:
            return None
        return min(links, key=_oauth_first).player

    return resolve


def players_for_platform_player_ids(
    application: "PartnerApplication",
    organizer_id: int,
    platform_player_ids: Collection[str],
) -> dict[str, Player]:
    """The Players ``application``'s own IDs name for ``organizer_id``, by
    platform player ID, in one query.

    The resolver's rules: a confirmed ``oauth_linked`` link of this
    application, or a confirmed ``organizer_confirmed`` link of this
    application made by this Organizer and not superseded, to a Player
    whose Account is active; the player's own link wins. An ID with no
    such link is left out. Each Player comes with its Account loaded. It
    does not check that the Organizer acts for the application or apply
    the partner sharing rule: the caller does both (#83). No IDs runs no
    query.
    """
    if not platform_player_ids:
        return {}
    links = (
        _counting_links(application, [organizer_id])
        .filter(platform_player_id__in=set(platform_player_ids))
        .select_related("player__account")
    )
    # Only the columns the partner sharing rule reads: no name is decrypted.
    links = links.only(
        "platform_player_id",
        "source",
        "player",
        "player__public_code",
        "player__birth_year",
        "player__birth_month",
        "player__account",
        "player__account__is_active",
    )
    found: dict[str, Player] = {}
    for link in sorted(links, key=_oauth_first, reverse=True):
        # The player's own links come last, so they win.
        found[link.platform_player_id] = link.player
    return found


def shared_platform_player_ids(
    application: "PartnerApplication",
    organizer_id: int,
    players: Iterable[Player],
) -> dict[int, str]:
    """The application's confirmed platform player IDs for ``players``, by
    Player row id, for a response to that application about an Event of
    ``organizer_id``.

    The links that count are the resolver's: the player's own
    ``oauth_linked`` link (#75), which wins, or that Organizer's confirmed
    ``organizer_confirmed`` link that is not superseded: another Organizer
    on the same application may link a Player under another ID. A Player
    whose birth year and month were removed and one whose Account is
    inactive are left out (``apps.players.sharing``), so the response
    shows no platform player ID for them. A player aged 13 to 17 is
    shared like an adult (ADR 0123). One query
    (``shared_platform_player_ids_by_organizer``).
    """
    shared = shared_platform_player_ids_by_organizer(
        application, {organizer_id: players}
    )
    return {player_id: value for (_, player_id), value in shared.items()}


def shared_platform_player_ids_by_organizer(
    application: "PartnerApplication",
    players_by_organizer: Mapping[int | None, Iterable[Player]],
) -> dict[tuple[int | None, int], str]:
    """``shared_platform_player_ids`` for several Organizers at once, keyed
    by (Organizer row id, Player row id), in one query.

    Each Organizer's own links count only for the Players listed under
    it, so a page of matches from many Organizers never shows one
    Organizer's link on another Organizer's match. A player's own link
    counts under every Organizer that lists the Player, and wins over an
    Organizer's. The key ``None`` lists the Players of matches with no
    Event (#555, ADR 0128): only their own links count there, never an
    Organizer's. The same Players are left out, by
    ``apps.players.sharing.shares_with_partners`` applied to the values
    this query reads.
    """
    wanted = {
        (organizer_id, player.pk)
        for organizer_id, players in players_by_organizer.items()
        for player in players
    }
    if not wanted:
        return {}
    # One query, so a Player deleted meanwhile never leaves a half-read row.
    rows = (
        _counting_links(application, {organizer_id for organizer_id, _ in wanted})
        .filter(
            player_id__in={player_id for _, player_id in wanted},
            player__birth_year__isnull=False,
            player__birth_month__isnull=False,
        )
        .values_list(
            "source",
            "organizer_id",
            "player_id",
            "platform_player_id",
            "player__account__is_active",
            "player__birth_year",
            "player__birth_month",
        )
    )
    organizers_of: dict[int, set[int | None]] = {}
    for organizer_id, player_id in wanted:
        organizers_of.setdefault(player_id, set()).add(organizer_id)
    shared: dict[tuple[int | None, int], str] = {}
    own: dict[int, str] = {}
    for source, organizer_id, player_id, value, active, year, month in rows:
        if not shares_with_partners(
            account_is_active=active, birth_year=year, birth_month=month
        ):
            continue
        if source == LinkSource.OAUTH_LINKED:
            own[player_id] = value
        elif organizer_id is not None and (organizer_id, player_id) in wanted:
            shared[(organizer_id, player_id)] = value
    # The player's own link wins, under every Organizer that lists them.
    for player_id, value in own.items():
        for organizer_id in organizers_of.get(player_id, ()):
            shared[(organizer_id, player_id)] = value
    return shared


def _record_supersede(
    link: PlatformPlayerLink, application: "PartnerApplication"
) -> None:
    """Record that ``link`` (an Organizer's) was superseded: no actor, the
    application, and the link's Player as target. Never the ID."""
    after = _audit_values(link)
    record_event(
        action=AuditAction.PLATFORM_PLAYER_LINK_SUPERSEDE,
        target=Player.objects.only("pk").get(pk=link.player_id),
        actor_application=application,
        before={**after, "superseded": False},
        after={**after, "superseded": True},
    )


def link_by_player_token(
    application: "PartnerApplication",
    account: "_User",
    platform_player_id: str,
    *,
    recheck_token: bool = False,
) -> tuple[PlatformPlayerLink, bool]:
    """Link ``application``'s own ``platform_player_id`` to the Player of
    ``account``, the Account a Log in with OPEN token was issued for (#75).
    Returns the link and whether it was made now.

    The link is ``oauth_linked`` and confirmed at once, by the player's
    own Account: the token proves the player approved the application.
    The same link again changes nothing and records nothing. Raises
    ``PlayerNotLinkable`` for an Account with no Player, or one not shared
    with partners (birth year and month removed, inactive), and
    ``PlatformLinkTaken`` when the Player already has an ``oauth_linked``
    link to the application with another ID, or another Player has one
    with this ID; nothing is written then.

    Precedence (owner's decision on #75, point 3): every
    ``organizer_confirmed`` link of the application with this ID to
    another Player, confirmed or not, is marked superseded, kept, and
    recorded (``platform_player_link.supersede``), and never resolves
    again. An Organizer's link to the same Player is left as it is.

    With ``recheck_token`` (the API, whose ``PartnerAuth`` accepted the
    token before this holds the Account), the Account must still hold a
    live player token from ``application`` after the hold
    (``apps.partners.player_tokens.holds_live_player_token``): a player
    who removed the app meanwhile (#77, under the Account ``FOR UPDATE``)
    ended every one, so that is ``PlayerNotLinkable`` and nothing is
    written. A refresh that rotated the request's own token meanwhile
    left a new live one, so the link is made.

    Lock order: the Account, the Player ``FOR KEY SHARE``, the platform
    player ID (``_hold_platform_id``), then the link rows.
    """
    with transaction.atomic():
        if not hold_active_account(account.pk):
            raise PlayerNotLinkable
        if recheck_token and not holds_live_player_token(account.pk, application.pk):
            raise PlayerNotLinkable
        player_id = (
            Player.objects.filter(account_id=account.pk)
            .values_list("pk", flat=True)
            .first()
        )
        if player_id is None or _share_lock(Player, player_id) is None:
            raise PlayerNotLinkable
        player = Player.objects.select_related("account").get(pk=player_id)
        if not shares_with_partners(
            account_is_active=player.account.is_active,
            birth_year=player.birth_year,
            birth_month=player.birth_month,
        ):
            raise PlayerNotLinkable
        _hold_platform_id(application.pk, platform_player_id)
        existing = list(
            PlatformPlayerLink.objects.select_for_update()
            .filter(application_id=application.pk, source=LinkSource.OAUTH_LINKED)
            .filter(Q(player_id=player.pk) | Q(platform_player_id=platform_player_id))
        )
        for found in existing:
            if (
                found.player_id == player.pk
                and found.platform_player_id == platform_player_id
            ):
                return _with_related(found.pk), False
        if existing:
            raise PlatformLinkTaken
        try:
            with transaction.atomic():
                link = PlatformPlayerLink.objects.create(
                    application=application,
                    platform_player_id=platform_player_id,
                    player=player,
                    source=LinkSource.OAUTH_LINKED,
                    confirmed_by_id=account.pk,
                    confirmed_at=timezone.now(),
                )
        except IntegrityError as error:
            if _constraint_name(error) in _OAUTH_UNIQUE_CONSTRAINTS:
                raise PlatformLinkTaken from None
            raise LinkWriteFailed from None
        record_event(
            action=AuditAction.PLATFORM_PLAYER_LINK_CREATE,
            target=player,
            actor=account,
            actor_application=application,
            before=None,
            after=_audit_values(link),
        )
        superseded = list(
            PlatformPlayerLink.objects.select_for_update()
            .filter(
                application_id=application.pk,
                source=LinkSource.ORGANIZER_CONFIRMED,
                platform_player_id=platform_player_id,
                superseded_at__isnull=True,
            )
            .exclude(player_id=player.pk)
            .order_by("pk")
        )
        now = timezone.now()
        for other in superseded:
            other.superseded_at = now
            other.save(update_fields=["superseded_at"])
            _record_supersede(other, application)
        return _with_related(link.pk), True


def player_link_dates(player_id: int) -> dict[int, Any]:
    """When each of the Player's own ``oauth_linked`` links was made, by
    application row id (#77). Never a platform player ID."""
    return dict(
        PlatformPlayerLink.objects.filter(
            player_id=player_id, source=LinkSource.OAUTH_LINKED
        ).values_list("application_id", "created_at")
    )


def remove_player_link(application: "PartnerApplication", account: "_User") -> bool:
    """Delete the player's own ``oauth_linked`` link to ``application``,
    when the player removes the app (#77, ADR 0117); whether there was
    one.

    Call inside the removal's transaction, after it locked the Account
    ``FOR UPDATE`` (``apps.partners.linked_apps``), so
    ``link_by_player_token`` waits for it. Then, in this module's lock
    order, the Player ``FOR KEY SHARE``, the platform player ID, and the
    link row. Records ``platform_player_link.remove`` before the delete:
    the Account as actor, the Player as target, never the ID. An
    Organizer's link this link superseded is left as it is (restoring one
    is an open question on #77).
    """
    player_id = (
        Player.objects.filter(account_id=account.pk)
        .values_list("pk", flat=True)
        .first()
    )
    if player_id is None or _share_lock(Player, player_id) is None:
        return False
    rows = PlatformPlayerLink.objects.filter(
        application_id=application.pk,
        player_id=player_id,
        source=LinkSource.OAUTH_LINKED,
    )
    platform_player_id = rows.values_list("platform_player_id", flat=True).first()
    if platform_player_id is None:
        return False
    _hold_platform_id(application.pk, platform_player_id)
    link = rows.select_for_update().first()
    if link is None:
        return False
    record_event(
        action=AuditAction.PLATFORM_PLAYER_LINK_REMOVE,
        target=Player.objects.only("pk").get(pk=player_id),
        actor=account,
        before=_audit_values(link),
        after=None,
    )
    link.delete()
    return True


_OAUTH_UNIQUE_CONSTRAINTS = frozenset(
    {
        "platform_link_oauth_unique_platform_id",
        "platform_link_oauth_unique_player",
    }
)


@dataclass(frozen=True)
class PlayerLinkView:
    """A link as its own player sees it in the data export (ADR 0051):
    never the Account that confirmed it."""

    application: str
    platform_player_id: str
    source: str
    organizer: str | None
    confirmed_at: Any
    created_at: Any
    superseded_at: Any = None


def links_of_player(player_id: int) -> list[PlayerLinkView]:
    """Every link to the Player, confirmed or not, oldest first."""
    rows = (
        PlatformPlayerLink.objects.filter(player_id=player_id)
        .values(
            "application__client_id",
            "platform_player_id",
            "source",
            "organizer__public_code",
            "confirmed_at",
            "created_at",
            "superseded_at",
        )
        .order_by("created_at", "pk")
    )
    return [
        PlayerLinkView(
            application=row["application__client_id"],
            platform_player_id=row["platform_player_id"],
            source=row["source"],
            organizer=row["organizer__public_code"],
            confirmed_at=row["confirmed_at"],
            created_at=row["created_at"],
            superseded_at=row["superseded_at"],
        )
        for row in rows
    ]


def delete_links_for_player(player_id: int) -> int:
    """Delete every link to the Player, for Account deletion (ADR 0048).

    Records no event of its own: the deletion's one event covers it.
    Call under the deletion's Player lock. Returns how many were deleted.
    """
    deleted, _ = PlatformPlayerLink.objects.filter(player_id=player_id).delete()
    return deleted
