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

- ``linked_apps`` lists them for one Account, oldest first: the
  ``client_id``, the name, the owning Organizer (or none, a platform),
  the scopes (the union of the consent's and those of the live tokens
  and the unexpired codes, #611), when it was linked (the consent's
  ``first_granted_at``; without a consent, the player's own link's
  ``created_at``; without either, the earliest ``created`` of every
  access token, refresh token, revoked ones included, and code the
  Account holds from it, so a rotation never moves it, and the refresh
  tokens a removal revoked and kept never date a link made again with a
  new consent), and when it was
  last used (the newest ``created`` of the access and refresh token
  rows the Account holds from it, ended ones included, except the
  revoked refresh tokens made before the linked date, which an earlier
  removal kept; none, null). An app whose last row another request
  deletes while the list reads is no longer linked and is left out.
  Never another Account's, never a row id, never a platform player ID.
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
  An unknown or malformed ``client_id``, an application not linked to
  the Account, and an inactive Account are all ``LinkedAppNotFound``,
  and nothing is written.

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
"""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from django.contrib.auth import get_user_model
from django.db import connection, models, transaction
from django.db.models import F, Max, Min, Q
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.partners.approval import revoke_account_tokens
from apps.partners.models import LinkConsent, LinkRequest, PartnerApplication
from apps.partners.player_tokens import live_player_tokens
from apps.partners.registration import is_client_id
from apps.platform_links.services import player_link_dates, remove_player_link
from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

__all__ = [
    "LinkedApp",
    "LinkedAppNotFound",
    "linked_app_scopes",
    "linked_apps",
    # Exported so a test can delete a row between the list's reads.
    "player_link_dates",
    "revoke_linked_app",
]


class LinkedAppNotFound(Exception):
    """No app with this ``client_id`` is linked to the Account. Fixed
    text; the API answers it with its one 404."""


@dataclass(frozen=True)
class LinkedApp:
    """One app linked to the Account, as the connected apps page shows it."""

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
    assistant's consent. Empty when nothing links them, and for the Player's own ``oauth_linked`` link, which holds no
    scope.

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


def _is_linked(
    account_id: Any, application_id: Any, player_id: int | None, now: datetime
) -> bool:
    return (
        _platform_consents(account_id).filter(application_id=application_id).exists()
        or live_player_tokens(account_id, now)
        .filter(application_id=application_id)
        .exists()
        or _live_codes(account_id, now).filter(application_id=application_id).exists()
        or (player_id is not None and application_id in player_link_dates(player_id))
    )


def revoke_linked_app(account: "_User", client_id: str) -> None:
    """Remove the app with ``client_id`` from ``account``'s linked apps.
    Raises ``LinkedAppNotFound`` and writes nothing for an unknown or
    malformed ``client_id``, an app not linked to the Account, or an
    inactive Account. See the module docstring."""
    if not is_client_id(client_id):
        raise LinkedAppNotFound
    with transaction.atomic():
        if not _lock_account(account.pk):
            raise LinkedAppNotFound
        application = PartnerApplication.objects.filter(client_id=client_id).first()
        if application is None or not _hold_application(application.pk):
            raise LinkedAppNotFound
        player_id = _player_id(account.pk)
        if not _is_linked(account.pk, application.pk, player_id, timezone.now()):
            raise LinkedAppNotFound
        consent = (
            LinkConsent.objects.filter(
                account_id=account.pk, application_id=application.pk
            )
            .only("scope")
            .first()
        )
        scopes = sorted(set(consent.scope.split())) if consent is not None else []
        ended = revoke_account_tokens(application, account.pk)
        LinkConsent.objects.filter(
            account_id=account.pk, application_id=application.pk
        ).delete()
        LinkRequest.objects.filter(
            account_id=account.pk, application_id=application.pk
        ).delete()
        remove_player_link(application, account)
        target: models.Model = (
            Player.objects.only("pk").get(pk=player_id)
            if player_id is not None
            else account
        )
        record_event(
            action=AuditAction.OAUTH_LINK_REVOKE,
            target=target,
            actor=account,
            before={"client_id": application.client_id, "scopes": scopes},
            after={"client_id": application.client_id, "credentials_ended": ended},
        )
