"""New device detection and the new sign-in email (#100, ADR 0047).

When a login completes (``AccountAdapter.login``, after every login
stage, MFA included), OPEN reads the device marker the client sent: the
browser client's ``SIGN_IN_DEVICE_COOKIE_NAME`` cookie, or the app
client's ``X-Device-Token`` request header. The marker is a list of at
most ``SIGN_IN_DEVICE_MAX_TAGS`` tags, newest first, signed by the server
(``django.core.signing``, refused after ``SIGN_IN_DEVICE_COOKIE_DAYS``).
A tag is a keyed hash of an Account's primary key (``account_tag``):
never an email address or a row id. Nothing is stored on the server, and
no user agent, IP address, or session row is read.

When the Account had signed in before (``last_login`` was set before this
login) and the marker does not hold its tag, the sign-in is told from a
``transaction.on_commit`` callback, so nothing is sent in the request and
a rolled back login queues nothing. An Account's first sign-in sends
nothing.

An Account gets at most one new sign-in email an hour
(``NOTICE_INTERVAL``), except when its login address changes (below). Its
``NewDeviceNotice`` row keeps the time. The first is queued at once. The ones in the next hour wait in the row, and one email
tells them all once the hour is over: ``send_waiting_notices``, every 10
minutes, or the next such sign-in. What waits is in the database, so a
stopped worker or cache, or an email that cannot be queued, only delays
it. No login is ever refused.

What waits belongs to the login address the sign-ins were made with. When
that address changes, ``tell_old_address`` queues it to the old one in the
change's transaction and empties the row. A sign-in whose callback runs
after such a change gets its own email to the address it was made with, which
is not tried again if it cannot be queued, and the row stays as it is.
Neither waits for the hour. The task writes only to a login address the Account
has verified (ADR 0182).

Either way the marker is written back with this Account's tag first: as
the cookie (HttpOnly, SameSite Lax, Secure and ``__Host-`` with DEBUG
off) for the browser client, or in the ``X-Device-Token`` response header
for the app client, which sends it back with its next login's requests.

The email names the time, in UTC to the minute, and the client type (for
several sign-ins, how many and the time of the first), and links to the
web app's session list. It holds no IP address, user agent, location,
request host, or recipient address.
"""

import logging
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final, Literal

from allauth.account.models import EmailAddress
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.db.models.functions import Lower
from django.http import HttpRequest, HttpResponseBase
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.accounts.deleted import is_deleted_email
from apps.accounts.locks import hold_active_account
from apps.accounts.models import NewDeviceNotice
from apps.emails.rendering import render_email, utc_minute
from apps.emails.services import queue_email

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)

Client = Literal["browser", "app"]

NEW_SIGN_IN = "accounts/email/new_sign_in"
DEVICE_TOKEN_HEADER = "X-Device-Token"  # noqa: S105 - a header name
# At most one new sign-in email an Account in this time.
NOTICE_INTERVAL: Final = timedelta(hours=1)
# How long a row with nothing waiting is kept after its last email.
NOTICE_KEPT: Final = timedelta(days=1)
_TAG_LENGTH = 32
_TAG_SALT = "apps.accounts.devices.account_tag"
_MARKER_SALT = "apps.accounts.devices.marker"
# Where a completed login leaves the marker for the response.
_MARKER_ATTRIBUTE = "open_device_marker"
_CLIENT_NAMES: dict[str, str] = {"browser": "a web browser", "app": "the OPEN app"}


def account_tag(account: "_User") -> str:
    """The marker's tag for ``account``: a keyed hash of its primary key."""
    digest: str = salted_hmac(
        _TAG_SALT, str(account.pk), algorithm="sha256"
    ).hexdigest()
    return digest[:_TAG_LENGTH]


def read_tags(value: str | None) -> list[str]:
    """The tags in a marker, or none when it is missing, changed, or old."""
    if not value:
        return []
    try:
        tags = signing.loads(
            value,
            salt=_MARKER_SALT,
            max_age=settings.SIGN_IN_DEVICE_COOKIE_DAYS * 86400,
        )
    except signing.BadSignature:
        return []
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        return []
    return tags[: settings.SIGN_IN_DEVICE_MAX_TAGS]


def _marker(tags: list[str]) -> str:
    return signing.dumps(tags[: settings.SIGN_IN_DEVICE_MAX_TAGS], salt=_MARKER_SALT)


def _client(request: HttpRequest) -> Client:
    headless = getattr(getattr(request, "allauth", None), "headless", None)
    client = getattr(getattr(headless, "client", None), "value", None)
    return "app" if client == "app" else "browser"


def _sent_marker(request: HttpRequest, client: Client) -> str | None:
    if client == "app":
        return request.headers.get(DEVICE_TOKEN_HEADER)
    return request.COOKIES.get(settings.SIGN_IN_DEVICE_COOKIE_NAME)


def note_sign_in(
    request: HttpRequest, account: "_User", signed_in_before: bool
) -> None:
    """At a completed login: alert a new device, then mark this one.

    ``signed_in_before`` is whether the Account's ``last_login`` was set
    before this login.
    """
    client = _client(request)
    tags = read_tags(_sent_marker(request, client))
    tag = account_tag(account)
    if signed_in_before and tag not in tags:
        transaction.on_commit(
            partial(
                send_sign_in_alert,
                account.pk,
                client,
                timezone.now().isoformat(),
                address=account.email,
            )
        )
    marked = [tag, *(other for other in tags if other != tag)]
    setattr(request, _MARKER_ATTRIBUTE, (client, _marker(marked)))


def write_marker(request: HttpRequest, response: HttpResponseBase) -> None:
    """Put the marker a completed login left on ``request`` on ``response``."""
    marker: tuple[Client, str] | None = getattr(request, _MARKER_ATTRIBUTE, None)
    if marker is None:
        return
    client, value = marker
    if client == "app":
        response[DEVICE_TOKEN_HEADER] = value
        return
    response.set_cookie(
        settings.SIGN_IN_DEVICE_COOKIE_NAME,
        value,
        max_age=settings.SIGN_IN_DEVICE_COOKIE_DAYS * 86400,
        path="/",
        secure=settings.SIGN_IN_DEVICE_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )


def render_sign_in_alert(
    account: "_User",
    *,
    client: str,
    at: datetime,
    count: int = 1,
    address: str | None = None,
) -> EmailMultiAlternatives:
    """The new sign-in email to ``account``'s login address, or to
    ``address``, for one sign-in, or for ``count`` of them with the first at
    ``at``."""
    return render_email(
        NEW_SIGN_IN,
        address or str(account.email),
        {
            "client": _CLIENT_NAMES[client],
            "count": count,
            "signed_in_at": utc_minute(at),
            "sessions_url": f"{settings.FRONTEND_URL}/account/sessions",
        },
    )


def send_sign_in_alert(
    account_pk: int, client: Client, at: str, *, address: str | None = None
) -> None:
    """Tell a sign-in from a new device (an on_commit callback of the login).

    Counts the sign-in, then queues the email now, with any sign-ins that
    waited, or leaves it waiting when an email went out within
    ``NOTICE_INTERVAL``. An email that cannot be queued leaves it waiting
    too, for the task's next run.

    ``address`` is the login address the sign-in was made with. When the
    Account has another one by now (more than a change of case), this
    sign-in alone is told to ``address``, at once, and the row stays as it
    is; if that email cannot be queued, it is not tried again, since the row
    belongs to the new address.

    It reads the Account again and does nothing for an inactive or deleted
    one. A failure is logged with the error class only and never fails the
    login, which has already committed.
    """
    try:
        with transaction.atomic():
            if not hold_active_account(account_pk):
                return
            notice = _locked_notice(account_pk)
            # A change of address waits for the hold on the Account, so the
            # address read here stays the login address until this commits.
            account = get_user_model()._default_manager.get(pk=account_pk)
            if is_deleted_email(account.email):
                return
            if address and address.lower() != account.email.lower():
                message = render_sign_in_alert(
                    account,
                    client=client,
                    at=datetime.fromisoformat(at),
                    address=address,
                )
                queue_email(message, template=NEW_SIGN_IN)
                return
            if not notice.waiting:
                notice.first_waiting_at = datetime.fromisoformat(at)
                notice.first_waiting_client = client
            notice.waiting += 1
            notice.save()
            now = timezone.now()
            if (
                notice.last_sent_at is None
                or notice.last_sent_at <= now - NOTICE_INTERVAL
            ):
                _try_to_send(notice, now)
    except Exception as error:
        logger.error("Could not queue a new sign-in email (%s).", type(error).__name__)


def _locked_notice(account_pk: int) -> NewDeviceNotice:
    """The Account's row, made when there is none, and locked either way:
    the upsert locks a row that is there, so the cleanup cannot delete it
    in between."""
    NewDeviceNotice.objects.bulk_create(
        [NewDeviceNotice(account_id=account_pk)],
        update_conflicts=True,
        unique_fields=["account"],
        update_fields=["account"],
    )
    return NewDeviceNotice.objects.select_for_update().get(account_id=account_pk)


def _try_to_send(notice: NewDeviceNotice, now: datetime) -> None:
    """``_send`` in a savepoint: a failure is logged with the error class
    only, and what waits is still in the row."""
    try:
        with transaction.atomic():
            _send(notice, now)
    except Exception as error:
        logger.error("Could not queue a new sign-in email (%s).", type(error).__name__)


def tell_old_address(
    account_pk: int, old_address: str, *, verified: bool, using: str | None = None
) -> None:
    """Queue what waits to the login address the sign-ins were made with,
    and empty the row, when that address changes.

    ``User.save()`` calls it in the change's transaction, once the Account's
    row is written and so locked; the notice's row is locked here, before
    its count is read, so a sign-in being counted is waited for. An
    address that was not ``verified``, and an inactive Account, get no
    email, and nothing waits for the next address. A failure is logged with
    the error class only and never fails the change; what waits then stays,
    for the Account's next verified address.
    """
    try:
        with transaction.atomic(using=using):
            notice = (
                NewDeviceNotice.objects.using(using)
                .select_for_update(of=("self",))
                .select_related("account")
                .filter(account_id=account_pk)
                .first()
            )
            if notice is None or not notice.waiting:
                return
            if verified and notice.account.is_active:
                _send(notice, timezone.now(), address=old_address)
            else:
                _empty(notice)
    except Exception as error:
        logger.error("Could not queue a new sign-in email (%s).", type(error).__name__)


def _send(
    notice: NewDeviceNotice, now: datetime, *, address: str | None = None
) -> None:
    """Queue one email for everything that waits in the locked ``notice``,
    to the login address or to ``address``, and empty it."""
    account = get_user_model()._default_manager.get(pk=notice.account_id)
    message = render_sign_in_alert(
        account,
        client=notice.first_waiting_client,
        at=notice.first_waiting_at or now,
        count=notice.waiting,
        address=address,
    )
    queue_email(message, template=NEW_SIGN_IN)
    notice.last_sent_at = now
    _empty(notice)


def _empty(notice: NewDeviceNotice) -> None:
    """Save ``notice`` with nothing waiting."""
    notice.waiting = 0
    notice.first_waiting_at = None
    notice.first_waiting_client = ""
    notice.save()


class WaitingNoticesFailed(Exception):
    """Some waiting new sign-in emails could not be queued."""


def _due() -> QuerySet[NewDeviceNotice]:
    """The rows to tell now. One with no ``last_sent_at`` holds a sign-in
    whose own email could not be queued."""
    verified = (
        EmailAddress.objects.filter(user_id=OuterRef("account_id"), verified=True)
        .alias(email_lower=Lower("email"))
        .filter(email_lower=Lower(OuterRef("account__email")))
    )
    return NewDeviceNotice.objects.filter(
        Exists(verified),
        Q(last_sent_at__isnull=True)
        | Q(last_sent_at__lte=timezone.now() - NOTICE_INTERVAL),
        waiting__gt=0,
        account__is_active=True,
    )


def send_waiting_notices() -> int:
    """Queue one email for each Account whose sign-ins waited for an hour
    to pass, and delete the rows nothing has used for ``NOTICE_KEPT``.

    Each Account in its own transaction: its row is held as Account
    deletion takes them, the Account first, and a row another run holds is
    skipped. A failure is logged by row id and error class, and the next
    run tries it again. Safe to run twice. Returns how many emails it
    queued.
    """
    sent = failed = 0
    due: list[Any] = list(_due().order_by("pk").values_list("pk", "account_id"))
    for pk, account_pk in due:
        try:
            with transaction.atomic():
                if not hold_active_account(account_pk):
                    continue
                notice = (
                    _due()
                    .select_for_update(of=("self",), skip_locked=True)
                    .filter(pk=pk)
                    .first()
                )
                if notice is None:
                    continue
                _send(notice, timezone.now())
                sent += 1
        except SoftTimeLimitExceeded:
            raise
        except Exception as error:
            failed += 1
            logger.error(
                "Could not queue the new sign-in email of notice %s (%s).",
                pk,
                type(error).__name__,
            )
    NewDeviceNotice.objects.filter(
        Q(last_sent_at__isnull=True) | Q(last_sent_at__lt=timezone.now() - NOTICE_KEPT),
        waiting=0,
    ).delete()
    if failed:
        raise WaitingNoticesFailed(f"{failed} new sign-in emails were not queued.")
    return sent
