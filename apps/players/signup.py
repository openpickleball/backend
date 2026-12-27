"""The signup details held for a new Account (issues #114, #215, #221, #222, #476).

Signup asks for the birth year and month, the gender division, the first
and last name, and optionally the city and region and the player's own
estimated rating (#862), before an Account exists (ADR 0017, ADR 0019,
ADR 0022, ADR 0150). The signup view holds them in the session,
bound to the new Account (``hold_signup_details``), and the Player create
endpoint (#124) reads them (``peek_signup_details``) and removes the hold
bound to the Account once the Player exists, or when the Account
already has one (``drop_signup_details``), whether or not it parsed.
``take_signup_details`` reads and removes in one call. The session never holds a
day of birth or a raw gender (ADR 0009). The names are held as the first
and last name, so the Player create endpoint can start a player aged 13
to 17 with the display name "First L." (ADR 0022). A hold in the shape
used before ADR 0070 (one legal name and the first name) is refused like a
malformed one, so the Player create endpoint takes every value from its
body. The hold also carries the version of each legal agreement the
signup accepted (ADR 0026), which the signup view records for the new
Account, and the player's own estimated rating with the time of signup when
they gave one (#862, ADR 0150).

An under-13 age, at signup, at the signup age check (#223), or at the
Player create endpoint, refuses the session (``refuse_signup``): it drops
any held details and any pending provider signup (#844), and sets a flag.
All three honor the flag (``is_signup_refused``), and logout keeps it.

Signup also stores the details in a ``SignupHold`` row for the new
Account (#476, ADR 0094), in the transaction that creates it. The row is
the source of truth: verifying the login address creates the Player from
it (``create_player_from_hold``), on any device, and so does a provider
signup whose login address the provider verified, in the signup's own
transaction (#176, ADR 0151). The Player create
endpoint reads it before the session hold. The session hold stays for
signups that started before the row existed, and because signup writes
the session alike for a new and a taken address (enumeration).

The accounts app imports this module, so it never imports that app back.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, TypedDict

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.encryption.keys import DecryptionError
from apps.players.estimate import format_estimated_rating, parse_estimated_rating
from apps.players.models import GenderDivision, Player, SignupHold
from apps.players.services import create_player

if TYPE_CHECKING:
    from collections.abc import Mapping

    from allauth.account.models import EmailAddress
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.contrib.sessions.backends.base import SessionBase

logger = logging.getLogger(__name__)

# The details a signup gave, until the Player create endpoint takes them.
SIGNUP_DETAILS_SESSION_KEY = "open_signup_details"
# Set when a signup, a signup age check, or a Player create was refused
# for age: the session cannot retry any of them.
SIGNUP_REFUSED_SESSION_KEY = "open_signup_refused"
# Where allauth keeps a pending provider signup: the provider, the person's
# id there, and their address. allauth has no constant for the key, and its
# ``clear_pending_signup`` needs a request. A test checks the key.
PENDING_PROVIDER_SESSION_KEY = "socialaccount_sociallogin"


def is_signup_refused(session: "SessionBase") -> bool:
    """Whether an under-13 age refused this session."""
    return session.get(SIGNUP_REFUSED_SESSION_KEY) is True


def refuse_signup(session: "SessionBase") -> None:
    """Refuse the session for age: drop any held details and any pending
    provider signup (#844), set the flag.

    A flag only, never the age or the gender division (ADR 0009). Every
    later refusal calls this too, since a refused session can come back
    from a provider with a new pending signup. With nothing to drop, a
    repeat leaves the session unmodified, so a retry never extends it.
    """
    session.pop(SIGNUP_DETAILS_SESSION_KEY, None)
    session.pop(PENDING_PROVIDER_SESSION_KEY, None)
    if not is_signup_refused(session):
        session[SIGNUP_REFUSED_SESSION_KEY] = True


@dataclass(frozen=True)
class SignupDetails:
    """A signup's birth year and month, gender division, first and last
    name, and city and region (empty when not given), and the player's own
    estimated rating with the time of signup (None when not given, #862)."""

    birth_year: int
    birth_month: int
    gender_division: str
    first_name: str
    last_name: str
    city: str
    region: str
    estimated_rating: Decimal | None = None
    estimated_rating_given_at: datetime | None = None


def details_from_signup_form(cleaned: "Mapping[str, Any]") -> SignupDetails:
    """The details from the sign-up form's cleaned data (``SignupAgeForm``).

    Email sign-up and provider sign-up both use it, so neither misses a
    field. An estimated rating gets the time of the call, the sign-up.
    """
    estimate = cleaned["estimated_rating"]
    return SignupDetails(
        birth_year=cleaned["birth_year"],
        birth_month=cleaned["birth_month"],
        gender_division=cleaned["gender_division"],
        first_name=cleaned["first_name"],
        last_name=cleaned["last_name"],
        city=cleaned["city"],
        region=cleaned["region"],
        estimated_rating=estimate,
        estimated_rating_given_at=None if estimate is None else timezone.now(),
    )


class NewProfile(TypedDict):
    """``create_player``'s values besides the Account."""

    first_name: str
    last_name: str
    birth_year: int
    birth_month: int
    gender_division: str
    city: str | None
    region: str | None
    estimated_rating: Decimal | None
    estimated_rating_given_at: datetime | None


def profile_from_details(details: SignupDetails) -> NewProfile:
    """``create_player``'s values from the details given at signup.

    ``create_player`` builds the display name from the first and last
    name: "First Last"
    for an adult, "First L." for a player aged 13 to 17 (ADR 0062).
    """
    return {
        "first_name": details.first_name,
        "last_name": details.last_name,
        "birth_year": details.birth_year,
        "birth_month": details.birth_month,
        "gender_division": details.gender_division,
        "city": details.city,
        "region": details.region,
        "estimated_rating": details.estimated_rating,
        "estimated_rating_given_at": details.estimated_rating_given_at,
    }


def hold_signup_details(
    session: "SessionBase",
    account: "AbstractBaseUser | None",
    details: SignupDetails,
    agreements: "Mapping[str, int] | None" = None,
) -> None:
    """Keep a signup's details in the session.

    Bound to ``account`` (None when signup created no Account), so a later
    login to another Account in the same session never receives them. The
    value holds the Account's pk, which stays on the server. ``agreements``
    is the version of each legal agreement the signup accepted (#222,
    ADR 0026), held as given; the Player create endpoint never reads it.
    """
    held: dict[str, object] = {
        "account": account.pk if account is not None else None,
        "year": details.birth_year,
        "month": details.birth_month,
        "gender_division": details.gender_division,
        "first_name": details.first_name,
        "last_name": details.last_name,
        "city": details.city,
        "region": details.region,
    }
    given_at = details.estimated_rating_given_at
    if details.estimated_rating is not None and given_at is not None:
        held["estimated_rating"] = format_estimated_rating(details.estimated_rating)
        held["estimated_rating_given_at"] = given_at.isoformat()
    if agreements is not None:
        held["agreements"] = dict(agreements)
    session[SIGNUP_DETAILS_SESSION_KEY] = held


def peek_signup_details(
    session: "SessionBase", account: "AbstractBaseUser"
) -> SignupDetails | None:
    """The details held for ``account``, left in the session.

    None when nothing is held, it is held for another Account (or none),
    or the held value is malformed, the old shape (a legal name and the
    first name, no last name, ADR 0070) included. A missing or malformed
    estimated rating, or its time, drops only the estimate (#862). The
    Player create endpoint reads them first and takes them only once the
    Player exists, so a create that fails keeps them for a retry.
    """
    held = session.get(SIGNUP_DETAILS_SESSION_KEY)
    if not isinstance(held, dict) or account.pk is None:
        return None
    if held.get("account") != account.pk:
        return None
    year, month = held.get("year"), held.get("month")
    division = held.get("gender_division")
    if not isinstance(year, int) or isinstance(year, bool):
        return None
    if not isinstance(month, int) or isinstance(month, bool):
        return None
    if not isinstance(division, str) or division not in GenderDivision.values:
        return None
    first_name, last_name, city, region = (
        held.get(k) for k in ("first_name", "last_name", "city", "region")
    )
    if not isinstance(first_name, str) or not first_name:
        return None
    if not isinstance(last_name, str) or not last_name:
        return None
    if not isinstance(city, str) or not isinstance(region, str):
        return None
    estimate, given_at = _held_estimate(held)
    return SignupDetails(
        birth_year=year,
        birth_month=month,
        gender_division=division,
        first_name=first_name,
        last_name=last_name,
        city=city,
        region=region,
        estimated_rating=estimate,
        estimated_rating_given_at=given_at,
    )


def _held_estimate(
    held: "Mapping[str, object]",
) -> tuple[Decimal, datetime] | tuple[None, None]:
    """The session hold's estimated rating and its time, or neither."""
    text = held.get("estimated_rating_given_at")
    if not isinstance(text, str):
        return None, None
    try:
        estimate = parse_estimated_rating(held.get("estimated_rating"))
        given_at = datetime.fromisoformat(text)
    except (ValidationError, ValueError):
        return None, None
    if estimate is None or timezone.is_naive(given_at):
        return None, None
    return estimate, given_at


def take_signup_details(
    session: "SessionBase", account: "AbstractBaseUser"
) -> SignupDetails | None:
    """The details held for ``account``, removed once taken.

    A hold bound to ``account`` is removed even when it does not parse
    (the old shape from before ADR 0070, or malformed), so its plain-text
    values never outlive the Player; None is returned for it. None, with
    the session left as it was, when nothing is held or it is held for
    another Account (or none).
    """
    details = peek_signup_details(session, account)
    drop_signup_details(session, account)
    return details


def drop_signup_details(session: "SessionBase", account: "AbstractBaseUser") -> bool:
    """Remove the hold bound to ``account``, parsed or not.

    True when one was removed. A hold for another Account (or none), and
    a value that is not a hold, stay.
    """
    held = session.get(SIGNUP_DETAILS_SESSION_KEY)
    if not isinstance(held, dict) or account.pk is None:
        return False
    if held.get("account") != account.pk:
        return False
    del session[SIGNUP_DETAILS_SESSION_KEY]
    return True


def store_signup_hold(
    account: "AbstractBaseUser", details: SignupDetails
) -> SignupHold:
    """Store a signup's details for its new Account (#476).

    An estimated rating's time is the row's own ``created_at``, the moment
    of signup, so no second time is stored (#862).
    """
    return SignupHold.objects.create(
        account_id=account.pk,
        password_marker=account.get_session_auth_hash(),
        first_name=details.first_name,
        last_name=details.last_name,
        birth_year=details.birth_year,
        birth_month=details.birth_month,
        gender_division=details.gender_division,
        city=details.city,
        region=details.region,
        estimated_rating=details.estimated_rating,
    )


def stored_signup_details(account: "AbstractBaseUser") -> SignupDetails | None:
    """The details stored for ``account``, or None when there is no row."""
    hold = SignupHold.objects.filter(account_id=account.pk).first()
    if hold is None:
        return None
    return SignupDetails(
        birth_year=hold.birth_year,
        birth_month=hold.birth_month,
        gender_division=hold.gender_division,
        first_name=hold.first_name,
        last_name=hold.last_name,
        city=hold.city,
        region=hold.region,
        estimated_rating=hold.estimated_rating,
        estimated_rating_given_at=(
            None if hold.estimated_rating is None else hold.created_at
        ),
    )


def readable_signup_details(account: "AbstractBaseUser") -> SignupDetails | None:
    """The stored details, or None when there is no row or no key decrypts it.

    An undecryptable row counts as absent; one warning names only the
    Account's row id and the error class (#476 review).
    """
    try:
        return stored_signup_details(account)
    except DecryptionError as error:
        logger.warning(
            "Could not read the signup hold of Account %s (%s).",
            account.pk,
            type(error).__name__,
        )
        return None


def has_signup_hold(account: "AbstractBaseUser") -> bool:
    """Whether a row is stored for ``account``, without decrypting it."""
    return SignupHold.objects.filter(account_id=account.pk).exists()


def signup_password_stands(account: "AbstractBaseUser") -> bool:
    """Whether ``account``'s password is still the one set at signup.

    Compares the row's marker with the Account's current
    ``get_session_auth_hash()``. A reset or change of the password, a new
    ``SECRET_KEY``, or a rehash all give False. False without a row.
    """
    stored = (
        SignupHold.objects.filter(account_id=account.pk)
        .values_list("password_marker", flat=True)
        .first()
    )
    if not stored:
        return False
    return constant_time_compare(stored, account.get_session_auth_hash())


def delete_signup_hold(account: "AbstractBaseUser") -> bool:
    """Delete the row stored for ``account``. True when one was deleted."""
    deleted, _ = SignupHold.objects.filter(account_id=account.pk).delete()
    return deleted > 0


def create_player_from_hold(email_address: "EmailAddress") -> Player | None:
    """Create the Account's Player from its stored signup details.

    Called when an address is verified, inside that transaction (#476,
    ADR 0094), and by a provider signup whose new login address the
    provider verified, inside the signup's transaction (#176, ADR 0151).
    Only a verified address that is the Account's login
    (``User.email``) counts. An Account that already has a Player gets no
    second one, and its row is deleted. Without a row, or when the
    password is no longer the one set at signup
    (``signup_password_stands``), nothing happens.
    The row's read, the Player, and the row's delete share a savepoint:
    when ``create_player`` refuses (``ValidationError``), no key decrypts
    the row (``DecryptionError``), or the database fails
    (``DatabaseError``), all roll back, the row stays for the Player
    create endpoint, and one warning names only
    the Account's row id and the error class, never a value. Returns the
    new Player, or None.
    """
    if not email_address.verified:
        return None
    account = get_user_model()._default_manager.filter(pk=email_address.user_id).first()
    if account is None or email_address.email.lower() != account.email.lower():
        return None
    if Player.objects.filter(account_id=account.pk).exists():
        delete_signup_hold(account)
        return None
    if not signup_password_stands(account):
        # The password changed since signup, so the details may be a
        # stranger's: the player confirms or replaces them (ADR 0094).
        return None
    try:
        with transaction.atomic():
            # Read inside the savepoint too: a row no key decrypts, or a
            # database error, must not fail the verification.
            details = stored_signup_details(account)
            if details is None:
                return None
            player = create_player(account=account, **profile_from_details(details))
            delete_signup_hold(account)
    except (ValidationError, DecryptionError, DatabaseError) as error:
        logger.warning(
            "Could not create the Player of Account %s from its signup hold (%s).",
            account.pk,
            type(error).__name__,
        )
        return None
    return player


def sweep_signup_holds() -> int:
    """Delete the rows stored more than ``SIGNUP_HOLD_DAYS`` ago.

    Every row goes 30 days after signup, whether or not the Account
    verified, so no details are kept longer (#476, ADR 0094). Logs and
    returns the count only.
    """
    cutoff = timezone.now() - timedelta(days=settings.SIGNUP_HOLD_DAYS)
    deleted, _ = SignupHold.objects.filter(created_at__lt=cutoff).delete()
    logger.info("Deleted %s old signup holds.", deleted)
    return deleted
