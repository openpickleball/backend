"""The signed address of a rating card, and who the card shows (issue #717,
ADR 0149).

An application's server asks OPEN for a card address
(``create_rating_cards``). The address holds a token: the application's
``client_id`` and the player's OPEN Code, signed with OPEN's key and good
for ``RATING_CARD_URL_SECONDS``. So the card knows which application is
asking, and no application can make an address for another. The token says
nothing about the player: every well-formed code gets one.

``card_player`` is the one function that decides who is shown, on every
request. The card is the one place a rating is shown without an OPEN
sign-in, so a way around it is a security bug (CLAUDE.md, hard rule 8).
"""

from dataclasses import dataclass
from typing import Final

from django.conf import settings
from django.core import signing

from apps.partners.linked_apps import linked_app_scopes
from apps.partners.models import PartnerApplication
from apps.partners.registration import is_client_id
from apps.partners.scopes import Scope, linking_scopes_for, scopes_for
from apps.players.models import Player
from apps.players.sharing import ratings_shared_with_partners
from apps.public_ids.codes import CodeType, normalize

# Fixed, not a setting: how long a copied address can work (ADR 0149).
RATING_CARD_URL_SECONDS: Final = 3600
# OPEN's own: nothing else OPEN signs is a card token, or the reverse.
TOKEN_SALT: Final = "apps.embed.rating-card"  # noqa: S105 - a salt, not a secret
# Room for the longest client_id (255 characters, each up to 12 bytes in
# JSON), then base64, the time, and the signature. Checked first, so longer
# text is never hashed.
TOKEN_MAX_LENGTH: Final = 4200


@dataclass(frozen=True)
class SignedCard:
    """What a token with a good signature names."""

    client_id: str
    code: str
    expired: bool


def card_token(client_id: str, code: str) -> str:
    """A new token for the application's card of the player with ``code``."""
    return signing.dumps([client_id, code], salt=TOKEN_SALT)


def read_card_token(token: str) -> SignedCard | None:
    """What ``token`` names, or None when OPEN did not sign it for a card.

    An expired token is still read, so that its card is framed as before and
    shows the neutral card.
    """
    if len(token) > TOKEN_MAX_LENGTH:
        return None
    try:
        payload = signing.loads(token, salt=TOKEN_SALT)
    except signing.BadSignature:
        return None
    match payload:
        case [str(client_id), str(code)] if is_client_id(client_id):
            return SignedCard(client_id, code, expired=_is_expired(token))
    return None


def _is_expired(token: str) -> bool:
    try:
        signing.loads(token, salt=TOKEN_SALT, max_age=RATING_CARD_URL_SECONDS)
    except signing.SignatureExpired:
        return True
    return False


def card_application(client_id: str) -> PartnerApplication | None:
    """The application a token names, with only what a card needs of it."""
    return (
        PartnerApplication.objects.filter(client_id=client_id)
        .only(
            "client_id",
            "client_type",
            "card_origins",
            "scope_set",
            "is_sandbox",
            "approved_at",
            "suspended_at",
            "revoked_at",
            "linking_approved_at",
        )
        .first()
    )


def card_player(
    card: SignedCard, application: PartnerApplication, *, fetch_dest: str | None
) -> Player | None:
    """The player the card shows, or None for the neutral card.

    ``fetch_dest`` is the browser's ``Sec-Fetch-Dest``, or None without one.
    Every query runs whatever the answer will be, and each condition is
    judged only after them, so neither the queries nor the time they take
    tells a hidden player and an unknown code apart. Anything missing means
    None.
    """
    player = (
        Player.objects.select_related("account")
        .only("public_code", "birth_year", "birth_month", "account__is_active")
        # A code of the wrong form, which only OPEN could have signed, matches
        # nobody, and is still looked up.
        .filter(public_code=normalize(card.code, CodeType.PLAYER) or "")
        .first()
    )
    allowed = linked_app_scopes(
        None if player is None else player.account_id, application.pk
    )
    if (
        player is not None
        and settings.RATING_CARDS_ENABLED is True
        and not card.expired
        # Shown in an iframe, or in a browser that does not say: a copied
        # address opened in a tab, or in a <frame>, shows no rating.
        and fetch_dest in (None, "iframe")
        # Approved, not suspended or revoked, and approved for Log in with
        # OPEN; then the moderators' Scope Set.
        and Scope.RATINGS_READ in linking_scopes_for(application)
        and Scope.RATINGS_READ in scopes_for(application)
        and ratings_shared_with_partners(player)
        and Scope.RATINGS_READ in allowed
    ):
        return player
    return None
