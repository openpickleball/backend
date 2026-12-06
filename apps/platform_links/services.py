"""Interim platform player ID links (#82).

These links are interim. They let the first platform pilot name OPEN
players by the platform's own player IDs before "Log in with OPEN" (#75)
exists. Every other module reads and changes links only through this
one, so it can be replaced later without touching its callers.

A link counts only once a member of a verified Organizer confirms it.
A Partner Application never makes or confirms one, and nothing matches
players by name or email (ADR 0002, decision F5). Identity linking is
security-sensitive (CLAUDE.md, hard rule 8).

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
- ``platform_player_resolver`` is the ``PlatformPlayerResolver`` the
  open submission format's ``resolve_submission`` takes (#80, #32, #72).
  ``resolve_submission`` calls it with the Organizer of the submission's
  Event, never one the caller picks. It finds a Player only through a
  confirmed ``organizer_confirmed`` link of that application made by
  that Organizer, and only
  while the Player's Account is active. An unconfirmed link, another
  Organizer's link, and a removed link resolve nothing, so the
  submission fails with ``unmapped_player`` at the reference's field
  path. Removing a link changes no past Match: a Match stores its
  Players, never a platform player ID.
- ``shared_platform_player_ids`` gives the application's own IDs for
  Players in a response to that application. It leaves out every Player
  under 18, every Player whose birth year and month were removed, and
  every Player whose Account is inactive: they are left out of all
  partner sharing (ADR 0009, ``apps.players.sharing``).
- ``players_for_platform_player_ids`` finds the Players a partner's
  rating lookup names by platform player ID (#83), by the resolver's
  rules, for an Organizer the caller has checked acts for the
  application. The caller applies the partner sharing rule
  (``apps.players.sharing.ratings_shared_with_partners``) to every Player
  it returns.
- ``links_of_player`` is the data export's section (ADR 0051), and
  ``delete_links_for_player`` is Account deletion's step (ADR 0048).

Lock order: the acting Account (``hold_active_account``), then the
Player ``FOR KEY SHARE`` (create and confirm), then the Organizer
``FOR KEY SHARE`` (create and confirm), then the link row ``FOR UPDATE``.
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

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from django.db import IntegrityError, connection, models, transaction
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
)
from apps.matches.submission_format import PlatformPlayerResolver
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
    "PlatformPlayerLink",
    "PlayerLinkView",
    "UnknownApplication",
    "UnknownPlayer",
    "confirm_link",
    "create_link",
    "delete_links_for_player",
    "links_of_player",
    "list_links",
    "platform_player_resolver",
    "players_for_platform_player_ids",
    "remove_link",
    "shared_platform_player_ids",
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


@dataclass(frozen=True)
class LinkView:
    """A link as an Organizer member sees it."""

    application: str
    player: str
    platform_player_id: str
    source: str
    confirmed_at: Any
    created_at: Any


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
    assert pk_column is not None
    table, column = quote(model._meta.db_table), quote(pk_column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {columns} FROM {table} WHERE {column} = %s FOR KEY SHARE",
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
        try:
            with transaction.atomic():
                link = PlatformPlayerLink.objects.create(
                    application=application,
                    platform_player_id=platform_player_id,
                    player=player,
                    source=LinkSource.ORGANIZER_CONFIRMED,
                    organizer_id=organizer_id,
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
        )
        for row in rows
    ]


def platform_player_resolver(
    application: "PartnerApplication",
) -> PlatformPlayerResolver:
    """The resolver for submissions by ``application``.

    ``resolve_submission`` calls it with the Organizer of the Event it
    found, so one resolver serves every Event of a bulk request. Only a
    confirmed ``organizer_confirmed`` link of this application made by
    that Organizer, to a Player whose Account is active, resolves. It does
    not check that the Organizer is still verified or still acts for the
    application: the caller (#32, #72) checks the application's authority
    for the Event. One query per reference.
    """

    def resolve(organizer_id: int, platform_player_id: str) -> Player | None:
        link = (
            PlatformPlayerLink.objects.filter(
                application_id=application.pk,
                organizer_id=organizer_id,
                source=LinkSource.ORGANIZER_CONFIRMED,
                confirmed_at__isnull=False,
                platform_player_id=platform_player_id,
                player__account__is_active=True,
            )
            .select_related("player")
            .first()
        )
        return None if link is None else link.player

    return resolve


def players_for_platform_player_ids(
    application: "PartnerApplication",
    organizer_id: int,
    platform_player_ids: Collection[str],
) -> dict[str, Player]:
    """The Players ``application``'s own IDs name for ``organizer_id``, by
    platform player ID, in one query.

    The resolver's rules: only a confirmed ``organizer_confirmed`` link of
    this application made by this Organizer, to a Player whose Account is
    active. An ID with no such link is left out. Each Player comes with
    its Account and privacy row loaded. It does not check that the
    Organizer acts for the application or apply the partner sharing rule:
    the caller does both (#83). No IDs runs no query.
    """
    if not platform_player_ids:
        return {}
    links = PlatformPlayerLink.objects.filter(
        application_id=application.pk,
        organizer_id=organizer_id,
        source=LinkSource.ORGANIZER_CONFIRMED,
        confirmed_at__isnull=False,
        platform_player_id__in=set(platform_player_ids),
        player__account__is_active=True,
    ).select_related("player__account", "player__privacy")
    # Only the columns the partner sharing rule reads: no name is decrypted.
    links = links.only(
        "platform_player_id",
        "player",
        "player__public_code",
        "player__birth_year",
        "player__birth_month",
        "player__account",
        "player__account__is_active",
        "player__privacy__rating_visibility",
        "player__privacy__rating_history_visibility",
    )
    return {link.platform_player_id: link.player for link in links}


def shared_platform_player_ids(
    application: "PartnerApplication",
    organizer_id: int,
    players: Iterable[Player],
) -> dict[int, str]:
    """The application's confirmed platform player IDs for ``players``, by
    Player row id, for a response to that application about an Event of
    ``organizer_id``.

    Only that Organizer's confirmed ``organizer_confirmed`` links count,
    as in ``platform_player_resolver``: another Organizer on the same
    application may link a Player under another ID. A Player under 18,
    one whose birth year and month were removed, and one whose Account is
    inactive are left out (ADR 0009, ``apps.players.sharing``), so the
    response shows no platform player ID for them. One query
    (``shared_platform_player_ids_by_organizer``).
    """
    shared = shared_platform_player_ids_by_organizer(
        application, {organizer_id: players}
    )
    return {player_id: value for (_, player_id), value in shared.items()}


def shared_platform_player_ids_by_organizer(
    application: "PartnerApplication",
    players_by_organizer: Mapping[int, Iterable[Player]],
) -> dict[tuple[int, int], str]:
    """``shared_platform_player_ids`` for several Organizers at once, keyed
    by (Organizer row id, Player row id), in one query.

    Each Organizer's own confirmed links count only for the Players listed
    under it, so a page of matches from many Organizers never shows one
    Organizer's link on another Organizer's match. The same Players are
    left out, by ``apps.players.sharing.shares_with_partners`` applied to
    the values this query reads.
    """
    wanted = {
        (organizer_id, player.pk)
        for organizer_id, players in players_by_organizer.items()
        for player in players
    }
    if not wanted:
        return {}
    # One query, so a Player deleted meanwhile never leaves a half-read row.
    rows = PlatformPlayerLink.objects.filter(
        application_id=application.pk,
        organizer_id__in={organizer_id for organizer_id, _ in wanted},
        source=LinkSource.ORGANIZER_CONFIRMED,
        player_id__in={player_id for _, player_id in wanted},
        confirmed_at__isnull=False,
        player__account__is_active=True,
        player__birth_year__isnull=False,
        player__birth_month__isnull=False,
    ).values_list(
        "organizer_id",
        "player_id",
        "platform_player_id",
        "player__account__is_active",
        "player__birth_year",
        "player__birth_month",
    )
    shared: dict[tuple[int, int], str] = {}
    for organizer_id, player_id, platform_player_id, active, year, month in rows:
        if organizer_id is None or (organizer_id, player_id) not in wanted:
            continue
        if not shares_with_partners(
            account_is_active=active, birth_year=year, birth_month=month
        ):
            continue
        shared[(organizer_id, player_id)] = platform_player_id
    return shared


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
