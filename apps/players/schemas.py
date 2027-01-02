"""The API's request and response schemas for Players (issue #124).

The signed-in Account's own Player (``MyPlayerOut``) shows every profile
field and privacy setting, to that Account only. No schema here carries a
row id. Another Account's view of a player
(``PlayerProfileOut``) holds only the OPEN Code, the display name, and the
city and region, the home club, the gender division, the age, and the age
group when the player's privacy settings let the viewer see them: never the
first or last name or the birth year or month (ADR 0009). The age and the
age group are worked out here from the birth year and month, and are null
for a player under 18, for every viewer (issue #563, ADR 0132).
"""

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated

from django.core.exceptions import ValidationError as DjangoValidationError
from ninja import Field, Schema
from pydantic import (
    BeforeValidator,
    ConfigDict,
    JsonValue,
    StrictBool,
    StrictInt,
    WithJsonSchema,
)
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from apps.clubs.schemas import ClubPictureOut
from apps.players.age import age_group, age_limit_date, shown_age
from apps.players.estimate import (
    REMOVE_ONLY_MESSAGE,
    format_estimated_rating,
    parse_estimated_rating,
)
from apps.players.models import (
    SET_ONCE_CODE,
    SET_ONCE_MESSAGES,
    NameFormat,
    PictureReportReason,
    Player,
    PlayerPrivacy,
    Visibility,
)
from apps.players.pictures import (
    SIZES,
    may_upload,
    picture_shown_to,
    picture_url,
)
from apps.players.services import is_name_format_locked

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


_HOME_CLUB_IN = (
    "The OPEN Code of the Club the player plays at, or null for none. An "
    "unknown or malformed code is refused with a 422 on home_club, and so "
    "is a Club that is not available now, because an OPEN moderator took "
    "its page down."
)
_CLUB_VISIBILITY = (
    "Who may see which Clubs the player belongs to: signed_in for any "
    "signed-in player, private for only the player. It covers the home club "
    "on the player's profile, and whether a Club's member list and member "
    "count include the player. They include only a player whose "
    "search_visibility is signed_in too. A Club's ranking "
    "(GET /api/v1/clubs/{code}/rankings) needs both of these and "
    "ranking_visibility. It also decides whether a Club lists the player's "
    "matches there (GET /api/v1/clubs/{code}/matches), those of events at "
    "the Club included, whatever search_visibility says and whether or not "
    "the player is a member: private takes the whole match out of the Club's "
    "list. A player who "
    "joined OPEN at 13 to 17 starts with private and keeps it at 18 until they change it. Only "
    "the player can change it, and not to signed_in while name_format_locked "
    "is true (the player is 13 to 17). The player's match history still "
    "names each match's Club."
)
_HOME_CLUB_VISIBILITY = (
    "Deprecated: the earlier name of club_visibility, with the same value "
    "always. Use club_visibility. A request that sends both with different "
    "values is refused with a 422."
)
# In the document only: ``deprecated=True`` would log a Python warning each
# time OPEN itself reads the field.
_DEPRECATED: dict[str, JsonValue] = {"deprecated": True}


_RECORDED_MATCH_EMAILS = (
    "Whether OPEN emails the player about a match recorded for them that "
    "counts without their confirmation. On for every player until they turn "
    "it off, at any age. It covers this one email: the in-app notification "
    "is always made, and every other email about a match is always sent. "
    "Only true or false is accepted. No other player and no partner "
    "application sees it."
)
_RATING_CHANGE_EMAILS = (
    "Whether OPEN emails the player when their singles or doubles rating "
    "changes after a match. The email is a summary, sent at most once a day. "
    "On for every player until they turn it off, at any age. It covers this "
    "one email. Only true or false is accepted. No other player and no partner "
    "application sees it."
)


# No example value in these: it could sway the answer (ADR 0150).
_ESTIMATED_RATING_IN = (
    "The player's own estimate of their rating, optional: a number from 2.00 "
    "to 8.00 with at most two decimals. Text is read exactly and a "
    "JSON number as the nearest float, so send text to have it read as "
    "typed. Null or an empty text means no answer and counts as not sent. "
    "Any other value counts as a profile field: sent alone while details "
    "stored at signup wait, it is read as replacing them, so the missing "
    "ones get a 422 and the stored ones stay. An empty body confirms the stored estimate with the rest. It is "
    "not a rating and never changes one. It is given once, "
    "here or at signup: after that the player can only remove it."
)
_ESTIMATED_RATING_OUT = (
    "The player's own estimate of their rating, given once, at signup or "
    "when the Player was created, with two decimals; null when they gave none "
    "or removed it. It is not a rating and never changes one. No other player "
    "and no partner application sees it."
)
_ESTIMATED_RATING_WAITING = (
    "The estimate of their own rating the player gave at signup, with two "
    "decimals; null when they gave none. It is not a rating and never "
    "changes one. No other player and no partner application sees it."
)


def _estimated_rating(value: object) -> Decimal | None:
    """The body's estimate, or a fixed 422 with the parser's code (#862)."""
    try:
        return parse_estimated_rating(value)
    except DjangoValidationError as error:
        raise PydanticCustomError(error.code or "invalid", str(error.message)) from None


EstimatedRatingIn = Annotated[
    Decimal | None,
    BeforeValidator(_estimated_rating),
    WithJsonSchema(
        {"anyOf": [{"type": "string"}, {"type": "number"}, {"type": "null"}]}
    ),
]


class PlayerCreateIn(Schema):
    """A new Player for the signed-in Account.

    ``birth_year`` and ``birth_month`` take JSON integers only: a boolean,
    a numeric string, or a float is refused, as ``Player.clean_fields``
    refuses them.

    The body is optional: none at all is read as ``{}``. With details
    stored at signup (ADR 0094), a body with no profile field
    confirms them and a body with any profile field replaces them, even
    when no key decrypts them. Without them, or with a body that sends no
    profile field and stored details no key decrypts, the body is read
    only when the session holds no details from signup (ADR 0017, ADR
    0019, ADR 0022). Read from the body,
    ``first_name``, ``last_name``, ``birth_year``, ``birth_month``, and
    ``gender_division`` are required, and the names get the same checks
    as at signup. Otherwise the stored or held details are used instead of
    every field here. When the Account already has a Player, only
    ``home_club`` is read. Either way the display name is built from the
    names: "First Last" for an adult, "First L." for a player aged 13 to 17 (ADR 0062).
    ``gender_division`` is ``mens`` or ``womens``. Optional text fields
    left out or null are empty. Unknown keys are refused, ``display_name``
    included.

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
    estimated_rating: EstimatedRatingIn = Field(None, description=_ESTIMATED_RATING_IN)
    home_club: str | None = Field(None, description=_HOME_CLUB_IN)


_GENDER_DIVISION_VISIBILITY = (
    "Who may see the player's gender division on their profile: signed_in "
    "for any signed-in player, private for only the player. A player who "
    "joined at 13 to 17 starts with private and keeps it at 18 until they "
    "change it. Only the player can change it, and not to signed_in while "
    "name_format_locked is true (the player is 13 to 17). Changing it to "
    "private and sending the stored value are always accepted. Private also "
    "hides the player's mixed, men's, and women's doubles category stats, "
    "and their rows in the rating history, from other players (ADR 0097). "
    "Private does not stop another player from working the division out from "
    "a doubles match when another player in it shows theirs: a player's match "
    "list shows the rating change of each match, which can give away whether "
    "the match was mixed, men's, or women's doubles (ADR 0156). "
    "Rankings exist only for singles and doubles, and follow their own "
    "settings. It also decides the ratings_by_division chart "
    "(GET /api/v1/insights/community): private leaves the player out of it "
    "from its next release, and ends the player's own standing in their "
    "division (GET /api/v1/me/insights/group-standing) at once. It does not "
    "cover a partner application the player allowed to "
    "see their gender division through Log in with OPEN."
)
_AGE_GROUP_VISIBILITY = (
    "Who may see the player's age and age group on their profile: signed_in "
    "for any signed-in player, private for only the player. A player who "
    "joined at 13 to 17 starts with private and keeps it at 18 until they "
    "change it; the player may change it at any age. Neither is shown to "
    "anyone before 18, whatever this setting. It also decides the "
    "ratings_by_age chart (GET /api/v1/insights/community): private leaves "
    "the player out of it from its next release, and ends the player's own "
    "standing in their age group (GET /api/v1/me/insights/group-standing) at "
    "once. It does not cover a partner "
    "application the player allowed to see their age through Log in with OPEN."
)

_CITY_REGION_VISIBILITY = (
    "Who may see the player's city and region on their profile and in "
    "player search results: signed_in for any signed-in player, private for "
    "only the player. A player who "
    "joined at 13 to 17 starts with private and keeps it at 18 until they "
    "change it. Only the player can change it, and not to signed_in while "
    "name_format_locked is true (the player is 13 to 17). Changing it to "
    "private and sending the stored value are always accepted. At private "
    "the player is also in no ranking with a region or city, and no search "
    "by region or city finds them, their own included."
)
_SEARCH_VISIBILITY = (
    "Whether the player appears in player search: signed_in to be found by "
    "any signed-in player, by name or, while city_region_visibility is "
    "signed_in too, by region and city; private to be left out of every "
    "search, the player's own included, and of every Club's member list, "
    "member count, and ranking. It hides nothing else: the display name still "
    "shows where it always does, the player can still be named in a match by "
    "OPEN Code, and a Club can still list a match they played there "
    "(GET /api/v1/clubs/{code}/matches). An adult starts with signed_in, a player aged 13 to "
    "17 with private, kept at 18 until they change it. Only the player can "
    "change it, and not to signed_in while name_format_locked is true (the "
    "player is 13 to 17). Changing it to private and sending the stored "
    "value are always accepted."
)
_RANKING_NOTE = (
    " Leaving a ranking changes no rating and hides no match: the ranking "
    "just skips the player, and the player's current ratings are still "
    "shown to signed-in players. It also decides the rating percentile: "
    "while it is private, the player has no percentile and their rating "
    "is not counted in anyone else's. An adult starts with signed_in, a "
    "player aged 13 to 17 with private, kept at 18 until they change it. "
    "Only the player can change it."
)
_RANKING_VISIBILITY = (
    "Whether the player appears in any ranking (GET /api/v1/rankings, and "
    "GET /api/v1/clubs/{code}/rankings for a Club's members, which needs "
    "club_visibility and search_visibility at signed_in too): signed_in to be listed for signed-in players when their rating "
    "qualifies, private to be left out of every ranking, whatever "
    "area_ranking_visibility says. Rankings exist only for the two official "
    "OPEN ratings, singles and doubles. It also decides the community stats: "
    "private leaves the player out of every community chart about players, "
    "such as the rating spread (GET /api/v1/insights/community), from its next "
    "release, and ends the player's own standing in their age group and "
    "division (GET /api/v1/me/insights/group-standing) at once."
    + _RANKING_NOTE
    + " Not to signed_in while name_format_locked is true (the player is 13 "
    "to 17), so a player aged 13 to 17 is in no ranking. Changing it to "
    "private and sending the stored value are always accepted."
)
_AREA_RANKING_VISIBILITY = (
    "Whether the player appears in rankings filtered by region or city: "
    "signed_in to be listed, private to be left out of them while staying in "
    "the rankings with no area and in the rankings of their Clubs. Has no effect while ranking_visibility is "
    "private, and the player is never in an area ranking while "
    "city_region_visibility is private. It covers rankings only: a player "
    "search by region or city follows search_visibility and "
    "city_region_visibility instead." + _RANKING_NOTE
)


_PICTURE_VISIBILITY = (
    "Who sees the player's profile picture: signed_in for every signed-in "
    "player, private for only the player. An adult starts with signed_in, "
    "a player aged 13 to 17 with private. Only the player can change it, "
    "and not to signed_in while name_format_locked is true (the player is "
    "13 to 17). Changing it to private and sending the stored value are "
    "always accepted."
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
    """Privacy settings to change. Only the settings sent change.

    division_ranking_visibility is no longer offered, since the men's and
    women's doubles rankings are gone: sending it is refused as an unknown
    field.
    """

    model_config = ConfigDict(extra="forbid")

    city_region_visibility: Visibility | None = Field(
        None, description=_CITY_REGION_VISIBILITY
    )
    stats_visibility: Visibility | None = None
    club_visibility: Visibility | None = Field(None, description=_CLUB_VISIBILITY)
    home_club_visibility: Visibility | None = Field(
        None,
        description=_HOME_CLUB_VISIBILITY,
        json_schema_extra=_DEPRECATED,
    )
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
    picture_visibility: Visibility | None = Field(None, description=_PICTURE_VISIBILITY)
    name_format: NameFormat | None = Field(None, description=_NAME_FORMAT)


def _refuse_set_once(name: str) -> BeforeValidator:
    """Refuse any value sent for ``name``, a field set once, at create.

    Null and the stored value included, with a fixed 422 on that field
    (ADR 0023).
    """

    def refuse(value: object) -> object:
        raise PydanticCustomError(SET_ONCE_CODE, SET_ONCE_MESSAGES[name])

    return BeforeValidator(refuse)


# Left out of the OpenAPI document, since no value is accepted.
SetOnceDisplayName = SkipJsonSchema[Annotated[object, _refuse_set_once("display_name")]]
SetOnceBirthYear = SkipJsonSchema[Annotated[object, _refuse_set_once("birth_year")]]
SetOnceBirthMonth = SkipJsonSchema[Annotated[object, _refuse_set_once("birth_month")]]
SetOnceGenderDivision = SkipJsonSchema[
    Annotated[object, _refuse_set_once("gender_division")]
]


def _only_null(value: object) -> None:
    """Refuse any estimate but null, with a fixed 422 on the field (#862)."""
    if value is not None:
        raise PydanticCustomError(SET_ONCE_CODE, REMOVE_ONLY_MESSAGE)


RemovedEstimatedRating = Annotated[None, BeforeValidator(_only_null)]
_ESTIMATED_RATING_REMOVE = (
    "Null removes the player's own estimated rating and the time they gave "
    "it. Only null is accepted: any other value is a 422 (`set_once`), and "
    "a removed estimate cannot be given again."
)


class PlayerUpdateIn(Schema):
    """Changes to the signed-in Account's own Player.

    Only the fields sent change. Null clears an optional text field
    (``city``, ``region``) and the home club. The birth year and month and the gender
    division are set once, when the Player is created, and cannot be sent
    here (ADR 0023). Neither can the display name: it is built from the
    first and last name given at signup, and the player changes only
    ``privacy.name_format`` (ADR 0062). Null removes the player's own
    ``estimated_rating``, and any other value for it is refused (#862).
    ``privacy`` changes the settings it names. Unknown keys are refused.
    """

    model_config = ConfigDict(extra="forbid")

    display_name: SetOnceDisplayName = None
    birth_year: SetOnceBirthYear = None
    birth_month: SetOnceBirthMonth = None
    gender_division: SetOnceGenderDivision = None
    city: str | None = None
    region: str | None = None
    home_club: str | None = Field(None, description=_HOME_CLUB_IN)
    recorded_match_emails: StrictBool | None = Field(
        None, description=_RECORDED_MATCH_EMAILS
    )
    rating_change_emails: StrictBool | None = Field(
        None, description=_RATING_CHANGE_EMAILS
    )
    estimated_rating: RemovedEstimatedRating = Field(
        None, description=_ESTIMATED_RATING_REMOVE
    )
    privacy: PrivacyIn | None = None


class PrivacyOut(Schema):
    """Who may see each of the player's other profile details."""

    city_region_visibility: Visibility = Field(description=_CITY_REGION_VISIBILITY)
    stats_visibility: Visibility
    club_visibility: Visibility = Field(description=_CLUB_VISIBILITY)
    home_club_visibility: Visibility = Field(
        description=_HOME_CLUB_VISIBILITY, json_schema_extra=_DEPRECATED
    )
    gender_division_visibility: Visibility = Field(
        description=_GENDER_DIVISION_VISIBILITY
    )
    age_group_visibility: Visibility = Field(description=_AGE_GROUP_VISIBILITY)
    search_visibility: Visibility = Field(description=_SEARCH_VISIBILITY)
    ranking_visibility: Visibility = Field(description=_RANKING_VISIBILITY)
    area_ranking_visibility: Visibility = Field(description=_AREA_RANKING_VISIBILITY)
    picture_visibility: Visibility = Field(description=_PICTURE_VISIBILITY)
    name_format: NameFormat = Field(description=_NAME_FORMAT)


_NAME_FORMAT_LOCKED = (
    "True while the player is 13 to 17: privacy.name_format cannot be changed "
    "to full, and privacy.city_region_visibility, privacy.search_visibility, "
    "privacy.ranking_visibility, privacy.gender_division_visibility, "
    "privacy.picture_visibility, and privacy.club_visibility cannot be "
    "changed to signed_in. Judged "
    "at the time of the request, so the app never works out an age."
)


class PlayerPictureOut(Schema):
    """A player's profile picture: the URLs of its two sizes, square WebP.

    Each URL is an API route that needs sign-in and changes with every
    new picture. It answers 404 once the picture is replaced or removed,
    or hidden from the viewer.
    """

    small: str = Field(description="The 128 pixel picture.")
    large: str = Field(description="The 512 pixel picture.")


def picture_out(player: Player, viewer: "_User | None") -> PlayerPictureOut | None:
    """``player``'s picture URLs when ``viewer`` may see it, else None.

    Load ``player`` with its ``privacy`` and ``account``.
    """
    if not picture_shown_to(player, viewer):
        return None
    return PlayerPictureOut(
        small=picture_url(player, SIZES[0]), large=picture_url(player, SIZES[1])
    )


_PICTURE_OUT = (
    "The player's profile picture, while their privacy settings let the "
    "viewer see it; null otherwise and when they have none."
)
_PICTURE_UPLOAD_ALLOWED = (
    "Whether the player may upload a profile picture now "
    "(POST /api/v1/me/player/picture): false while "
    "the player is 13 to 17 or their birth year and month are not known, "
    "and after a moderator blocked uploads. Judged at the time of the "
    "request, so the app never works out an age."
)


class HomeClubOut(Schema):
    """The Club a player says they play at: its OPEN Code and name."""

    code: str
    name: str


def home_club_out(player: Player) -> HomeClubOut | None:
    """The player's home club, or None when they have none or OPEN moderators
    took it down (#888). The stored choice stays for a put back."""
    club = player.home_club
    if club is None or club.taken_down_at is not None:
        return None
    return HomeClubOut(code=club.public_code, name=club.name)


class MyClubOut(Schema):
    """One of the player's own Clubs (#884), for the player alone."""

    club: str = Field(description="The Club's OPEN Code.")
    name: str
    city: str
    region: str
    picture: ClubPictureOut | None = Field(
        description="The Club's picture; null when it has none."
    )
    home_club: bool = Field(description="Whether it is the player's home club.")


class ClubMemberOut(Schema):
    """A member of a Club, as every signed-in Account sees one (#884)."""

    code: str
    display_name: str


class ClubMembersOut(Schema):
    """One page of a Club's members, and how many the list has in all."""

    items: list[ClubMemberOut]
    count: int


class SignupDetailsOut(Schema):
    """The details given at signup that wait for the player to confirm or
    replace them (#476, ADR 0094). An empty ``POST /api/v1/me/player``
    confirms them; a body with profile fields replaces them."""

    first_name: str
    last_name: str
    birth_year: int
    birth_month: int
    gender_division: str = Field(description="``mens`` or ``womens``.")
    city: str
    region: str
    estimated_rating: str | None = Field(description=_ESTIMATED_RATING_WAITING)


class MyPlayerCodeOut(Schema):
    """The signed-in Account's own Player, by its public code."""

    player: str = Field(description="Your OPEN Code.")
    profile_url: str = Field(description="Your public profile page.")


class MyPlayerOut(Schema):
    """The signed-in Account's own Player, with every profile field.

    Returned only to that Account. Empty optional text fields are ``""``.
    ``gender_division`` is ``""`` only for a Player stored before it was
    required (issue #215). ``first_name`` and ``last_name`` are the names
    given at signup, ``""`` only for a Player stored before them whose
    stored name did not split (ADR 0062). A client that needs the full
    name joins the two (ADR 0119). ``home_club`` is null when the player has
    none (issue #157), and while OPEN moderators have the Club taken down
    (#888): the choice is kept.
    """

    code: str
    display_name: str
    first_name: str
    last_name: str
    birth_year: int
    birth_month: int
    gender_division: str
    city: str
    region: str
    estimated_rating: str | None = Field(description=_ESTIMATED_RATING_OUT)
    estimated_rating_given_at: datetime | None = Field(
        description="When the player gave the estimate; null without one."
    )
    home_club: HomeClubOut | None = Field(
        description=(
            "The Club the player says they play at. Null when they have none, "
            "and while the Club is not available, because an OPEN moderator "
            "took its page down. OPEN keeps the choice then, and it comes "
            "back with the Club, unless the player sends another home club or "
            "null. So send home_club in an update only when the player "
            "changed it. The player's data export always holds the kept "
            "choice."
        )
    )
    recorded_match_emails: bool = Field(description=_RECORDED_MATCH_EMAILS)
    rating_change_emails: bool = Field(description=_RATING_CHANGE_EMAILS)
    privacy: PrivacyOut
    name_format_locked: bool = Field(description=_NAME_FORMAT_LOCKED)
    picture: PlayerPictureOut | None = Field(
        description="The player's own profile picture; null when they have none."
    )
    picture_upload_allowed: bool = Field(description=_PICTURE_UPLOAD_ALLOWED)


def my_player_out(player: Player, privacy: PlayerPrivacy) -> MyPlayerOut:
    """``player`` and its privacy settings, for its own Account."""
    return MyPlayerOut(
        code=player.public_code,
        display_name=player.display_name,
        first_name=player.first_name or "",
        last_name=player.last_name or "",
        birth_year=player.birth_year,
        birth_month=player.birth_month,
        gender_division=player.gender_division,
        city=player.city,
        region=player.region,
        estimated_rating=format_estimated_rating(player.estimated_rating),
        estimated_rating_given_at=player.estimated_rating_given_at,
        home_club=home_club_out(player),
        recorded_match_emails=player.recorded_match_emails,
        rating_change_emails=player.rating_change_emails,
        privacy=PrivacyOut(
            **{name: getattr(privacy, name) for name in PlayerPrivacy.FIELDS},
            # The earlier name of the same setting (#884).
            home_club_visibility=Visibility(privacy.club_visibility),
        ),
        name_format_locked=is_name_format_locked(player),
        picture=_own_picture(player),
        picture_upload_allowed=may_upload(player),
    )


def _own_picture(player: Player) -> PlayerPictureOut | None:
    """The player's own picture URLs, for its own Account."""
    if not player.picture_version:
        return None
    return PlayerPictureOut(
        small=picture_url(player, SIZES[0]), large=picture_url(player, SIZES[1])
    )


class PlayerProfileOut(Schema):
    """A player as another signed-in Account sees them.

    ``city`` and ``region`` are null when the player's
    ``city_region_visibility`` hides them from the viewer, and when they
    are empty, so the answer never tells the two apart. ``home_club`` is
    null when the player's ``club_visibility`` hides it from the
    viewer, when the player has none, and while OPEN moderators have the Club
    taken down (#888), alike (issue #157).
    ``gender_division``, ``age``, and ``age_group`` are null when their
    settings hide them from the viewer, and when the birth year and month
    or the gender division were removed, alike; ``age`` and ``age_group``
    are null too before 18, for every viewer.
    """

    code: str
    display_name: str
    city: str | None
    region: str | None
    home_club: HomeClubOut | None = Field(
        description=(
            "The Club the player says they play at, while their privacy "
            "settings let the viewer see it; null otherwise, when they have "
            "none, and while the Club is not available, because an OPEN "
            "moderator took its page down. The player's match history still "
            "names each match's Club."
        )
    )
    age: int | None = Field(
        description=(
            "The player's age in whole years, while their privacy settings "
            "let the viewer see it; null otherwise, before 18, and when it "
            "is not known. OPEN does not store the day of birth, so a player "
            "counts as born on the last day of their birth month. The age "
            "changes when that date begins at UTC-12 (12:00 UTC)."
        )
    )
    age_group: str | None = Field(
        description=(
            "The player's age group: 50+ from age 50, the only one, under "
            "the same privacy setting as the age; null otherwise."
        )
    )
    gender_division: str | None = Field(
        description=(
            "The player's gender division, mens or womens, while their "
            "privacy settings let the viewer see it; null otherwise and when "
            "it is not known."
        )
    )
    picture: PlayerPictureOut | None = Field(description=_PICTURE_OUT)


def player_profile_out(player: Player, viewer: "_User") -> PlayerProfileOut:
    """``player`` as ``viewer`` may see it.

    Load ``player`` with its ``privacy`` and ``account``, which
    ``visible_to`` reads, and its ``home_club``.
    """
    privacy = player.privacy
    shown = privacy.visible_to("city_region_visibility", viewer)
    club_shown = privacy.visible_to("club_visibility", viewer)
    known = _division_and_birth_known(player)
    division_shown = known and privacy.visible_to("gender_division_visibility", viewer)
    age_shown = known and privacy.visible_to("age_group_visibility", viewer)
    # One date for both, so one answer never straddles a birthday.
    today = age_limit_date()
    return PlayerProfileOut(
        code=player.public_code,
        display_name=player.display_name,
        city=(player.city or None) if shown else None,
        region=(player.region or None) if shown else None,
        home_club=home_club_out(player) if club_shown else None,
        age=(
            shown_age(player.birth_year, player.birth_month, today)
            if age_shown
            else None
        ),
        age_group=(
            age_group(player.birth_year, player.birth_month, today)
            if age_shown
            else None
        ),
        gender_division=player.gender_division if division_shown else None,
        picture=picture_out(player, viewer),
    )


def _division_and_birth_known(player: Player) -> bool:
    """Whether the birth year and month and the gender division are all
    set: a Player who had any of them removed (Account deletion, the
    under-13 removal) shows no age, age group, or gender division
    (issue #404)."""
    return (
        player.birth_year is not None
        and player.birth_month is not None
        and bool(player.gender_division)
    )


class PictureReportIn(Schema):
    """A report of a player's profile picture to OPEN Moderators.

    ``reason`` is one of the listed reasons. There is no free text.
    """

    model_config = ConfigDict(extra="forbid")

    reason: PictureReportReason


class PictureReportOut(Schema):
    """The report just made: the player's OPEN Code, the reason, and when
    it was made. It never names the reporter."""

    player: str
    reason: PictureReportReason
    created_at: datetime
