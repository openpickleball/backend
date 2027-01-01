"""Account deletion: remove an Account's personal data (#116, ADR 0048).

``delete_account()`` runs in one transaction and removes everything ADR
0009's Retention section does not keep:

- the Account's sessions (each ``UserSession`` row and the Django session
  it names, the app client's token session included), allauth's
  ``EmailAddress`` rows, MFA authenticators, its provider accounts
  (``SocialAccount``, #176), accepted agreement rows,
  its stored signup details (``SignupHold``, #476), OAuth tokens and
  grants issued to it, its pending Log in with OPEN requests
  (``LinkRequest``, #75) and remembered consents (``LinkConsent``, #76),
  the security contact address and purpose of each Partner Application
  it owns (#29; the applications stay), its data export (ADR 0051), its
  in-app notifications and push subscriptions (ADR 0075), its match
  notices waiting for a digest email (``NoticeDigestEntry``, #37), the
  Organizer Reports and Club Reports (#888) it filed (an open one is closed first, with
  an Audit Event), the Organizer and Club Invites addressed to its addresses or
  sent by it (#229, #230), queued emails to its addresses, and the admin
  log entries tied to it;
- its Organizer memberships and Club Roles, through ``apps.audit.access``
  so each removal records an Audit Event. An Organizer whose only member
  is this Account is treated as that person: its name becomes
  ``REMOVED_ORGANIZER_NAME``, with an ``organizer.name_remove`` event,
  and the free text of its verification requests (the old statement,
  the website, the event links, the platform name, the note, the listing
  check results, and the notes of their Moderator Questions) is
  blanked. An Organizer it leaves with no admin member (the only-member
  case included) leaves the public Organizer listing (``listed``
  cleared, with an ``organizer.change`` event, #539). The approved
  Partner Applications it registered for an Organizer it was an admin of
  are suspended with the membership (ADR 0185);
- its Player's Club memberships (#884, ADR 0173), with no event of their
  own;
- its Player's platform player ID links (#82, ``delete_links_for_player``),
  with no event of their own;
- its Player's stored rating percentiles (#57, ADR 0109,
  ``delete_percentiles_for_player``), with no event of their own;
- its Player's Rating Notice (#58, ADR 0145), which marks the rating
  changes the daily email has not told them about, with no event;
- its Player's webhook rating events, sent or not, with the record of
  each try (#85, #86, ADR 0135, ADR 0136, ``delete_events_for_player``),
  with no Audit Event of their own;
- the Picture Reports it filed (an open one is closed first, with an
  Audit Event), and its Player's profile picture (#169, ADR 0107): every
  open report on it is closed with rule ``player_deleted``, its key and
  version are cleared, and its stored objects are deleted after commit;
- the Club Picture Reports it filed (#885, ADR 0172), an open one closed
  first with an Audit Event. A Club picture it uploaded stays: it is the
  Club's;
- its Player's personal data. A Player that nothing protects (no Match,
  confirmation, or rating points at it) is deleted with its privacy row.
  Any other Player stays in the Ledger with its OPEN Code: its display
  name becomes ``DELETED_PLAYER_NAME``, its first and last name, birth
  year and month, gender division, city and region, home club, and own
  estimated rating with its time (#862) are cleared (the encrypted ones through their fields), and its privacy
  settings are reset to private, so nothing the player chose is left;
- the Account itself. It is hard-deleted when nothing protects it and it
  owns no Partner Application. Otherwise (it has acted, its Player stays,
  it submitted or vouched for a Match, it verified an Organizer, it owns
  an application, and so on) it stays as a deactivated row with its
  identifying fields cleared: a placeholder email no one can sign up
  with, an unusable password, no staff flags, groups, or permissions, and
  no last login. The placeholder frees the address, so the same person
  can sign up again, which is how a player fixes a birth year and month
  or a gender division entered wrong (ADR 0023).

The Ledger never changes: Matches, their participants, confirmations,
vouches, flags, Submission Batches, and Ratings stay as they are, so a
replay gives every player the same ratings as before. Audit Events stay
(append-only, ADR 0007).

Every Audit Event the deletion records has no actor when the actor is
the deleted Account itself: an event naming a hard-deleted Account fails
the delete at commit (``AuditEvent.actor_user`` uses ``PROTECT``). The
one ``account.delete`` event per deletion targets the Account and says,
in ``after``, whether the Account and the Player were kept. It holds no
identifying value. A moderator's removal of a player under 13 (#190,
ADR 0059) runs the same steps and records ``player.underage_remove``
in its place, naming the cleared Player fields too.

Lock order: the Account row (``FOR UPDATE``, as ``create_player`` takes
it, and before ``report_organizer`` can take it ``FOR KEY SHARE``), then
the Player row (``FOR UPDATE``, so ``record_match`` and ``edit_match``,
which take the acting Account and then the Players ``FOR KEY SHARE``,
wait and then see the Account inactive, as does ``confirm_match`` of an
application's trial match, which takes the acting Account the same way,
#559), then every Organizer of its memberships and of its reports by id
(``FOR UPDATE``, as ``unverify_organizer`` and ``apps.audit.access``
take an Organizer before its report or membership rows), then the
Account's Club Roles and every Organizer Invite and then Club Invite the
deletion writes, each by id (ADR 0186; never their Club), then the
membership rows, each followed by the Account's Partner Applications that
its Organizer owns when it was an admin there (by id, ADR 0185), then the
report rows (Club Reports and then Club Picture Reports
last, never their Club, #888, #885),
then the Account's Partner Applications by
id (``FOR UPDATE``). The Player's rating percentiles are deleted under
the Player lock, locked by row id first. The percentile refresh (#57)
takes each Player whose rows it writes ``FOR KEY SHARE`` before any
write, so it never writes this Player's rows while deletion holds the
Player. Its deletes take no Player lock and may hold this Player's rows
while deletion waits on them; that is safe because both lock percentile
rows in row id order and neither then needs the other's Player lock.
The Player's Rating Notice (#58) is deleted under the Player lock: a
rating change takes the Player before the notice, and the daily sender
takes the Account before the notice and no Player lock after it.
The Player's Club memberships (#884) are deleted under the Player lock too,
never their Club: a join, a leave, and a Club's delete all take the Player
before a membership row.
The Player's webhook events (#85) are deleted under the Player lock too,
locked by row id first: a rating change takes the Player before it writes
one. The record of each try to send one (#86) goes with it, and is only
written under the event's lock. A webhook task and an endpoint's delete
may hold some of these rows while deletion waits on them. The task holds
one event, which it locks last, and then waits for no lock, an endpoint's
delete locks them in row id order too, and the sweep skips a locked row.
"""

import secrets
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from allauth.usersessions.models import UserSession
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import models, router, transaction
from django.db.models import Q
from django.db.models.deletion import Collector, ProtectedError, RestrictedError
from django.db.models.functions import Lower
from oauth2_provider.models import (
    get_access_token_model,
    get_application_model,
    get_device_grant_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
)

from apps.accounts.deleted import DELETED_EMAIL_DOMAIN as DELETED_EMAIL_DOMAIN
from apps.accounts.deleted import DELETED_EMAIL_PREFIX as DELETED_EMAIL_PREFIX
from apps.accounts.deleted import DELETED_PLAYER_NAME as DELETED_PLAYER_NAME
from apps.accounts.deleted import is_deleted_email as is_deleted_email
from apps.accounts.models import AgreementAcceptance, NewDeviceNotice
from apps.audit.access import (
    delete_access_row,
    record_cascaded_removals,
)
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.club_picture_reports import delete_reporter_club_picture_reports
from apps.clubs.club_reports import delete_reporter_club_reports
from apps.clubs.models import (
    REMOVED_ORGANIZER_NAME,
    ClubInvite,
    ClubPictureReport,
    ClubReport,
    ClubRole,
    MemberRole,
    Organizer,
    OrganizerInvite,
    OrganizerMember,
    OrganizerReport,
)
from apps.clubs.reports import delete_reporter_reports
from apps.clubs.verification_requests import blank_free_text
from apps.emails.models import QueuedEmail
from apps.exports.services import delete_exports_for
from apps.matches.models import NoticeDigestEntry
from apps.notifications.services import (
    delete_for_account as delete_notifications_for,
)
from apps.partners.models import LinkConsent, LinkRequest
from apps.platform_links.services import delete_links_for_player
from apps.players.memberships import delete_memberships_of
from apps.players.models import (
    DEPRECATED_PRIVACY_SETTINGS,
    NameFormat,
    Player,
    PlayerPrivacy,
    SignupHold,
    Visibility,
)
from apps.players.picture_reports import RULE_PLAYER_DELETED
from apps.players.picture_reports import (
    delete_reporter_reports as delete_picture_reporter_reports,
)
from apps.players.picture_reports import (
    lock_for_deletion as lock_picture_reports,
)
from apps.players.pictures import clear_for_removal as clear_picture_for_removal
from apps.players.pictures import close_open_reports as close_open_picture_reports
from apps.ratings.cache import invalidate_on_commit, player_scope
from apps.ratings.models import RatingNotice
from apps.ratings.percentiles import delete_percentiles_for_player
from apps.webhooks.outbox import delete_events_for_player

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

# The Player fields Account deletion clears on a kept Player, and the
# value each takes. Display name is required, so it takes a placeholder.
_CLEARED_PLAYER_FIELDS: dict[str, Any] = {
    "display_name": DELETED_PLAYER_NAME,
    # NULL, as for a Player stored before the names (ADR 0062).
    "first_name": None,
    "last_name": None,
    "birth_year": None,
    "birth_month": None,
    "gender_division": "",
    "city": "",
    "region": "",
    # The player's own estimate, given at sign-up (issue #862).
    "estimated_rating": None,
    "estimated_rating_given_at": None,
    # The player's own choice (issue #157), like the city and region.
    "home_club": None,
    # Back to the default (issue #303), so the kept row holds no choice.
    "recorded_match_emails": True,
    # The same, for the rating change email (issue #58).
    "rating_change_emails": True,
}
_CLEARED_ACCOUNT_FIELDS = (
    "email",
    "password",
    "is_active",
    "is_staff",
    "is_superuser",
    "last_login",
)


class AccountAlreadyDeleted(ValueError):
    """The stored Account is gone, or inactive with a placeholder email:
    a deletion already ran, so there is nothing to delete."""

    def __init__(self) -> None:
        super().__init__("The account is already deleted.")


@dataclass(frozen=True)
class AccountDeletion:
    """What ``delete_account`` did: whether each row was kept."""

    account_kept: bool
    player_kept: bool | None


def deleted_email() -> str:
    """A fresh placeholder email for a kept Account."""
    return f"{DELETED_EMAIL_PREFIX}{secrets.token_hex(16)}@{DELETED_EMAIL_DOMAIN}"


# The actions a deletion's own Audit Event may record: Account deletion,
# or a moderator's removal of a player under 13 (#190, ADR 0059).
_DELETION_ACTIONS = frozenset(
    {AuditAction.ACCOUNT_DELETE, AuditAction.PLAYER_UNDERAGE_REMOVE}
)
# The Player fields a removal clears or deletes, as its event names them.
CLEARED_PLAYER_FIELD_NAMES = tuple(sorted(_CLEARED_PLAYER_FIELDS))


def delete_account(
    account: "_User",
    *,
    actor: "_User | AnonymousUser | None",
    action: AuditAction = AuditAction.ACCOUNT_DELETE,
) -> AccountDeletion:
    """Delete ``account``'s personal data, as the module docstring says.

    ``actor`` is who asked: the Account itself for self-service deletion.
    Raises ``AccountAlreadyDeleted`` when the stored Account is gone, or
    inactive with a placeholder email, and changes nothing then. An
    Account staff deactivated, with its data still on it, is deleted as
    any other. Call it in a transaction of its own, one Account per
    transaction (the admin's delete wraps it with its ``admin.delete``
    event, and ``remove_underage_player`` with its checks): its locks last
    until the outermost transaction ends.

    ``action`` is the action of the one event that records the deletion:
    ``account.delete``, or ``player.underage_remove`` for a moderator's
    removal of a player under 13 (ADR 0059), whose ``after`` also names
    the cleared Player fields when the Account had a Player. Any other value raises ``ValueError``
    before anything is written.
    """
    if action not in _DELETION_ACTIONS:
        raise ValueError("A deletion records only a deletion action.")
    user_model = get_user_model()
    event_actor = None if actor is None or actor.pk == account.pk else actor
    with transaction.atomic():
        locked = user_model.objects.select_for_update().filter(pk=account.pk).first()
        if locked is None or (not locked.is_active and is_deleted_email(locked.email)):
            raise AccountAlreadyDeleted
        player = Player.objects.select_for_update().filter(account_id=locked.pk).first()
        _lock_organizers(locked)
        log_targets = _log_targets(locked, player)
        addresses = _addresses(locked)
        _lock_invites(locked, addresses)

        _end_sessions(locked)
        _remove_memberships(locked, actor=event_actor)
        delete_reporter_reports(locked, actor=event_actor)
        delete_reporter_club_reports(locked, actor=event_actor)
        delete_reporter_club_picture_reports(locked, actor=event_actor)
        # The Picture Reports it filed and the ones on its Player (#169,
        # ADR 0107), after the Player lock, all in one query ordered by
        # row id, so two deletions never wait on each other's rows.
        lock_picture_reports(locked, player)
        delete_picture_reporter_reports(locked, actor=event_actor)
        for role in ClubRole.objects.filter(account_id=locked.pk).order_by("pk"):
            delete_access_row(role, actor=event_actor)
        EmailAddress.objects.filter(user_id=locked.pk).delete()
        Authenticator.objects.filter(user_id=locked.pk).delete()
        # Its provider accounts (#176, ADR 0151), on the kept-Account path
        # too, so a kept Account never signs in through a provider again.
        SocialAccount.objects.filter(user_id=locked.pk).delete()
        AgreementAcceptance.objects.filter(account_id=locked.pk).delete()
        # Its new sign-in emails' state (ADR 0047). What tells a sign-in
        # holds the Account before this row too.
        NewDeviceNotice.objects.filter(account_id=locked.pk).delete()
        # The details kept from signup until the Player exists (#476,
        # ADR 0094), on the kept-Account path too.
        SignupHold.objects.filter(account_id=locked.pk).delete()
        _delete_oauth_rows(locked)
        _clear_application_contacts(locked)
        # A build holds the Account FOR KEY SHARE, so it committed before
        # the Account lock above; its email is deleted with the rest.
        delete_exports_for(locked.pk)
        delete_notifications_for(locked.pk)
        # Match notices waiting for the Account's digest email (#37, ADR
        # 0127), on the kept-Account path too.
        NoticeDigestEntry.objects.filter(account_id=locked.pk).delete()
        _delete_invites(locked, addresses)
        _delete_queued_emails(addresses)
        _delete_log_entries(locked, log_targets)

        player_kept: bool | None = None
        picture_fields: list[str] = []
        if player is not None:
            # Cached reads about the player (ADR 0108), once this commits.
            invalidate_on_commit(player_scope(player.public_code))
            # Platform player IDs are identifying (ADR 0009, #82). Under
            # the Player lock, so no link lands on the Player meanwhile.
            delete_links_for_player(player.pk)
            # Which Clubs the player is in (#884, ADR 0173), under the Player
            # lock a join takes, so none lands on the Player meanwhile.
            delete_memberships_of(player.pk)
            # Rating percentiles (#57, ADR 0109), under the Player lock: a
            # refresh that would write this Player's rows waits for it in
            # its own Player lock, before any write, and its final delete
            # then drops what it wrote.
            delete_percentiles_for_player(player.pk)
            # What the daily rating change email has not said yet (#58, ADR
            # 0145), under the Player lock a rating change takes first.
            RatingNotice.objects.filter(player_id=player.pk).delete()
            # Rating events, sent or not, and their tries (#85, #86, ADR
            # 0135, ADR 0136), under the Player lock a rating change takes
            # first, so none is written after this.
            delete_events_for_player(player.pk)
            # The profile picture (#169, ADR 0107): open reports on it
            # close, with no actor so no export shows them, and its
            # objects are deleted after commit.
            close_open_picture_reports(player, actor=None, rule=RULE_PLAYER_DELETED)
            picture_fields = clear_picture_for_removal(player)
            player_kept = not _deletable(player)
            if player_kept:
                _clear_player(player)
            else:
                player.delete()

        # An application is the Organizer's: keep the Account it points
        # at, cleared, rather than cascade it away (decision 4 on #116).
        owns_application = (
            get_application_model()._default_manager.filter(user_id=locked.pk).exists()
        )
        account_kept = owns_application or not _deletable(locked)
        after: dict[str, Any] = {
            "account_kept": account_kept,
            "player_kept": player_kept,
        }
        if action == AuditAction.PLAYER_UNDERAGE_REMOVE and player is not None:
            # The field names only, never a value (ADR 0009), and only
            # when there was a Player to clear.
            after["fields"] = [*CLEARED_PLAYER_FIELD_NAMES, *picture_fields]
        record_event(action=action, target=locked, actor=event_actor, after=after)
        if account_kept:
            _clear_account(locked)
        else:
            record_cascaded_removals([locked], actor=event_actor)
            locked.delete()
    return AccountDeletion(account_kept=account_kept, player_kept=player_kept)


# Only a deletion writes a placeholder address (#344): sign-up, an added
# address, and the Account admin refuse one with this fixed text.
PLACEHOLDER_EMAIL_MESSAGE = (
    "This address is kept for deleted Accounts. Enter another address."
)


def _lock_organizers(account: "_User") -> None:
    """Lock every Organizer of the Account's memberships and reports, by id."""
    ids = set(
        OrganizerMember.objects.filter(account_id=account.pk).values_list(
            "organizer_id", flat=True
        )
    ) | set(
        OrganizerReport.objects.filter(reporter_id=account.pk).values_list(
            "organizer_id", flat=True
        )
    )
    list(
        Organizer.objects.select_for_update()
        .filter(pk__in=ids)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _lock_invites(account: "_User", addresses: set[str]) -> None:
    """Lock the Account's Club Roles and then every invite the deletion
    writes, each kind by id: those it sent, those to one of ``addresses``,
    and those to an Organizer or a Club it is removed from (ADR 0186)."""
    roles = ClubRole.objects.filter(account_id=account.pk)
    list(roles.select_for_update(of=("self",)).order_by("pk").values_list("pk"))
    owned = Q(email__in=sorted(addresses)) | Q(invited_by_id=account.pk)
    organizers = OrganizerMember.objects.filter(account_id=account.pk)
    for invites in (
        OrganizerInvite.objects.filter(
            owned | Q(organizer_id__in=organizers.values("organizer_id"))
        ),
        ClubInvite.objects.filter(owned | Q(club_id__in=roles.values("club_id"))),
    ):
        list(invites.select_for_update(of=("self",)).order_by("pk").values_list("pk"))


def _deletable(obj: models.Model) -> bool:
    """Whether deleting ``obj`` would pass Django's protected links."""
    collector = Collector(using=router.db_for_write(type(obj)), origin=obj)
    try:
        collector.collect([obj])
    except (ProtectedError, RestrictedError):
        return False
    return True


def _addresses(account: "_User") -> set[str]:
    """Every address the Account has, lowercased: its login and allauth's."""
    found = {account.email.lower()}
    found.update(
        email.lower()
        for email in EmailAddress.objects.filter(user_id=account.pk).values_list(
            "email", flat=True
        )
    )
    return found


def _end_sessions(account: "_User") -> None:
    """Delete each of the Account's sessions and its ``UserSession`` row.

    A session made before user sessions were installed has no row. It
    cannot be found without reading every session, so it is left to
    fail: the Account is inactive with an unusable password (or gone), so
    Django refuses it on its next use, and the session sweep deletes it
    when it expires (ADR 0047).
    """
    store = import_module(settings.SESSION_ENGINE).SessionStore
    rows = UserSession.objects.filter(user_id=account.pk)
    for key in rows.values_list("session_key", flat=True):
        store().delete(key)
    rows.delete()


def _remove_memberships(
    account: "_User", *, actor: "_User | AnonymousUser | None"
) -> None:
    """Remove each Organizer membership, naming no one afterwards.

    An Organizer whose only member is this Account is that person (the
    maintainer's decision on #116): its name is replaced first. An
    Organizer left with no admin member, the only-member case included,
    leaves the public listing (#539, the owner's decision of 2026-12-10):
    no admin remains who consents to it.
    """
    memberships = OrganizerMember.objects.filter(account_id=account.pk).order_by(
        "organizer_id", "pk"
    )
    for membership in memberships:
        organizer = Organizer.objects.select_for_update().get(
            pk=membership.organizer_id
        )
        alone = (
            not OrganizerMember.objects.filter(organizer_id=organizer.pk)
            .exclude(account_id=account.pk)
            .exists()
        )
        if alone:
            # The request free text may name the person, like the name.
            blank_free_text(organizer.pk)
        if alone and organizer.name != REMOVED_ORGANIZER_NAME:
            organizer.name = REMOVED_ORGANIZER_NAME
            organizer.save(update_fields=["name"])
            # The field's name only, never its value (ADR 0009).
            record_event(
                action=AuditAction.ORGANIZER_NAME_REMOVE,
                target=organizer,
                actor=actor,
                after={"fields": ["name"]},
            )
        last_admin = (
            not OrganizerMember.objects.filter(
                organizer_id=organizer.pk, role=MemberRole.ADMIN
            )
            .exclude(account_id=account.pk)
            .exists()
        )
        if last_admin and organizer.listed:
            organizer.listed = False
            organizer.save(update_fields=["listed"])
            record_event(
                action=AuditAction.ORGANIZER_CHANGE,
                target=organizer,
                actor=actor,
                before={"listed": True},
                after={"listed": False},
            )
        delete_access_row(membership, actor=actor)


def _delete_oauth_rows(account: "_User") -> None:
    """Delete the OAuth tokens and grants issued to the Account, device
    grants included, its pending Log in with OPEN requests (#75), and its
    remembered Link Consents (#76)."""
    LinkRequest.objects.filter(account_id=account.pk).delete()
    LinkConsent.objects.filter(account_id=account.pk).delete()
    for model in (
        get_refresh_token_model(),
        get_access_token_model(),
        get_id_token_model(),
        get_grant_model(),
        get_device_grant_model(),
    ):
        model.objects.filter(user_id=account.pk).delete()


def _clear_application_contacts(account: "_User") -> None:
    """Clear the security contact address and the purpose (personal data,
    #29) of every Partner Application the Account owns, and close its open
    production access request (#430: the owner can no longer ask). Clear
    the name too of one that was never approved (#430, the owner's
    decision of 2026-12-01); an approved one keeps it. The applications
    stay (decision 4 on #116). Each row is locked ``FOR UPDATE`` by id,
    after the Account, as the approval service locks an application."""
    model: Any = get_application_model()
    fields = ["security_contact_email", "purpose", "production_requested_at"]
    for application in (
        model._default_manager.select_for_update()
        .filter(user_id=account.pk)
        .only("pk", "name", "approved_at", "is_sandbox", *fields)
        .order_by("pk")
    ):
        application.security_contact_email = ""
        application.purpose = ""
        application.production_requested_at = None
        written = list(fields)
        # "Ever approved" must survive a revocation, which clears
        # approved_at. For an application created since #29, only a
        # completed approval sets is_sandbox to False (a new row must
        # start in the sandbox, a full save leaves it out, and the admin
        # shows it read-only), and nothing sets it back, so either marker
        # means it was approved. Known limit: a row from before #29, when
        # is_sandbox was an editable admin checkbox, can be wrong both
        # ways (approved and still in the sandbox, or never approved and
        # out of it).
        if application.approved_at is None and application.is_sandbox:
            application.name = ""
            written.append("name")
        application.save(update_fields=written)


def _delete_invites(account: "_User", addresses: set[str]) -> None:
    """Delete the Organizer and Club Invites (#229, #230) to any of
    ``addresses`` and those the Account sent.

    An invite's address is stored normalized, as an Account email is.
    """
    owned = Q(email__in=sorted(addresses)) | Q(invited_by_id=account.pk)
    OrganizerInvite.objects.filter(owned).delete()
    ClubInvite.objects.filter(owned).delete()


def _delete_queued_emails(addresses: set[str]) -> None:
    """Delete queued emails to any of ``addresses`` (they have no link)."""
    QueuedEmail.objects.alias(to_lower=Lower("to")).filter(
        to_lower__in=sorted(addresses)
    ).delete()


def _log_targets(
    account: "_User", player: Player | None
) -> list[tuple[type[models.Model], list[Any]]]:
    """The records that belong to the Account, for its admin log entries."""
    targets: list[tuple[type[models.Model], list[Any]]] = [
        (get_user_model(), [account.pk]),
        (EmailAddress, _pks(EmailAddress.objects.filter(user_id=account.pk))),
        (Authenticator, _pks(Authenticator.objects.filter(user_id=account.pk))),
        (UserSession, _pks(UserSession.objects.filter(user_id=account.pk))),
        (
            AgreementAcceptance,
            _pks(AgreementAcceptance.objects.filter(account_id=account.pk)),
        ),
        (OrganizerMember, _pks(OrganizerMember.objects.filter(account_id=account.pk))),
        (ClubRole, _pks(ClubRole.objects.filter(account_id=account.pk))),
        (
            OrganizerReport,
            _pks(OrganizerReport.objects.filter(reporter_id=account.pk)),
        ),
        (ClubReport, _pks(ClubReport.objects.filter(reporter_id=account.pk))),
        (
            ClubPictureReport,
            _pks(ClubPictureReport.objects.filter(reporter_id=account.pk)),
        ),
    ]
    if player is not None:
        targets.append((Player, [player.pk]))
        targets.append(
            (PlayerPrivacy, _pks(PlayerPrivacy.objects.filter(player=player)))
        )
    return targets


def _pks(rows: models.QuerySet[Any]) -> list[Any]:
    return list(rows.values_list("pk", flat=True))


def _delete_log_entries(
    account: "_User", targets: list[tuple[type[models.Model], list[Any]]]
) -> None:
    """Delete the admin log entries tied to the Account (ADR 0009).

    Its own entries, and every entry for a record that belongs to it:
    ``User.__str__`` is the email, so an entry for the Account holds it.
    """
    tied = Q(user_id=account.pk)
    for model, pks in targets:
        if pks:
            tied |= Q(
                content_type=ContentType.objects.get_for_model(model),
                object_id__in=[str(pk) for pk in pks],
            )
    LogEntry.objects.filter(tied).delete()


def _clear_player(player: Player) -> None:
    """Clear a kept Player's personal data and reset its privacy."""
    for name, value in _CLEARED_PLAYER_FIELDS.items():
        setattr(player, name, value)
    player.save(update_fields=list(_CLEARED_PLAYER_FIELDS))
    # The deprecated columns too (ADR 0097), as before they left SETTINGS.
    private = (*PlayerPrivacy.SETTINGS, *DEPRECATED_PRIVACY_SETTINGS)
    PlayerPrivacy.objects.filter(player=player).update(
        **dict.fromkeys(private, Visibility.PRIVATE),
        name_format=NameFormat.FIRST_LAST_INITIAL,
    )


def _clear_account(account: "_User") -> None:
    """Clear a kept Account's identifying fields and deactivate it."""
    account.email = deleted_email()
    account.set_unusable_password()
    account.is_active = False
    account.is_staff = False
    account.is_superuser = False
    account.last_login = None
    account.save(update_fields=list(_CLEARED_ACCOUNT_FIELDS))
    account.groups.clear()
    account.user_permissions.clear()
