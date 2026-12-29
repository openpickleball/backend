"""Create Players and change their profile fields and privacy settings.

Only the player changes their own Player (ADR 0009). The birth year and
month and the gender division are set once, when the Player is created:
``update_profile`` refuses them (ADR 0023). So are the first and last
name, and the display name is built from them: the player changes only
``name_format``, through ``update_privacy``, which rebuilds the display
name (issue #354, ADR 0062). ``update_profile`` and
``update_privacy`` refuse any other actor before writing anything. Each
change records one Audit Event in the same transaction. A profile change
records only the changed field names, never a value, because these are
identifying personal data fields (ADR 0009). A privacy change records the
changed settings' levels.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import Club
from apps.clubs.visibility import hold_shown_club
from apps.players.age import is_minor
from apps.players.estimate import REMOVE_ONLY_MESSAGE
from apps.players.memberships import (
    ClubLimitReached,
    club_members_enabled,
    ensure_member,
    remove_member,
)
from apps.players.models import (
    DEPRECATED_PRIVACY_SETTINGS,
    NAME_REQUIRED_MESSAGES,
    SET_ONCE_CODE,
    SET_ONCE_FIELDS,
    SET_ONCE_MESSAGES,
    NameFormat,
    Player,
    PlayerPrivacy,
    Visibility,
    has_visible_character,
    normalize_input,
)
from apps.players.names import display_name_for
from apps.players.ownership import NotOwnPlayer as NotOwnPlayer
from apps.players.ownership import lock_own_player, refuse_unless_owner
from apps.ratings.cache import invalidate_on_commit, player_scope

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Every profile field. ``update_profile`` refuses the set-once ones among
# them (``SET_ONCE_FIELDS``, which hold the display name too) before
# anything else (ADR 0023, ADR 0062).
PROFILE_FIELDS: tuple[str, ...] = (
    "display_name",
    "birth_year",
    "birth_month",
    "gender_division",
    "city",
    "region",
    "home_club",
    "recorded_match_emails",
    "rating_change_emails",
    # Only None is accepted, which removes it (issue #862).
    "estimated_rating",
)
# Fixed text, never the submitted value (CLAUDE.md, API).
UNKNOWN_CLUB_MESSAGE = "Choose an existing club."


INACTIVE_ACCOUNT_MESSAGE = "This account cannot have a player."
_NOT_TEXT = "Enter text."


def is_name_format_locked(player: Player) -> bool:
    """Whether ``name_format`` must stay ``first_last_initial`` now.

    True while the player is 13 to 17 on the age limit date
    (``apps.players.age``), judged at the time of the call, and for a
    Player whose birth year or month was removed, so it fails closed
    (issue #354, ADR 0062).
    """
    year, month = player.birth_year, player.birth_month
    if not isinstance(year, int) or not isinstance(month, int):
        return True
    if not 1 <= month <= 12:
        return True
    return is_minor(year, month)


def _starting_name_format(birth_year: object, birth_month: object) -> NameFormat:
    """``full`` for an adult, ``first_last_initial`` for anyone else.

    A malformed birth year or month gets the private format; ``full_clean``
    then refuses the Player anyway.
    """
    if (
        isinstance(birth_year, int)
        and not isinstance(birth_year, bool)
        and isinstance(birth_month, int)
        and not isinstance(birth_month, bool)
        and 1 <= birth_month <= 12
        and not is_minor(birth_year, birth_month)
    ):
        return NameFormat.FULL
    return NameFormat.FIRST_LAST_INITIAL


def _clean_names(first_name: object, last_name: object) -> tuple[str, str]:
    """The names, stripped, or ``ValidationError`` with fixed messages.

    Each must be text with a character that renders, so the display name
    is never built from nothing. ``full_clean`` checks the rest (control
    characters, lengths).
    """
    errors: dict[str, list[ValidationError]] = {}
    cleaned: dict[str, str] = {}
    for name, value in (("first_name", first_name), ("last_name", last_name)):
        if value is not None and not isinstance(value, str):
            errors[name] = [ValidationError(_NOT_TEXT)]
        elif value is None or not has_visible_character(value):
            errors[name] = [ValidationError(NAME_REQUIRED_MESSAGES[name])]
        else:
            cleaned[name] = value.strip()
    if errors:
        raise ValidationError(errors)
    return cleaned["first_name"], cleaned["last_name"]


def _refuse_non_club(value: object) -> None:
    """Refuse a home club that is neither a Club nor None, fixed text."""
    if value is not None and not isinstance(value, Club):
        raise ValidationError({"home_club": [ValidationError(UNKNOWN_CLUB_MESSAGE)]})


def _hold_club(club: Club) -> None:
    """Hold the Club row ``FOR KEY SHARE``, or refuse it as unknown.

    Call inside the write transaction, so a Club deleted or taken down
    (#888) meanwhile is a fixed ``ValidationError``, and a delete that comes
    later waits for the commit and then clears the home club (``SET_NULL``).
    """
    if not hold_shown_club(club.pk):
        raise ValidationError({"home_club": [ValidationError(UNKNOWN_CLUB_MESSAGE)]})


def create_player(
    *,
    account: "_User",
    first_name: str,
    last_name: str,
    birth_year: int,
    birth_month: int,
    gender_division: str,
    city: str | None = "",
    region: str | None = "",
    home_club: Club | None = None,
    estimated_rating: Decimal | None = None,
    estimated_rating_given_at: datetime | None = None,
) -> Player:
    """Create a Player for ``account``, with its privacy settings.

    Raises ``ValidationError`` for an invalid or missing value, for a
    player under 13 on the age limit date (``apps.players.age``), when
    the Account already has a Player, or when the stored Account is gone
    or inactive (read under its lock). ``first_name`` and ``last_name``
    are required (issue #354, ADR 0062): the display name is built from
    them and the starting ``name_format``. ``gender_division`` is required, ``mens`` or
    ``womens`` (issue #215). None for an optional text field means empty.
    A player aged 13 to 17 starts with every privacy setting ``PRIVATE``
    and ``name_format`` ``first_last_initial`` ("First L."), so out of
    player search (issue #323) and every ranking; an older one starts with
    every setting ``SIGNED_IN``, ``gender_division_visibility``,
    ``age_group_visibility``, ``search_visibility``, and the two ranking
    settings (#322) included (their model default is ``PRIVATE``), and
    ``name_format`` ``full`` ("First Last"). The deprecated columns
    (``DEPRECATED_PRIVACY_SETTINGS``, ADR 0097, ADR 0103) are written with the same
    level as before, so the previous release behaves the same during a
    deploy; nothing reads them since ADR 0123, and a later change may drop
    them. Turning 18 later changes no setting.
    ``home_club`` is optional (issue #157): without one the new Player has
    none. One given makes the Player a member of that Club (#884). ``estimated_rating`` is the player's own optional estimate
    (issue #862), never used in a rating, and ``estimated_rating_given_at``
    when they gave it: now when left out, and nothing without an estimate.
    Records no Audit Event: creating a Player changes no privacy
    setting.
    """
    _refuse_non_club(home_club)
    first, last = _clean_names(first_name, last_name)
    name_format = _starting_name_format(birth_year, birth_month)
    if estimated_rating is None:
        estimated_rating_given_at = None
    elif estimated_rating_given_at is None:
        estimated_rating_given_at = timezone.now()
    with transaction.atomic():
        # Lock the Account row, so two calls for one Account run their
        # one-Player check in turn and the second gets a ValidationError.
        # An Account deleted while this call waited is refused, so no
        # Player lands on a cleared row (ADR 0048).
        locked = (
            get_user_model().objects.select_for_update().filter(pk=account.pk).first()
        )
        if locked is None or not locked.is_active:
            raise ValidationError({"account": [INACTIVE_ACCOUNT_MESSAGE]})
        if home_club is not None:
            _hold_club(home_club)
        player = Player(
            account=account,
            display_name=display_name_for(first, last, name_format),
            first_name=first,
            last_name=last,
            birth_year=birth_year,
            birth_month=birth_month,
            gender_division=gender_division,
            city=city or "",
            region=region or "",
            home_club=home_club,
            estimated_rating=estimated_rating,
            estimated_rating_given_at=estimated_rating_given_at,
        )
        player.full_clean()
        player.save()
        if home_club is not None:
            ensure_member(player, home_club)
        written = (*PlayerPrivacy.SETTINGS, *DEPRECATED_PRIVACY_SETTINGS)
        if is_minor(player.birth_year, player.birth_month):
            private = dict.fromkeys(written, Visibility.PRIVATE)
            PlayerPrivacy.objects.create(
                player=player, name_format=NameFormat.FIRST_LAST_INITIAL, **private
            )
        else:
            shown = dict.fromkeys(written, Visibility.SIGNED_IN)
            PlayerPrivacy.objects.create(
                player=player, name_format=NameFormat.FULL, **shown
            )
    return player


# Fixed text, never the submitted value (CLAUDE.md, API).
FULL_NAME_FROM_18_MESSAGE = "Your full last name can be shown only from age 18."
SEARCH_FROM_18_MESSAGE = "You can be found in player search only from age 18."
CITY_REGION_FROM_18_MESSAGE = (
    "Your city and region can be shown to other players only from age 18."
)
RANKINGS_FROM_18_MESSAGE = "You can appear in rankings only from age 18."
GENDER_DIVISION_FROM_18_MESSAGE = (
    "Your gender can be shown to other players only from age 18."
)
PICTURE_FROM_18_MESSAGE = (
    "Your profile picture can be shown to other players only from age 18."
)
CLUBS_FROM_18_MESSAGE = "Your clubs can be shown to other players only from age 18."
# The settings a player aged 13 to 17 cannot widen to ``SIGNED_IN``
# (issue #323), each with its fixed refusal. ``ranking_visibility`` is the
# main ranking switch, so its lock keeps every player aged 13 to 17 out of
# every ranking (ADR 0097). ``gender_division_visibility`` also decides who
# sees the player's doubles category stats, which name the division, so
# OPEN shows neither to other players for a player aged 13 to 17. Another
# player can still work the division out from a doubles match when another
# player in it shows theirs (ADR 0156, accepted by the owner).
_WIDEN_FROM_18_MESSAGES = {
    "search_visibility": SEARCH_FROM_18_MESSAGE,
    "city_region_visibility": CITY_REGION_FROM_18_MESSAGE,
    "ranking_visibility": RANKINGS_FROM_18_MESSAGE,
    "gender_division_visibility": GENDER_DIVISION_FROM_18_MESSAGE,
    # A player aged 13 to 17 cannot upload a picture either (ADR 0107).
    "picture_visibility": PICTURE_FROM_18_MESSAGE,
    # A member list says who plays where, which one profile does not (#884).
    "club_visibility": CLUBS_FROM_18_MESSAGE,
}


def _refuse_unknown(keys: Iterable[object], allowed: tuple[str, ...]) -> None:
    # A fixed message: the keys are client input (CLAUDE.md, API).
    if any(not isinstance(key, str) or key not in allowed for key in keys):
        raise ValueError("Not a field that can be changed.")


def _refuse_set_once(keys: Iterable[str]) -> None:
    """Refuse every set-once field among ``keys``, whatever its value.

    Fixed messages, never the value (ADR 0023).
    """
    errors = {
        name: [ValidationError(SET_ONCE_MESSAGES[name], code=SET_ONCE_CODE)]
        for name in SET_ONCE_FIELDS
        if name in keys
    }
    if errors:
        raise ValidationError(errors)


def _refuse_new_estimate(changes: Mapping[str, object]) -> None:
    """Refuse anything but None for the estimated rating (issue #862).

    The player may remove their estimate, never set or change it, so the
    stored value is refused too, and the answer does not depend on what is
    stored. Fixed message, never the value.
    """
    if changes.get("estimated_rating") is not None:
        raise ValidationError(
            {
                "estimated_rating": [
                    ValidationError(REMOVE_ONLY_MESSAGE, code=SET_ONCE_CODE)
                ]
            }
        )


def _is_unchanged(name: str, value: object, stored: object) -> bool:
    """True when a submitted profile value matches the stored one.

    It matches as submitted, or once both are normalized, so a stored
    padded value resent as is or stripped is unchanged too.
    """
    if value == stored:
        return True
    return normalize_input(name, value) == normalize_input(name, stored)


def _join_home_club(locked: Player, club: object) -> bool:
    """Make the player a member of the home club they sent; True when their
    memberships changed (#884, ADR 0173).

    Call with the Club held and the Player locked, before the new home club
    is set. None removes only the home club. While ``CLUB_MEMBERS_ENABLED``
    is off, the membership of the home club it replaces ends too: the player
    cannot see or manage their Clubs in the app then, so earlier home clubs
    would pile up, fill the limit, and list the player there the day the
    switch is turned on.
    """
    changed = False
    earlier = locked.home_club_id
    if (
        not club_members_enabled()
        and earlier is not None
        and not (isinstance(club, Club) and club.pk == earlier)
    ):
        changed = remove_member(locked, earlier)
    if isinstance(club, Club):
        try:
            changed = ensure_member(locked, club) or changed
        except ClubLimitReached as error:
            if club.pk == earlier:
                # Resent unchanged, with its membership missing (the release
                # before #884 set it). It must not block the other changes.
                return changed
            raise ValidationError(
                {"home_club": [ValidationError(str(error), code="club_limit")]}
            ) from None
    return changed


def update_profile(
    *,
    player: Player,
    actor: "_User | AnonymousUser | None",
    changes: Mapping[str, object],
) -> Player:
    """Apply ``changes`` to the player's profile fields and return the Player.

    Raises ``NotOwnPlayer`` unless ``actor`` is the Player's own active
    Account, ``ValueError`` for a key outside ``PROFILE_FIELDS``, and
    ``ValidationError`` for an invalid value or for any set-once field
    (``SET_ONCE_FIELDS``: the birth year and month and the gender
    division), even one sent with its stored value (ADR 0023). Nothing is
    saved or recorded when any of these is raised, or when no value
    changed. ``home_club`` takes a Club or None, which removes it (issue
    #157); a Club that is gone or taken down (#888) is a ``ValidationError``
    with fixed text.
    ``recorded_match_emails`` turns the recorded match email on or off
    (issue #303), and ``rating_change_emails`` the rating change email
    (issue #58), each at any age. ``estimated_rating`` takes only None,
    which removes the player's own estimate with its time (issue #862).
    The audit records ``home_club`` by name only, like every profile field.
    A Club sent as home club is joined too (#884, ``_join_home_club``), one
    already stored included when its membership is missing and there is room.
    A new one past the limit is a ``ValidationError`` with code
    ``club_limit``.
    """
    refuse_unless_owner(player, actor)
    _refuse_unknown(changes, PROFILE_FIELDS)
    _refuse_set_once(changes)
    _refuse_new_estimate(changes)
    club = changes.get("home_club")
    _refuse_non_club(club)
    with transaction.atomic():
        if isinstance(club, Club):
            # Before the Player lock: a Club delete takes the Club, then
            # the Players it clears, so this order never cycles with it.
            _hold_club(club)
        locked = lock_own_player(player, actor)
        clubs_changed = "home_club" in changes and _join_home_club(locked, club)
        old = {name: getattr(locked, name) for name in PROFILE_FIELDS}
        # A submitted value equal to the stored one (as is, or both
        # normalized) is unchanged: not validated, saved, or listed. So a
        # client that resends a field is not blocked by a stored value a
        # later rule refuses, and an equal value of another type is never
        # written.
        submitted = {
            name: value
            for name, value in changes.items()
            if not _is_unchanged(name, value, old[name])
        }
        for name, value in submitted.items():
            setattr(locked, name, value)
        if "estimated_rating" in submitted:
            # Both are stored or neither is (issue #862).
            locked.estimated_rating_given_at = None
        locked.validate_changes(submitted)
        changed = sorted(
            name for name in submitted if getattr(locked, name) != old[name]
        )
        if changed:
            saved = set(changed)
            if "estimated_rating" in saved:
                saved.add("estimated_rating_given_at")
            locked.save(update_fields=saved)
        if clubs_changed:
            changed = sorted([*changed, "clubs"])
        if changed:
            # Names only: these are identifying fields (ADR 0009).
            record_event(
                action=AuditAction.PLAYER_PROFILE_CHANGE,
                target=locked,
                actor=actor,
                after={"changed_fields": changed},
            )
    player.refresh_from_db()
    return player


def _refuse_name_format(player: Player, stored: str, value: object) -> None:
    """Refuse ``full`` while ``is_name_format_locked`` (issue #354).

    The stored value is always accepted. Fixed message, never the value.
    """
    if value == stored or value != NameFormat.FULL:
        return
    if is_name_format_locked(player):
        raise ValidationError(
            {"name_format": ValidationError(FULL_NAME_FROM_18_MESSAGE, code="invalid")}
        )


def _refuse_widening_before_18(
    player: Player, name: str, stored: str, value: object
) -> None:
    """Refuse widening ``name`` to ``SIGNED_IN`` while the player is locked.

    Locked is ``is_name_format_locked``: 13 to 17 on the age limit date,
    judged at the time of the call, or no birth year and month, so it fails
    closed (issue #323). The stored value is always accepted, and so is
    ``PRIVATE``. Fixed message, never the value.
    """
    if value == stored or value != Visibility.SIGNED_IN:
        return
    if is_name_format_locked(player):
        raise ValidationError(
            {name: ValidationError(_WIDEN_FROM_18_MESSAGES[name], code="invalid")}
        )


def _rebuild_display_name(player: Player, name_format: str) -> None:
    """Rebuild and save the display name from the stored names.

    Call inside ``update_privacy``'s transaction, with the locked Player.
    A Player with no stored first or last name (stored before them, and
    its old legal name did not split, ADR 0062) keeps its display name.
    """
    first, last = player.first_name, player.last_name
    if not first or not last:
        return
    name = display_name_for(first, last, name_format)
    if name == player.display_name:
        return
    player.display_name = name
    player.validate_changes({"display_name"})
    player.save(update_fields=["display_name"])


def update_privacy(
    *,
    player: Player,
    actor: "_User | AnonymousUser | None",
    changes: Mapping[str, object],
) -> PlayerPrivacy:
    """Apply ``changes`` to the player's privacy settings and return them.

    Raises like ``update_profile``, with keys checked against
    ``PlayerPrivacy.FIELDS``, so a deprecated setting
    (``DEPRECATED_PRIVACY_SETTINGS``, ADR 0097, ADR 0103) is a ``ValueError``. A
    change to ``name_format`` follows ``_refuse_name_format``, and one to
    any setting in ``_WIDEN_FROM_18_MESSAGES`` (``search_visibility``,
    ``city_region_visibility``, ``ranking_visibility``,
    ``gender_division_visibility``, ``picture_visibility``, and
    ``club_visibility``, issue #323, ADR 0097, ADR 0107, ADR 0173) follows ``_refuse_widening_before_18``, all checked
    before anything is written. A
    ``name_format`` change rebuilds the display name from the stored first
    and last name in the same transaction (issue #354, ADR 0062). The
    Audit Event targets the Player, so it is one of the events about that
    player (#39), and records the old and new levels of the changed
    settings, ``name_format`` included, never a name.
    """
    refuse_unless_owner(player, actor)
    _refuse_unknown(changes, PlayerPrivacy.FIELDS)
    with transaction.atomic():
        locked = lock_own_player(player, actor)
        privacy = PlayerPrivacy.objects.select_for_update().get(player=locked)
        old = snapshot(privacy, PlayerPrivacy.FIELDS)
        if "name_format" in changes:
            _refuse_name_format(locked, old["name_format"], changes["name_format"])
        for name in _WIDEN_FROM_18_MESSAGES:
            if name in changes:
                _refuse_widening_before_18(locked, name, old[name], changes[name])
        for name, value in changes.items():
            setattr(privacy, name, value)
        privacy.full_clean()
        new = snapshot(privacy, PlayerPrivacy.FIELDS)
        changed = sorted(
            name for name in PlayerPrivacy.FIELDS if new[name] != old[name]
        )
        if changed:
            privacy.save(update_fields=changed)
            if "name_format" in changed:
                _rebuild_display_name(locked, new["name_format"])
            record_event(
                action=AuditAction.PRIVACY_CHANGE,
                target=locked,
                actor=actor,
                before={name: old[name] for name in changed},
                after={name: new[name] for name in changed},
            )
            # Cached reads about the player (ADR 0108), once this commits.
            invalidate_on_commit(player_scope(locked.public_code))
    # Replace the caller's cached row, so player.privacy shows the change.
    player.privacy = privacy
    player.display_name = locked.display_name
    return privacy
