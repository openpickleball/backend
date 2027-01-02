"""A player's linked apps: the list and removing one (issue #77, ADR 0117).

A Partner Application is linked to an Account when the Account has a Link
Consent for it (#76), a live player token from it
(``apps.partners.player_tokens.live_player_tokens``), an unexpired
authorization code from it not yet exchanged (a consent page whose
request predates the current linking approval issues one with no
consent, ADR 0116), or the Account's Player has an ``oauth_linked``
platform player link with it (#75). An AI assistant's Link Consent
approves nothing (ADR 0188), so on its own it links no assistant: an ended
connection leaves the list at once (#944). Client credentials tokens have no
Account and never count.

- ``linked_apps`` lists them for one Account, oldest first: the public id
  (``public_app_id``, #944), the ``client_id``, the name, the owning
  Organizer (or none, a platform), the scopes (the union of the consent's and
  those of the live tokens and the unexpired codes, #611), when it was linked
  (the consent's ``first_granted_at``; without a consent, the player's own
  link's ``created_at``; without either, the earliest ``created`` of every
  access token, refresh token, revoked ones included, and code the Account
  holds from it, so a rotation never moves it, and the refresh tokens a
  removal revoked and kept never date a link made again with a new consent),
  and when it was last used (the newest ``created`` of the access and refresh
  token rows the Account holds from it, ended ones included, except the
  revoked refresh tokens made before the linked date, which an earlier
  removal kept; none, null). An app whose last row another request deletes
  while the list reads is no longer linked and is left out. Never another
  Account's, never a row id, never a platform player ID.
- ``revoke_linked_app`` removes one, in one transaction: every token,
  grant, ID token, and device grant the application holds for the
  Account (``apps.partners.approval.revoke_account_tokens``: refresh
  tokens revoked and kept, the rest deleted), the Account's Link Consent
  and pending Link Requests for it, then the Player's own link
  (``apps.platform_links.services.remove_player_link``, which records
  ``platform_player_link.remove``), and records one ``oauth_link.revoke``
  Audit Event: the Account as actor, the Player as target (the Account
  itself without one), ``before`` the ``client_id`` and the consent's
  scopes, ``after`` the ``client_id`` and ``credentials_ended``. Never a
  platform player ID. An Organizer's link that the player's link
  superseded is left as it is (an open question on #77).
  It takes the public id, or the ``client_id``, and looks only among the
  Account's own linked apps, so anything else, and an inactive Account, is
  the same ``LinkedAppNotFound``, and nothing is written.
- ``end_assistant_access`` ends what every AI assistant holds for one
  Account (#944, ADR 0191): the same tokens, codes, consents, and requests
  as a removal. ``end_access_on_sign_in_change`` calls it in the
  transaction of every change of a password and of a first two-factor
  method, so somebody who briefly had the Account does not keep reading it
  through an assistant. Platforms keep their access. One ``oauth_link.end``
  Audit Event for each assistant that held something: no actor, the same
  target and ``before`` as a removal, and ``change`` in ``after``.

Lock order of the removal: the Account ``FOR UPDATE`` first, so a code
exchange, a refresh, a consent approval, and the player's own link
(which each hold the Account ``FOR KEY SHARE`` first) wait for it and
then find the code, the refresh token, the request, or the token gone;
then the application ``FOR KEY SHARE``, which waits for a moderator's
suspension, revocation, or change of the linking approval (``FOR
UPDATE``) and does not block other players' token saves; then the
Account's token, code, consent, and request rows, which it ends; then
the Player ``FOR KEY SHARE``, the platform player ID, and the link row,
in ``apps.platform_links.services``' order (the platform player ID lock
comes after every other row lock but the link row's).

The ending takes the same locks, the applications in primary key order. It
must take the Account ``FOR UPDATE`` itself: the password views hold it only
``FOR NO KEY UPDATE``, which does not wait for the ``FOR KEY SHARE`` of a
code exchange, a refresh, or an approval, so one could store new tokens after
the ending read them. It does so whatever the Account holds: a first assistant
could be allowed while the change runs.

Some rare cycles are left. In the first two, one request holds the Account
``FOR UPDATE`` and then needs that Account's token rows or the application:
a removal, a change of password or of a first two-factor method, or Account
deletion, for example. The other ends tokens, and wants the Account only at
commit:

- No staff needed: a token revoked at ``/oauth/revoke_token/`` or in the
  admin, or a used refresh token sent again, which ends its family. It updates
  a refresh token's row twice, so Postgres checks that row's foreign keys
  again at commit and wants the Account ``FOR KEY SHARE``.
- A moderator suspends or revokes an assistant or withdraws its linking. At
  commit it wants the Account of every player whose tokens it ended, the same
  way. It also wants the moderator's own, for the Audit Event, so their own
  Account can be the one held even when it has no token from that assistant,
  only a consent, a code, or a waiting link request.
- Staff set a moderator's password, and so hold their own Account too, while
  that moderator tries to remove those staff's own Player
  (``apps.players.underage.remove_underage_player``, always refused).

The database ends one of the two requests, whichever it picks. That request
fails whole and can be sent again, so no access outlives a change that
committed.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from allauth.mfa.models import Authenticator
from django.contrib.auth import get_user_model
from django.db import connection, models, transaction
from django.db.models import F, Max, Min, Q
from django.utils import timezone
from django.utils.crypto import salted_hmac
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)

from apps.accounts.mfa import MFA_METHOD_TYPES
from apps.accounts.sign_in_methods import SignInMethodChange
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.partners.approval import revoke_account_tokens
from apps.partners.models import LinkConsent, LinkRequest, PartnerApplication
from apps.partners.player_tokens import live_player_tokens
from apps.platform_links.services import player_link_dates, remove_player_link
from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

__all__ = [
    "LinkedApp",
    "LinkedAppNotFound",
    "end_access_on_sign_in_change",
    "end_assistant_access",
    "linked_app_scopes",
    "linked_apps",
    # Exported so a test can delete a row between the list's reads.
    "player_link_dates",
    "public_app_id",
    "revoke_linked_app",
]


_ID_SALT: Final = "apps.partners.linked_apps.public_app_id"
_ID_LENGTH: Final = 32


def public_app_id(application: PartnerApplication) -> str:
    """The id the API shows a linked app by: a keyed hash of its row id. An
    AI assistant's ``client_id`` can be a web address, which is awkward in a
    path."""
    digest: str = salted_hmac(
        _ID_SALT, str(application.pk), algorithm="sha256"
    ).hexdigest()
    return digest[:_ID_LENGTH]


class LinkedAppNotFound(Exception):
    """No app with this id is linked to the Account. Fixed
    text; the API answers it with its one 404."""


@dataclass(frozen=True)
class LinkedApp:
    """One app linked to the Account, as the connected apps page shows it."""

    id: str
    application: str
    name: str
    owner_organizer: str | None
    owner_name: str | None
    scopes: list[str]
    linked_at: datetime
    last_used_at: datetime | None


def _live_codes(account_id: Any, now: datetime) -> "models.QuerySet[Any]":
    """The Account's unexpired authorization codes from an application."""
    codes: models.QuerySet[Any] = get_grant_model().objects.filter(
        user_id=account_id, application_id__isnull=False, expires__gt=now
    )
    return codes


def _platform_consents(account_id: Any) -> "models.QuerySet[LinkConsent]":
    """The Account's Link Consents that link an app by themselves: every
    one but an AI assistant's (#944)."""
    return LinkConsent.objects.filter(
        account_id=account_id, application__is_assistant=False
    )


def linked_app_scopes(account_id: Any, application_id: Any) -> frozenset[str]:
    """The scopes ``linked_apps`` would list for this one Account and
    application: those of the Link Consent, the live player tokens, and the
    unexchanged codes together (#717, ADR 0149), leaving out an AI
    assistant's consent. Empty when nothing links them, and for the Player's
    own ``oauth_linked`` link, which holds no scope.

    One query, always, also for no Account: the rating card must not take
    less time for a code nobody has.
    """
    # Never None in the filters: they would then match the rows that have no
    # Account, the client credentials tokens. No Account has this id.
    owner = 0 if account_id is None else account_id
    now = timezone.now()
    held = [
        _platform_consents(owner),
        live_player_tokens(owner, now),
        _live_codes(owner, now),
    ]
    first, *rest = (
        rows.filter(application_id=application_id).order_by().values_list("scope")
        for rows in held
    )
    return frozenset(
        scope for (scopes,) in first.union(*rest) for scope in scopes.split()
    )


def _by_application(
    account_id: Any, ids: set[int], aggregate: type[Max] | type[Min], row_models: Any
) -> dict[int, datetime]:
    """The newest (``Max``) or oldest (``Min``) ``created`` of the
    Account's rows of ``row_models`` per application in ``ids``."""
    found: dict[int, datetime] = {}
    pick = max if aggregate is Max else min
    for model in row_models:
        for application_id, value in (
            model._default_manager.filter(user_id=account_id, application_id__in=ids)
            .values("application_id")
            .annotate(value=aggregate("created"))
            .values_list("application_id", "value")
        ):
            found[application_id] = (
                value
                if application_id not in found
                else pick(found[application_id], value)
            )
    return found


def _last_used(account_id: Any, linked: dict[int, datetime]) -> dict[int, datetime]:
    """The newest ``created`` per application in ``linked`` of the
    Account's access tokens and refresh tokens, leaving out the revoked
    refresh tokens made before that app's ``linked`` date: the ones an
    earlier removal kept."""
    since = Q()
    for application_id, linked_at in linked.items():
        since |= Q(application_id=application_id, created__gte=linked_at)
    found = _by_application(account_id, set(linked), Max, (get_access_token_model(),))
    for application_id, value in (
        get_refresh_token_model()
        .objects.filter(user_id=account_id, application_id__in=linked)
        .filter(Q(revoked__isnull=True) | since)
        .values("application_id")
        .annotate(value=Max("created"))
        .values_list("application_id", "value")
    ):
        found[application_id] = max(found.get(application_id, value), value)
    return found


def _player_id(account_id: Any) -> int | None:
    player_id: int | None = (
        Player.objects.filter(account_id=account_id)
        .values_list("pk", flat=True)
        .first()
    )
    return player_id


def linked_apps(account: "_User") -> list[LinkedApp]:
    """The apps linked to ``account``, oldest first, then by ``client_id``.
    See the module docstring."""
    now = timezone.now()
    consents = {
        row.application_id: row
        for row in LinkConsent.objects.filter(account_id=account.pk)
        .only("application_id", "scope", "first_granted_at")
        .annotate(of_assistant=F("application__is_assistant"))
    }
    linking = {pk for pk, row in consents.items() if not row.of_assistant}
    live: dict[int, set[str]] = {}
    for rows in (live_player_tokens(account.pk, now), _live_codes(account.pk, now)):
        for application_id, scope in rows.values_list("application_id", "scope"):
            live[application_id] = live.get(application_id, set()) | set(scope.split())
    player_id = _player_id(account.pk)
    links = player_link_dates(player_id) if player_id is not None else {}
    ids = linking | set(live) | set(links)
    if not ids:
        return []
    tokens = (get_access_token_model(), get_refresh_token_model())
    first = _by_application(account.pk, ids, Min, (*tokens, get_grant_model()))
    # The consent, else the link, else the token and code rows: the rows
    # a removal revoked and kept never date a new link. An app with none
    # lost its last row between the reads (another request removed it)
    # and is no longer linked.
    linked: dict[int, datetime] = {}
    for pk in ids:
        consent = consents.get(pk)
        if consent is not None:
            linked[pk] = consent.first_granted_at
        elif pk in links:
            linked[pk] = links[pk]
        elif pk in first:
            linked[pk] = first[pk]
    if not linked:
        return []
    last_used = _last_used(account.pk, linked)
    items: list[LinkedApp] = []
    for application in PartnerApplication.objects.filter(pk__in=linked).select_related(
        "organizer"
    ):
        pk = application.pk
        # The union: a code from a consent page made before the current
        # linking approval records no consent (ADR 0116), so a later,
        # narrower consent must not hide a live token's scope (#611).
        consent = consents.get(pk)
        granted = set(consent.scope.split()) if consent is not None else set()
        scopes = sorted(granted | live.get(pk, set()))
        organizer = application.organizer
        items.append(
            LinkedApp(
                id=public_app_id(application),
                application=application.client_id,
                name=application.name,
                owner_organizer=None if organizer is None else organizer.public_code,
                owner_name=None if organizer is None else organizer.name,
                scopes=scopes,
                linked_at=linked[pk],
                last_used_at=last_used.get(pk),
            )
        )
    items.sort(key=lambda item: (item.linked_at, item.application))
    return items


def _lock_account(account_id: Any) -> bool:
    """Lock the Account row ``FOR UPDATE``; True when it is active."""
    active: bool | None = (
        get_user_model()
        .objects.select_for_update()
        .filter(pk=account_id)
        .values_list("is_active", flat=True)
        .first()
    )
    return bool(active)


def _hold_application(application_id: Any) -> bool:
    """Lock the application row ``FOR KEY SHARE``; False when it is gone.
    Django has no share modes, so this is raw SQL, as in
    ``apps.accounts.locks.hold_active_account``."""
    table = connection.ops.quote_name(PartnerApplication._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {table} WHERE id = %s FOR KEY SHARE",  # noqa: S608 - table name from the model, value is a parameter
            [application_id],
        )
        return cursor.fetchone() is not None


def _linked_ids(account_id: Any, player_id: int | None, now: datetime) -> set[int]:
    """The applications linked to the Account, by row id."""
    held = (
        _platform_consents(account_id),
        live_player_tokens(account_id, now),
        _live_codes(account_id, now),
    )
    ids = {pk for rows in held for pk in rows.values_list("application_id", flat=True)}
    return ids if player_id is None else ids | set(player_link_dates(player_id))


def _named(app: str, ids: set[int]) -> PartnerApplication | None:
    """The application among ``ids`` that ``app`` names: by its public id,
    else by its ``client_id``, which app versions from before #944 send."""
    rows = list(PartnerApplication.objects.filter(pk__in=ids))
    by_id = {public_app_id(row): row for row in rows}
    return by_id.get(app) or {row.client_id: row for row in rows}.get(app)


def revoke_linked_app(account: "_User", app: str) -> None:
    """Remove the app that ``app``, its public id or ``client_id``, names
    from ``account``'s linked apps. Raises ``LinkedAppNotFound`` and writes
    nothing when it names no app linked to the Account, or the Account is
    inactive. See the module docstring."""
    with transaction.atomic():
        if not _lock_account(account.pk):
            raise LinkedAppNotFound
        player_id = _player_id(account.pk)
        linked = _linked_ids(account.pk, player_id, timezone.now())
        application = _named(app, linked)
        if application is None or not _hold_application(application.pk):
            raise LinkedAppNotFound
        # Again under the hold: a moderator may have ended it meanwhile.
        if application.pk not in _linked_ids(account.pk, player_id, timezone.now()):
            raise LinkedAppNotFound
        ended = _end_access(application, account.pk)
        remove_player_link(application, account)
        record_event(
            action=AuditAction.OAUTH_LINK_REVOKE,
            target=_target(account.pk, player_id),
            actor=account,
            before={"client_id": application.client_id, "scopes": ended.scopes},
            after={
                "client_id": application.client_id,
                "credentials_ended": ended.credentials,
            },
        )


@dataclass(frozen=True)
class _Ended:
    """What an application lost for one Account."""

    scopes: list[str]
    credentials: int
    consent: bool
    requests: int


def _end_access(application: PartnerApplication, account_id: Any) -> _Ended:
    """End every token and code the application holds for the Account and
    delete its Link Consent and Link Requests. Call it in a transaction,
    under the Account ``FOR UPDATE`` and the application ``FOR KEY SHARE``."""
    own = {"account_id": account_id, "application_id": application.pk}
    consent = LinkConsent.objects.filter(**own).only("scope").first()
    credentials = revoke_account_tokens(application, account_id)
    LinkConsent.objects.filter(**own).delete()
    requests, _ = LinkRequest.objects.filter(**own).delete()
    return _Ended(
        scopes=[] if consent is None else sorted(set(consent.scope.split())),
        credentials=credentials,
        consent=consent is not None,
        requests=requests,
    )


def _target(account_id: Any, player_id: int | None) -> models.Model:
    """Whom an Audit Event is about: the Player, else the Account."""
    if player_id is not None:
        return Player.objects.only("pk").get(pk=player_id)
    account: models.Model = get_user_model()._default_manager.get(pk=account_id)
    return account


def _assistants_with_rows(account_id: Any) -> list[int]:
    """The AI assistants that hold a token, a code, a consent, or a request
    of the Account, in primary key order.

    Call it under the Account ``FOR UPDATE``, so none of them can gain one
    meanwhile."""
    holders: list[tuple[Any, str]] = [
        (get_access_token_model(), "user_id"),
        (get_refresh_token_model(), "user_id"),
        (get_grant_model(), "user_id"),
        (LinkConsent, "account_id"),
        (LinkRequest, "account_id"),
    ]
    first, *rest = (
        model._default_manager.filter(
            **{owner: account_id}, application__is_assistant=True
        )
        .order_by()
        .values_list("application_id", flat=True)
        for model, owner in holders
    )
    return sorted(first.union(*rest))


def end_assistant_access(account_id: int, change: SignInMethodChange) -> None:
    """End every AI assistant's access to the Account (#944, ADR 0191).

    Call it in the transaction of ``change``. Locks the Account before it
    looks, also when there turns out to be no assistant. See the module
    docstring."""
    _lock_account(account_id)
    player_id = _player_id(account_id)
    for application_id in _assistants_with_rows(account_id):
        if not _hold_application(application_id):
            continue
        application = PartnerApplication.objects.get(pk=application_id)
        ended = _end_access(application, account_id)
        if not (ended.credentials or ended.consent or ended.requests):
            continue
        record_event(
            action=AuditAction.OAUTH_LINK_END,
            target=_target(account_id, player_id),
            before={"client_id": application.client_id, "scopes": ended.scopes},
            after={
                "client_id": application.client_id,
                "credentials_ended": ended.credentials,
                "change": change.value,
            },
        )


_PASSWORD_CHANGES = frozenset(
    {
        SignInMethodChange.PASSWORD_CHANGED,
        SignInMethodChange.PASSWORD_SET,
        SignInMethodChange.PASSWORD_RESET,
        SignInMethodChange.PASSWORD_TURNED_OFF,
    }
)
_METHOD_ADDED = frozenset(
    {SignInMethodChange.TOTP_ADDED, SignInMethodChange.PASSKEY_ADDED}
)


def _turned_on_two_factor(account_id: int, change: SignInMethodChange) -> bool:
    """Whether ``change`` added the Account's first two-factor method. The
    method is stored already when the signal comes."""
    return (
        change in _METHOD_ADDED
        and Authenticator.objects.filter(
            user_id=account_id, type__in=MFA_METHOD_TYPES
        ).count()
        <= 1
    )


def end_access_on_sign_in_change(
    sender: object, *, account_id: int, change: SignInMethodChange, **kwargs: Any
) -> None:
    """``sign_in_method_changed`` receiver. It raises on an error, so the
    change and the ending commit together or not at all."""
    if change in _PASSWORD_CHANGES or _turned_on_two_factor(account_id, change):
        end_assistant_access(account_id, change)
