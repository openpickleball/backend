"""Which Clubs a player belongs to, and who else is told (#884, ADR 0173).

A Club Membership is the player's own word: nobody approves it, it gives no
right over a match, and it is not a Club Role. A home club is always one of
the player's Clubs: choosing one joins it, and leaving it clears it.

Every read and write of the table goes through this module (a test checks
it). It has two rules for who is shown:

- ``visible_members()``: the Club's visible members. The member list, its
  search, the member count, and the Club's ranking (#886, ADR 0175) all come
  from it, so they always agree.
- ``shows_clubs_q()``: this player shows their Clubs to other players. It is
  the part without player search, for the Club's matches (#887, ADR 0176)
  alone, which also read each player's age (``apps.matches.club_matches``).

Neither takes a viewer, on purpose: everyone gets the same answer, a Club
admin and the player included, so no answer can say that somebody was left
out. Neither looks at a take down: find the Club first with
``apps.clubs.visibility.clubs_readable_by``.

Lock order: the Club (``hold_shown_club``, ``FOR KEY SHARE``), then the
Player (``FOR UPDATE``), then membership rows, as ``update_profile`` takes
them. Joins of one player run in turn under the Player lock, so two at once
never pass the limit. Leaving takes only the Player lock. A Club's delete
takes the Club, then its players (``hold_players_of``), so it never waits
for a player who waits for one of its membership rows.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final

from django.db import transaction
from django.db.models import Q, QuerySet
from django.db.models.functions import Lower

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.models import Club
from apps.clubs.visibility import hold_shown_club, shown_club_q
from apps.players.age import is_adult
from apps.players.models import ClubMembership, Player, PlayerPrivacy, Visibility
from apps.players.ownership import lock_own_player, refuse_unless_owner

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.contrib.auth.models import AnonymousUser, _User

CLUBS_PER_PLAYER: Final = 10
# Fixed texts, never a submitted value (CLAUDE.md, API).
CLUB_LIMIT_MESSAGE: Final = (
    f"You can be in at most {CLUBS_PER_PLAYER} clubs. Leave one first."
)


class ClubLimitReached(Exception):
    """The player is already in ``CLUBS_PER_PLAYER`` Clubs. Fixed text."""

    def __init__(self) -> None:
        super().__init__(CLUB_LIMIT_MESSAGE)


class ClubNotShown(Exception):
    """The Club is gone or taken down (#888)."""


# The two shared rules


def shows_clubs_q(prefix: str = "") -> Q:
    """This player shows their Clubs to other players: an active Account and
    ``club_visibility`` ``SIGNED_IN``.

    ``prefix`` is the lookup path to the Player (``"player__"`` on a row that
    names one), empty on Players. A Player with no privacy row never matches.
    A match names several players, and a filter through its participants
    matches when one of them does, so check that every one does.

    It reads the stored setting, not the age. The setting is locked before
    18, but a release before Club members can store ``SIGNED_IN`` for such a
    player, and the birth year and month are encrypted, so no SQL condition
    can check them. ``visible_members()`` is safe, since it also needs
    ``search_visibility``, which every release locks before 18. A caller
    without that setting must read the age itself, as
    ``apps.matches.club_matches`` does.
    """
    return Q(
        **{
            f"{prefix}account__is_active": True,
            f"{prefix}privacy__club_visibility": Visibility.SIGNED_IN,
        }
    )


def visible_members(club_id: int) -> QuerySet[Player]:
    """The Club's visible members: the players in it who show their Clubs
    and are in player search (``search_visibility``), since the list can be
    searched by name."""
    return Player.objects.filter(
        shows_clubs_q(),
        privacy__search_visibility=Visibility.SIGNED_IN,
        club_memberships__club_id=club_id,
    )


# Joining and leaving


def ensure_member(locked_player: Player, club: Club) -> bool:
    """Make the player a member of ``club``; True when they were not.

    Call in a transaction that holds the Club (``hold_shown_club``) and then
    the Player ``FOR UPDATE``. ``ClubLimitReached`` past the limit, which
    counts only Clubs that are not taken down. A Club the player is already
    in is never refused.
    """
    memberships = ClubMembership.objects.filter(player=locked_player)
    if memberships.filter(club=club).exists():
        return False
    if memberships.filter(shown_club_q("club__")).count() >= CLUBS_PER_PLAYER:
        raise ClubLimitReached
    ClubMembership.objects.create(player=locked_player, club=club)
    return True


def _record(player: Player, actor: "_User", changed: list[str]) -> None:
    # Names only: which Club a player joined is identifying (ADR 0009).
    record_event(
        action=AuditAction.PLAYER_PROFILE_CHANGE,
        target=player,
        actor=actor,
        after={"changed_fields": changed},
    )


def join_club(*, player: Player, actor: "_User", club: Club) -> bool:
    """Make the player a member of ``club``; False when they already were.

    ``NotOwnPlayer`` for any actor but the Player's own active Account,
    ``ClubNotShown`` for a Club deleted or taken down meanwhile, and
    ``ClubLimitReached`` past the limit.
    """
    refuse_unless_owner(player, actor)
    with transaction.atomic():
        if not hold_shown_club(club.pk):
            raise ClubNotShown
        locked = lock_own_player(player, actor)
        if not ensure_member(locked, club):
            return False
        _record(locked, actor, ["clubs"])
    return True


def leave_club(*, player: Player, actor: "_User", club_code: str) -> bool:
    """End the player's membership of the Club with this OPEN Code, and clear
    it as their home club; False when it was neither.

    Works for a Club that is taken down.
    ``NotOwnPlayer`` for any actor but the Player's own active Account.
    """
    refuse_unless_owner(player, actor)
    with transaction.atomic():
        locked = lock_own_player(player, actor)
        changed = []
        # The count of rows deleted, so one a Club's delete took meanwhile
        # is not recorded as left.
        left, _ = ClubMembership.objects.filter(
            player=locked, club__public_code=club_code
        ).delete()
        if left:
            changed.append("clubs")
        home = locked.home_club
        if home is not None and home.public_code == club_code:
            locked.home_club = None
            locked.save(update_fields=["home_club"])
            changed.append("home_club")
        if changed:
            _record(locked, actor, changed)
    return bool(changed)


# The player's own memberships


def own_clubs(player: Player) -> list[Club]:
    """The Clubs the player is in, for the player alone: the home club first,
    then by name, then by OPEN Code. A taken-down Club is left out."""
    clubs = (
        Club.objects.filter(shown_club_q(), memberships__player=player)
        .only(
            "public_code", "name", "city", "region", "taken_down_at", "picture_version"
        )
        .order_by(Lower("name"), "public_code")
    )
    # A stable sort, so the rest keep their order.
    return sorted(clubs, key=lambda club: club.pk != player.home_club_id)


def is_member(account: "_User | AnonymousUser", club_id: int) -> bool:
    """Whether the Account's own Player is in the Club, for that Account
    alone, whatever their settings."""
    return ClubMembership.objects.filter(
        club_id=club_id, player__account_id=account.pk
    ).exists()


def stored_memberships(player: Player) -> list[tuple[Club, datetime]]:
    """Every membership OPEN stores for the player with its time, those of
    taken-down Clubs included, by OPEN Code. For their own data export."""
    rows = (
        ClubMembership.objects.filter(player=player)
        .select_related("club")
        .order_by("club__public_code")
    )
    return [(row.club, row.joined_at) for row in rows]


# Deletion


def delete_memberships_of(player_id: int) -> None:
    """Delete every membership of the Player, for Account deletion. Call with
    the Player locked. Records nothing of its own."""
    ClubMembership.objects.filter(player_id=player_id).delete()


def hold_players_of(club_ids: "Iterable[int]") -> None:
    """Lock the Clubs, then every player in one or with one as home club.

    Call before deleting Clubs, in the same transaction. The delete removes
    memberships and then clears home clubs, while a player who leaves holds
    their own row and then removes a membership, so without this each could
    wait for the other. ``FOR NO KEY UPDATE`` on the players does not wait
    for a match being recorded for them.
    """
    ids = list(club_ids)
    list(
        Club.objects.select_for_update()
        .filter(pk__in=ids)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    players = Player.objects.filter(
        Q(home_club_id__in=ids)
        | Q(pk__in=ClubMembership.objects.filter(club_id__in=ids).values("player_id"))
    )
    list(
        players.select_for_update(no_key=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


# After a release that does not know memberships


@dataclass(frozen=True)
class RepairedClubMembers:
    """What ``repair_club_members`` changed, in rows."""

    removed: int = 0
    hidden: int = 0


def repair_club_members(*, dry_run: bool = False) -> RepairedClubMembers:
    """Put right what the release before Club members can leave on this
    schema, during a deploy that replaces it or after a rollback to it.

    That release deletes Accounts without touching memberships, and lets
    players aged 13 to 17 show their home club. So this removes the
    memberships of deleted Players, and hides the Clubs of players under 18.
    Both are right at any time. A home club changed there is left alone: it
    cannot be told from a player's own choice, and the player settles it by
    leaving the earlier Club and saving the new one. Like migration 0035, it
    records no Audit Event.

    Each player is one small transaction, which reads the rows again under
    the Player lock, so a change made meanwhile wins. ``dry_run`` rolls each
    one back and returns the same counts.
    """
    changes = [
        _repair_player(player_id, dry_run=dry_run) for player_id in _players_to_repair()
    ]
    return RepairedClubMembers(
        removed=sum(change.removed for change in changes),
        hidden=sum(change.hidden for change in changes),
    )


def _shows_clubs_before_18(player: Player) -> bool:
    if player.birth_year is None or player.birth_month is None:
        return False
    return not is_adult(player.birth_year, player.birth_month)


def _players_to_repair() -> list[int]:
    """The players who may need a change, by primary key. Read unlocked."""
    shown = Player.objects.filter(privacy__club_visibility=Visibility.SIGNED_IN).only(
        "birth_year", "birth_month"
    )
    found = {player.pk for player in shown if _shows_clubs_before_18(player)}
    # Only a deleted Player has no birth year (ADR 0048).
    wrong = ClubMembership.objects.filter(player__birth_year__isnull=True)
    found.update(wrong.values_list("player_id", flat=True))
    return sorted(found)


@transaction.atomic
def _repair_player(player_id: int, *, dry_run: bool) -> RepairedClubMembers:
    player = Player.objects.select_for_update().filter(pk=player_id).first()
    if player is None:
        return RepairedClubMembers()
    removed = hidden = 0
    if player.birth_year is None:
        removed, _ = ClubMembership.objects.filter(player=player).delete()
    if _shows_clubs_before_18(player):
        hidden = PlayerPrivacy.objects.filter(
            player=player, club_visibility=Visibility.SIGNED_IN
        ).update(club_visibility=Visibility.PRIVATE)
    if dry_run:
        transaction.set_rollback(True)
    return RepairedClubMembers(removed=removed, hidden=hidden)
