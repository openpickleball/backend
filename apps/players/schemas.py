"""The API's request and response schemas for Players (issue #124).

The signed-in Account's own Player (``MyPlayerOut``) shows every profile
field and privacy setting, to that Account only. No schema here carries a
row id. Another Account's view of a player
(``PlayerProfileOut``) holds only the OPEN Code, the display name, and the
city and region, the home club, the gender division, and the age group
when the player's privacy settings let the viewer see them: never the
legal name, the birth year or month, or the age (ADR 0009). The age group
is a band computed here from the birth year and month (issue #404), so the
age never leaves the server.
"""

from typing import TYPE_CHECKING, Annotated

from ninja import Field, Schema
from pydantic import BeforeValidator, ConfigDict, StrictInt
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from apps.players.age import age_group
from apps.players.models import (
    LEGAL_NAME_SET_ONCE_MESSAGE,
    SET_ONCE_CODE,
    SET_ONCE_MESSAGES,
    NameFormat,
    Player,
    PlayerPrivacy,
    Visibility,
)
from apps.players.services import is_name_format_locked

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


_HOME_CLUB_IN = (
    "The OPEN Code of the Club the player plays at, or null for none. An "
    "unknown or malformed code is refused with a 422 on home_club."
)
_HOME_CLUB_VISIBILITY = (
    "Who may see the player's home club. It covers the home club only: a "
    "match history the player shows still names each match's Club."
)


class PlayerCreateIn(Schema):
    """A new Player for the signed-in Account.

    ``birth_year`` and ``birth_month`` take JSON integers only: a boolean,
    a numeric string, or a float is refused, as ``Player.clean_fields``
    refuses them.

    The body is optional: none at all is read as ``{}``. With details
    stored at signup (ADR 0093), a body with no profile field
    confirms them and a body with any profile field replaces them, even
    when no key decrypts them. Without them, or with a body that sends no
    profile field and stored details no key decrypts, the body is read
    only when the session holds no details from signup (ADR 0017, ADR
    0019, ADR 0022). Read from the body,
    ``first_name``, ``last_name``, ``birth_year``, ``birth_month``, and
    ``gender_division`` are required, and the names get the same checks
    as at signup. Otherwise the stored or held details are used instead of
    every field here. When the Account already has a Player, only
    ``home_club`` is read. Either way the legal name is
    "First Last", and the display name is built from the names: "First
    Last" for an adult, "First L." for a player aged 13 to 17 (ADR 0062).
    ``gender_division`` is ``mens`` or ``womens``. Optional text fields
    left out or null are empty. Unknown keys are refused, ``display_name``
    and ``legal_name`` included.

    ``home_club`` is not a signup detail, so it is read from the body
    whether or not the session holds details (issue #157). Left out or
    null, the new Player has no home club.
    """

    model_config = ConfigDict(extra="forbid")

    first_name: str | None = None
    last_name: str | None = None
    birth_year: StrictInt | None = None
    birth_month: StrictInt | None = None
    gender_division: str | None = None
    city: str | None = None
    region: str | None = None
    home_club: str | None = Field(None, description=_HOME_CLUB_IN)


_RATING_VISIBILITY = (
    "Who may see the player's current ratings. A player who joined at 13 to "
    "17 starts with private and keeps it at 18 until they change it; only "
    "the player can change it to signed_in, and only from age 18. An adult's "
    "is always signed_in: current ratings cannot be hidden. Sending the "
    "stored value is always accepted."
)


_GENDER_DIVISION_VISIBILITY = (
    "Who may see the player's gender division on their profile: signed_in "
    "for any signed-in player, private for only the player. A player who "
    "joined at 13 to 17 starts with private and keeps it at 18 until they "
    "change it; the player may change it at any age. Private hides only this "
    "profile field. While the player's ratings are shown to signed-in "
    "players, a current rating in doubles_men or doubles_women still shows "
    "the division, and so do the men's and women's doubles rankings, which "
    "division_ranking_visibility leaves."
)
_AGE_GROUP_VISIBILITY = (
    "Who may see the player's age group on their profile: signed_in for any "
    "signed-in player, private for only the player. A player who joined at "
    "13 to 17 starts with private and keeps it at 18 until they change it; "
    "the player may change it at any age. The age group is never shown "
    "before 19, whatever this setting, and the age itself never is."
)

_CITY_REGION_VISIBILITY = (
    "Who may see the player's city and region on their profile and in "
    "player search results: signed_in for any signed-in player, private for "
    "only the player. A player who "
    "joined at 13 to 17 starts with private and keeps it at 18 until they "
    "change it. Only the player can change it, and not to signed_in while "
    "name_format_locked is true (the player is 13 to 17). Changing it to "
    "private and sending the stored value are always accepted. At private "
    "the player is also in no ranking with a region or city."
)
_SEARCH_VISIBILITY = (
    "Whether the player appears in player search: signed_in to be found by "
    "any signed-in player, private to be left out of every search, the "
    "player's own included. It hides nothing else: the display name still "
    "shows where it always does, and the player can still be named in a "
    "match by OPEN Code. An adult starts with signed_in, a player aged 13 to "
    "17 with private, kept at 18 until they change it. Only the player can "
    "change it, and not to signed_in while name_format_locked is true (the "
    "player is 13 to 17). Changing it to private and sending the stored "
    "value are always accepted."
)
_RANKING_NOTE = (
    " Leaving a ranking changes no rating and hides no match: the ranking "
    "just skips the player, and the rating lookup still follows "
    "rating_visibility. An adult starts with signed_in, a player aged 13 to "
    "17 with private, kept at 18 until they change it. Only the player can "
    "change it, at any age; a player aged 13 to 17 appears in no ranking "
    "anyway, since rating_visibility keeps their current ratings private."
)
_RANKING_VISIBILITY = (
    "Whether the player appears in any ranking (GET /api/v1/rankings): "
    "signed_in to be listed for signed-in players when their rating "
    "qualifies, private to be left out of every ranking, whatever "
    "area_ranking_visibility and division_ranking_visibility say." + _RANKING_NOTE
)
_AREA_RANKING_VISIBILITY = (
    "Whether the player appears in rankings filtered by region or city: "
    "signed_in to be listed, private to be left out of them while staying in "
    "the rankings with no area. Has no effect while ranking_visibility is "
    "private, and the player is never in an area ranking while "
    "city_region_visibility is private." + _RANKING_NOTE
)
_DIVISION_RANKING_VISIBILITY = (
    "Whether the player appears in the men's and women's doubles rankings "
    "(doubles_men and doubles_women), which show each listed player's gender "
    "division: signed_in to be listed, private to be left out of them while "
    "staying in the singles, doubles, and mixed doubles rankings. Has no "
    "effect while ranking_visibility is private." + _RANKING_NOTE
)


_NAME_FORMAT = (
    'How the display name shows the last name: full ("First Last") or '
    'first_last_initial ("First L."), built from the first and last name '
    "given at signup. An adult starts with full, a player aged 13 to 17 with "
    "first_last_initial. Changing it rebuilds the display name. Only the "
    "player can change it, and not to full while name_format_locked is true "
    "(the player is 13 to 17). Nothing changes it at 18. Sending the stored "
    "value is always accepted."
)


class PrivacyIn(Schema):
    """Privacy settings to change. Only the settings sent change."""

    model_config = ConfigDict(extra="forbid")

    city_region_visibility: Visibility | None = Field(
        None, description=_CITY_REGION_VISIBILITY
    )
    match_history_visibility: Visibility | None = None
    rating_history_visibility: Visibility | None = None
    stats_visibility: Visibility | None = None
    home_club_visibility: Visibility | None = Field(
        None, description=_HOME_CLUB_VISIBILITY
    )
    rating_visibility: Visibility | None = Field(None, description=_RATING_VISIBILITY)
    gender_division_visibility: Visibility | None = Field(
        None, description=_GENDER_DIVISION_VISIBILITY
    )
    age_group_visibility: Visibility | None = Field(
        None, description=_AGE_GROUP_VISIBILITY
    )
    search_visibility: Visibility | None = Field(None, description=_SEARCH_VISIBILITY)
    ranking_visibility: Visibility | None = Field(None, description=_RANKING_VISIBILITY)
    area_ranking_visibility: Visibility | None = Field(
        None, description=_AREA_RANKING_VISIBILITY
    )
    division_ranking_visibility: Visibility | None = Field(
        None, description=_DIVISION_RANKING_VISIBILITY
    )
    name_format: NameFormat | None = Field(None, description=_NAME_FORMAT)


# The legal name is derived from the first and last name, not stored
# (ADR 0070), but PATCH still refuses it as set once.
_SET_ONCE_BODY_MESSAGES = {
    **SET_ONCE_MESSAGES,
    "legal_name": LEGAL_NAME_SET_ONCE_MESSAGE,
}


def _refuse_set_once(name: str) -> BeforeValidator:
    """Refuse any value sent for ``name``, a field set once, at create.

    Null and the stored value included, with a fixed 422 on that field
    (ADR 0023).
    """

    def refuse(value: object) -> object:
        raise PydanticCustomError(SET_ONCE_CODE, _SET_ONCE_BODY_MESSAGES[name])

    return BeforeValidator(refuse)


# Left out of the OpenAPI document, since no value is accepted.
SetOnceDisplayName = SkipJsonSchema[Annotated[object, _refuse_set_once("display_name")]]
SetOnceLegalName = SkipJsonSchema[Annotated[object, _refuse_set_once("legal_name")]]
SetOnceBirthYear = SkipJsonSchema[Annotated[object, _refuse_set_once("birth_year")]]
SetOnceBirthMonth = SkipJsonSchema[Annotated[object, _refuse_set_once("birth_month")]]
SetOnceGenderDivision = SkipJsonSchema[
    Annotated[object, _refuse_set_once("gender_division")]
]


class PlayerUpdateIn(Schema):
    """Changes to the signed-in Account's own Player.

    Only the fields sent change. Null clears an optional text field
    (``city``, ``region``) and the home club. The birth year and month and the gender
    division are set once, when the Player is created, and cannot be sent
    here (ADR 0023). Neither can the display name or the legal name: both
    are built from the first and last name given at signup, and the
    player changes only ``privacy.name_format`` (ADR 0062). ``privacy``
    changes the settings it names. Unknown keys are refused.
    """

    model_config = ConfigDict(extra="forbid")

    display_name: SetOnceDisplayName = None
    legal_name: SetOnceLegalName = None
    birth_year: SetOnceBirthYear = None
    birth_month: SetOnceBirthMonth = None
    gender_division: SetOnceGenderDivision = None
    city: str | None = None
    region: str | None = None
    home_club: str | None = Field(None, description=_HOME_CLUB_IN)
    privacy: PrivacyIn | None = None


class PrivacyOut(Schema):
    """Who may see each of the player's other profile details."""

    city_region_visibility: Visibility = Field(description=_CITY_REGION_VISIBILITY)
    match_history_visibility: Visibility
    rating_history_visibility: Visibility
    stats_visibility: Visibility
    home_club_visibility: Visibility = Field(description=_HOME_CLUB_VISIBILITY)
    rating_visibility: Visibility = Field(description=_RATING_VISIBILITY)
    gender_division_visibility: Visibility = Field(
        description=_GENDER_DIVISION_VISIBILITY
    )
    age_group_visibility: Visibility = Field(description=_AGE_GROUP_VISIBILITY)
    search_visibility: Visibility = Field(description=_SEARCH_VISIBILITY)
    ranking_visibility: Visibility = Field(description=_RANKING_VISIBILITY)
    area_ranking_visibility: Visibility = Field(description=_AREA_RANKING_VISIBILITY)
    division_ranking_visibility: Visibility = Field(
        description=_DIVISION_RANKING_VISIBILITY
    )
    name_format: NameFormat = Field(description=_NAME_FORMAT)


_NAME_FORMAT_LOCKED = (
    "True while the player is 13 to 17: privacy.name_format cannot be changed "
    "to full, and privacy.city_region_visibility and privacy.search_visibility "
    "cannot be changed to signed_in. Judged at the time of the request, so "
    "the app never works out an age."
)


class HomeClubOut(Schema):
    """The Club a player says they play at: its OPEN Code and name."""

    code: str
    name: str


def home_club_out(player: Player) -> HomeClubOut | None:
    """The player's home club, or None when they have none."""
    club = player.home_club
    if club is None:
        return None
    return HomeClubOut(code=club.public_code, name=club.name)


class SignupDetailsOut(Schema):
    """The details given at signup that wait for the player to confirm or
    replace them (#476, ADR 0093). An empty ``POST /api/v1/me/player``
    confirms them; a body with profile fields replaces them."""

    first_name: str
    last_name: str
    birth_year: int
    birth_month: int
    gender_division: str = Field(description="``mens`` or ``womens``.")
    city: str
    region: str


class MyPlayerOut(Schema):
    """The signed-in Account's own Player, with every profile field.

    Returned only to that Account. Empty optional text fields are ``""``.
    ``gender_division`` is ``""`` only for a Player stored before it was
    required (issue #215). ``first_name`` and ``last_name`` are the names
    given at signup, ``""`` only for a Player stored before them whose
    legal name did not split (ADR 0062). ``legal_name`` is not stored: it
    is derived from them, "First Last", and ``""`` when they are not
    known (ADR 0070). ``home_club`` is null when the player has none
    (issue #157).
    """

    code: str
    display_name: str
    legal_name: str
    first_name: str
    last_name: str
    birth_year: int
    birth_month: int
    gender_division: str
    city: str
    region: str
    home_club: HomeClubOut | None
    privacy: PrivacyOut
    name_format_locked: bool = Field(description=_NAME_FORMAT_LOCKED)


def my_player_out(player: Player, privacy: PlayerPrivacy) -> MyPlayerOut:
    """``player`` and its privacy settings, for its own Account."""
    return MyPlayerOut(
        code=player.public_code,
        display_name=player.display_name,
        legal_name=player.legal_name,
        first_name=player.first_name or "",
        last_name=player.last_name or "",
        birth_year=player.birth_year,
        birth_month=player.birth_month,
        gender_division=player.gender_division,
        city=player.city,
        region=player.region,
        home_club=home_club_out(player),
        privacy=PrivacyOut(
            **{name: getattr(privacy, name) for name in PlayerPrivacy.FIELDS}
        ),
        name_format_locked=is_name_format_locked(player),
    )


class PlayerProfileOut(Schema):
    """A player as another signed-in Account sees them.

    ``city`` and ``region`` are null when the player's
    ``city_region_visibility`` hides them from the viewer, and when they
    are empty, so the answer never tells the two apart. ``home_club`` is
    null when the player's ``home_club_visibility`` hides it from the
    viewer, and when the player has none, alike (issue #157).
    ``gender_division`` and ``age_group`` (issue #404) are null when their
    settings hide them from the viewer, and when the birth year and month
    or the gender division were removed, alike; ``age_group`` is null too
    before 19.
    """

    code: str
    display_name: str
    city: str | None
    region: str | None
    home_club: HomeClubOut | None = Field(
        description=(
            "The Club the player says they play at, while their privacy "
            "settings let the viewer see it; null otherwise and when they "
            "have none. A match history the player shows still names each "
            "match's Club."
        )
    )
    age_group: str | None = Field(
        description=(
            "The player's age group (18+, 35+, 50+, or 65+: the highest one "
            "they have reached), while their privacy settings let the viewer "
            "see it; null otherwise, before 18, and when it is not known. "
            "Never the age."
        )
    )
    gender_division: str | None = Field(
        description=(
            "The player's gender division, mens or womens, while their "
            "privacy settings let the viewer see it; null otherwise and when "
            "it is not known."
        )
    )


def player_profile_out(player: Player, viewer: "_User") -> PlayerProfileOut:
    """``player`` as ``viewer`` may see it.

    Load ``player`` with its ``privacy`` and ``account``, which
    ``visible_to`` reads, and its ``home_club``.
    """
    privacy = player.privacy
    shown = privacy.visible_to("city_region_visibility", viewer)
    club_shown = privacy.visible_to("home_club_visibility", viewer)
    known = _division_and_birth_known(player)
    division_shown = known and privacy.visible_to("gender_division_visibility", viewer)
    group_shown = known and privacy.visible_to("age_group_visibility", viewer)
    return PlayerProfileOut(
        code=player.public_code,
        display_name=player.display_name,
        city=(player.city or None) if shown else None,
        region=(player.region or None) if shown else None,
        home_club=home_club_out(player) if club_shown else None,
        age_group=(
            age_group(player.birth_year, player.birth_month) if group_shown else None
        ),
        gender_division=player.gender_division if division_shown else None,
    )


def _division_and_birth_known(player: Player) -> bool:
    """Whether the birth year and month and the gender division are all
    set: a Player who had any of them removed (Account deletion, the
    under-13 removal) shows neither the age group nor the gender division
    (issue #404)."""
    return (
        player.birth_year is not None
        and player.birth_month is not None
        and bool(player.gender_division)
    )
