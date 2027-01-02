"""The signed-in Account's own Partner Applications, at
/api/v1/me/partner-applications (#430, ADR 0064 as amended).

Through ``apps.partners.registration``:

- ``POST /me/partner-applications`` (``register_partner_application``):
  an Account whose login address is verified (403 otherwise) registers a
  confidential client credentials application and gets 201 with its
  ``client_id`` and its client secret, once (``Cache-Control:
  no-store``). 409 past ``PARTNER_APPLICATIONS_PER_ACCOUNT`` applications
  that are not revoked. An ``organizer`` it may not manage gets one 422
  on ``body.organizer``, an unverified one its own 422 text. No MFA is
  needed: a new application gets no token until a moderator approves it.
- ``GET /me/partner-applications`` (``list_my_partner_applications``,
  newest first, paged) and ``GET .../{client_id}``
  (``get_my_partner_application``) show the Account its own
  applications, never the secret, who reviewed them, or a pending first
  approval. Another Account's or an unknown ``client_id`` is a 404.
- ``POST .../{client_id}/production-request``
  (``request_partner_production_access``): an Account without MFA gets
  403 ``mfa_required`` before any lookup; then another Account's or an
  unknown ``client_id`` is a 404, a revoked or suspended application or
  an approved one already holding the requested set a 409, and a
  Scope Set that does not hold the one already requested a 422 on
  ``body.requested_scope_set``.
- ``PUT .../{client_id}/card-origins`` (``set_partner_card_origins``, #717,
  ADR 0149): replaces the sites that may frame the application's rating
  cards. MFA before any lookup, as above; then a 404 as above, and a 409
  for a revoked application, or one whose owning Organizer the Account is
  not an admin of now (ADR 0185).

Through ``apps.partners.secrets`` (#118), both with ADR 0057's order:
MFA (403 ``mfa_required``), then a recent two-factor step (403
``reauthentication_required``), both before any lookup; then another
Account's or an unknown ``client_id`` is a 404, and a revoked
application, or one whose owning Organizer the Account is not an admin of
now (ADR 0185), a 409:

- ``POST .../{client_id}/client-secret``
  (``rotate_partner_client_secret``): a new client secret, once
  (``Cache-Control: no-store``). The old one still works until
  ``previous_secret_expires_at``.
- ``DELETE .../{client_id}/previous-client-secret``
  (``revoke_previous_partner_client_secret``): the old secret stops at
  once and every token of the application ends; 409 when no previous
  secret still works.

Every operation takes ``account_auth`` (held until the agreements are
accepted, ADR 0082) and the router's Account throttle.

``partner_router`` (mounted at /api/v1/partner/) holds
``GET /partner/organizers`` (``list_partner_organizers``, #231, ADR
0118): the Organizers the calling application acts for, the one that
owns it and each that granted it, by OPEN Code, never by name. A token
with ``matches:write`` or ``matches:read`` (either is enough;
``PartnerAuth(any_of=...)``) and the per application throttle.
It also holds ``GET /partner/clubs`` (``list_partner_clubs``, #654, ADR
0128 as amended): the Clubs that grant the calling application and are not
taken down (#888), by OPEN Code and name, paged, with the same auth and
throttle.
"""

from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any

from django.core.exceptions import RequestDataTooBig
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.http.request import RawPostDataException
from django.views.decorators.cache import never_cache
from ninja import Field, Router, Schema, Status
from ninja.decorators import decorate_view
from ninja.errors import HttpError
from ninja.errors import ValidationError as NinjaValidationError
from ninja.pagination import LimitOffsetPagination, paginate

from apps.accounts.mfa import has_mfa
from apps.matches.api import request_account
from apps.partners import club_grants, grants, registration, secrets
from apps.partners.auth import PartnerAuth, partner_application
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.schemas import (
    CardOriginsIn,
    PartnerApplicationOut,
    PartnerApplicationRegisteredOut,
    PartnerApplicationRegisterIn,
    PartnerClientSecretOut,
    PartnerClubOut,
    PartnerOrganizerOut,
    ProductionRequestIn,
    application_out,
    registered_out,
)
from apps.partners.scopes import Scope
from config.api_errors import ErrorResponse
from config.auth import MFARequired, account_auth, require_step_up
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import account_throttle, partner_throttle

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

me_router = Router(
    tags=["partner applications"], auth=account_auth, throttle=account_throttle
)

PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
# Postgres takes a bigint OFFSET: a larger one would fail in the database.
MAX_OFFSET = 2**63 - 1


class PartnerApplicationPagination(LimitOffsetPagination):
    """Limit and offset paging of the Account's applications, with bounded
    limit and offset. Each page's applications become
    ``PartnerApplicationOut``."""

    class Input(Schema):
        limit: int = Field(PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)
        offset: int = Field(0, ge=0, le=MAX_OFFSET)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(max_limit=MAX_PAGE_SIZE, **kwargs)

    def paginate_queryset(
        self,
        queryset: QuerySet[PartnerApplication],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        page = super().paginate_queryset(queryset, pagination, request, **params)
        page[self.items_attribute] = [
            _out(application) for application in page[self.items_attribute]
        ]
        return page


def _own(account: "_User") -> QuerySet[PartnerApplication]:
    """The Account's own applications, with the owning Organizer's code."""
    return PartnerApplication.objects.filter(user_id=account.pk).select_related(
        "organizer"
    )


def _out(application: PartnerApplication) -> PartnerApplicationOut:
    organizer = application.organizer
    return application_out(application, organizer.public_code if organizer else None)


def _one(account: "_User", client_id: str) -> PartnerApplication:
    if not registration.is_client_id(client_id):
        raise Http404
    application = _own(account).filter(client_id=client_id).first()
    if application is None:
        raise Http404
    return application


def _empty_form_is_no_body(
    view: Callable[..., HttpResponse],
) -> Callable[..., HttpResponse]:
    """Treat an empty multipart form as no body.

    The production request's body is optional, and a client that posts an
    empty multipart form (as some HTTP libraries do for a bare POST) means
    the same as one that sends nothing; the JSON parser would refuse the
    form's framing with a 400. This runs before auth, so it never parses a
    form: it only compares the raw body with the form's closing boundary,
    and passes the request through untouched on any doubt (no boundary, a
    body it cannot read, or any other body), for auth and the JSON parser
    to answer as for any other request.
    """

    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        boundary = (request.content_params or {}).get("boundary", "")
        if request.content_type == "multipart/form-data" and boundary:
            try:
                closing = f"--{boundary}--".encode("ascii")
                raw = request.body
            except (
                UnicodeEncodeError,
                RequestDataTooBig,
                RawPostDataException,
                OSError,
            ):
                return view(request, *args, **kwargs)
            if raw.strip() == closing:
                request._body = b""
        return view(request, *args, **kwargs)

    return wrapper


def _field_error(field: str, message: str) -> NinjaValidationError:
    return NinjaValidationError(
        [{"loc": ("body", field), "type": "invalid", "msg": message}]
    )


@me_router.post(
    "/partner-applications",
    response={
        201: PartnerApplicationRegisteredOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="register_partner_application",
    openapi_extra=conflict_responses(ConflictCode.CREATE_LIMIT),
)
@decorate_view(never_cache)
def register_partner_application(
    request: HttpRequest, payload: PartnerApplicationRegisterIn
) -> Status[PartnerApplicationRegisteredOut]:
    """Register a Partner Application that you own.

    Your login address must be verified (403 otherwise). The application
    is a confidential client that gets tokens with client credentials,
    and, once separately approved for Log in with OPEN, tokens for
    players who approve it, sent to one of its `redirect_uris` (at least
    one, all https, needed for that approval). It
    starts unapproved, in the sandbox: it gets no token until an OPEN
    moderator approves it, after you ask for production access with
    `request_partner_production_access`. The answer holds the client
    secret, once: store it now, since OPEN keeps only its hash and never
    shows it again. Sent with Cache-Control: no-store. Naming an
    `organizer` needs two-factor authentication (403 `mfa_required`) and a
    recent two-factor step (403 `reauthentication_required`), checked
    before the Organizer is looked up; its other admins get an email that
    an application was registered for it. 409 when you
    already own as many applications that are not revoked as an Account
    may register (5 by default).
    """
    account = request_account(request)
    if payload.organizer is not None:
        # Naming an owning Organizer changes who acts for it: ADR 0057's
        # order, MFA, then a recent step, then any lookup (#430).
        if not has_mfa(account):
            raise MFARequired
        require_step_up(request)
    try:
        registered = registration.register_application(
            actor=account,
            registration=registration.Registration(
                name=payload.name,
                purpose=payload.purpose,
                requested_scope_set=payload.requested_scope_set,
                security_contact_email=payload.security_contact_email,
                redirect_uris=tuple(payload.redirect_uris),
                card_origins=tuple(payload.card_origins),
                organizer_code=payload.organizer,
            ),
        )
    except registration.AddressNotVerified as error:
        raise HttpError(403, str(error)) from None
    except registration.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    except registration.InvalidOrganizer as error:
        raise _field_error("organizer", str(error)) from None
    except registration.InvalidRegistration as error:
        raise NinjaValidationError(
            [{"loc": ("body",), "type": "invalid", "msg": str(error)}]
        ) from None
    except registration.NotFound:
        raise Http404 from None
    application = registered.application
    organizer = application.organizer
    return Status(
        201,
        registered_out(
            application,
            organizer.public_code if organizer else None,
            registered.client_secret,
        ),
    )


@me_router.get(
    "/partner-applications",
    response={200: list[PartnerApplicationOut]},
    operation_id="list_my_partner_applications",
)
@paginate(PartnerApplicationPagination)
def list_my_partner_applications(
    request: HttpRequest,
) -> QuerySet[PartnerApplication]:
    """Your Partner Applications, newest first. Never a client secret."""
    account = request_account(request)
    return _own(account).order_by("-created", "-pk")


@me_router.get(
    "/partner-applications/{client_id}",
    response={200: PartnerApplicationOut, 404: ErrorResponse},
    operation_id="get_my_partner_application",
)
def get_my_partner_application(
    request: HttpRequest, client_id: str
) -> PartnerApplicationOut:
    """One of your Partner Applications, by its client ID. Never its
    client secret. Another Account's application, or an unknown client
    ID, is a 404."""
    account = request_account(request)
    return _out(_one(account, client_id))


@me_router.post(
    "/partner-applications/{client_id}/production-request",
    response={
        200: PartnerApplicationOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="request_partner_production_access",
    openapi_extra=conflict_responses(
        ConflictCode.APPLICATION_REVOKED,
        ConflictCode.APPLICATION_SUSPENDED,
        ConflictCode.SCOPE_SET_HELD,
        ConflictCode.NOT_ORGANIZER_ADMIN,
        ConflictCode.ORGANIZER_CHANGED,
    ),
)
@decorate_view(_empty_form_is_no_body)
def request_partner_production_access(
    request: HttpRequest, client_id: str, payload: ProductionRequestIn | None = None
) -> PartnerApplicationOut:
    """Ask OPEN moderators to approve your application for production.

    Needs two-factor authentication on your Account (403 `mfa_required`
    otherwise, before the application is looked up). The body is
    optional: no body asks for the Scope Set already requested. Opens a request
    that moderators review; an application gets tokens only once they
    approve it, with the requested Scope Set or a narrower one. Give
    `requested_scope_set` as `submitter` to raise a `read_only` or
    `results_only` request, which goes back to review (an approved
    application keeps its current Scope Set meanwhile). The new set must
    hold every scope of the one already requested: a narrower one is a
    422, and so is a move between `read_only` and `results_only`. Asking
    again while the request is open changes nothing. 409 for a revoked
    or suspended application, for an Organizer-owned one whose owning Organizer you no
    longer administer (removed, demoted, or in a New Member Hold), for one
    whose Organizer changed while you asked (try again), and for an
    approved one that already holds the Scope Set it asks for. Another
    Account's application, or an unknown client ID, is a 404.
    """
    account = request_account(request)
    if not has_mfa(account):
        raise MFARequired
    if not registration.is_client_id(client_id):
        raise Http404
    try:
        registration.request_production_access(
            actor=account,
            client_id=client_id,
            requested_scope_set=payload.requested_scope_set if payload else None,
        )
    except registration.MFANeeded:
        raise MFARequired from None
    except registration.NotFound:
        raise Http404 from None
    except registration.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    except registration.InvalidScopeSet as error:
        raise _field_error("requested_scope_set", str(error)) from None
    return _out(_one(account, client_id))


@me_router.put(
    "/partner-applications/{client_id}/card-origins",
    response={
        200: PartnerApplicationOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="set_partner_card_origins",
    openapi_extra=conflict_responses(
        ConflictCode.APPLICATION_REVOKED, ConflictCode.NOT_ORGANIZER_ADMIN
    ),
)
def set_partner_card_origins(
    request: HttpRequest, client_id: str, payload: CardOriginsIn
) -> PartnerApplicationOut:
    """Set the sites that may show your application's rating cards.

    Replaces the whole list with up to 10 exact https origins. A browser
    refuses to show one of your cards on any other site, and on every site
    while the list is empty. The next card a browser asks OPEN for
    follows the new list, but a browser may use a card it saved for up to
    five minutes. Needs two-factor authentication on your Account (403
    `mfa_required` otherwise, before the application is looked up). No
    moderator reviews the list, and you can set it before your application
    is approved. 409 for a revoked application, and for one an Organizer
    owns when you are not an admin of it now. Another Account's
    application, or an unknown client ID, is a 404.
    """
    account = request_account(request)
    try:
        registration.set_card_origins(
            actor=account, client_id=client_id, origins=tuple(payload.card_origins)
        )
    except registration.MFANeeded:
        raise MFARequired from None
    except registration.NotFound:
        raise Http404 from None
    except registration.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    except registration.InvalidCardOrigins as error:
        raise _field_error("card_origins", str(error)) from None
    return _out(_one(account, client_id))


def _stepped_up_account(request: HttpRequest, client_id: str) -> "_User":
    """The Account, after ADR 0057's order: MFA, then a recent two-factor
    step, then the ``client_id``'s form, before any lookup."""
    account = request_account(request)
    if not has_mfa(account):
        raise MFARequired
    require_step_up(request)
    if not registration.is_client_id(client_id):
        raise Http404
    return account


@me_router.post(
    "/partner-applications/{client_id}/client-secret",
    response={
        200: PartnerClientSecretOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="rotate_partner_client_secret",
    openapi_extra=conflict_responses(
        ConflictCode.APPLICATION_REVOKED, ConflictCode.NOT_ORGANIZER_ADMIN
    ),
)
@decorate_view(never_cache)
def rotate_partner_client_secret(
    request: HttpRequest, client_id: str
) -> PartnerClientSecretOut:
    """Give your application a new client secret.

    Needs two-factor authentication (403 `mfa_required`) and a recent
    two-factor step (403 `reauthentication_required`), checked before the
    application is looked up. The answer holds the new client secret,
    once: store it now, since OPEN keeps only its hash and never shows it
    again. Sent with Cache-Control: no-store. The old secret still gets
    tokens until `previous_secret_expires_at` (24 hours by default), so
    you can switch without downtime, and tokens already issued keep
    working. Rotating again during that time ends the older secret at
    once: only one previous secret is kept. So every call rotates again:
    if you retry a call whose answer you lost, the secret in the lost
    answer becomes the previous one and the secret you still hold stops
    at once. Switch to the secret in the retry's answer right away. If
    you rotate because a secret leaked, also end the old one at once with
    `revoke_previous_partner_client_secret`, or it keeps getting tokens
    until `previous_secret_expires_at`. Allowed while the application
    is unapproved or suspended; 409 for a revoked one, and for one an
    Organizer owns when you are not an admin of it now. Another Account's
    application, or an unknown client ID, is a 404.
    """
    account = _stepped_up_account(request, client_id)
    try:
        rotated = secrets.rotate_client_secret(actor=account, client_id=client_id)
    except registration.MFANeeded:
        raise MFARequired from None
    except registration.NotFound:
        raise Http404 from None
    except registration.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return PartnerClientSecretOut(
        client_id=rotated.application.client_id,
        client_secret=rotated.client_secret,
        previous_secret_expires_at=rotated.previous_secret_expires_at,
    )


@me_router.delete(
    "/partner-applications/{client_id}/previous-client-secret",
    response={
        200: PartnerApplicationOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="revoke_previous_partner_client_secret",
    openapi_extra=conflict_responses(
        ConflictCode.APPLICATION_REVOKED,
        ConflictCode.NOT_ORGANIZER_ADMIN,
        ConflictCode.NO_PREVIOUS_SECRET,
    ),
)
@decorate_view(never_cache)
def revoke_previous_partner_client_secret(
    request: HttpRequest, client_id: str
) -> PartnerApplicationOut:
    """End your application's previous client secret now.

    Use it once every copy of your application holds the new secret, or
    at once if the old one leaked. Needs two-factor authentication (403
    `mfa_required`) and a recent two-factor step (403
    `reauthentication_required`), checked before the application is
    looked up. The old secret stops getting tokens at once, and every
    token of the application ends, since OPEN cannot tell which secret
    obtained it: get a new token with the new secret. Answers the
    application, with `previous_secret_expires_at` null. 409 when no
    previous secret still works, for a revoked application, or for one an
    Organizer owns when you are not an admin of it now. Another Account's
    application, or an unknown client ID, is a 404.
    """
    account = _stepped_up_account(request, client_id)
    try:
        secrets.revoke_previous_client_secret(actor=account, client_id=client_id)
    except registration.MFANeeded:
        raise MFARequired from None
    except registration.NotFound:
        raise Http404 from None
    except registration.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return _out(_one(account, client_id))


partner_router = Router(tags=["partner"])


@partner_router.get(
    "/organizers",
    response={200: list[PartnerOrganizerOut]},
    auth=PartnerAuth(any_of=[[Scope.MATCHES_WRITE], [Scope.MATCHES_READ]]),
    throttle=partner_throttle,
    operation_id="list_partner_organizers",
)
def list_partner_organizers(request: HttpRequest) -> list[PartnerOrganizerOut]:
    """The Organizers your application acts for: the one that owns it,
    then each that granted it, by OPEN Code.

    Your application submits matches only for the Events of a verified
    Organizer in this list. An Organizer grants your application from
    its own side, with your client_id. The token needs `matches:write` or
    `matches:read`.
    """
    views = grants.organizers_for_application(partner_application(request))
    return [
        PartnerOrganizerOut(
            organizer=view.organizer,
            relation=view.relation,
            verified=view.verified,
            granted_at=view.granted_at,
        )
        for view in views
    ]


class PartnerClubPagination(LimitOffsetPagination):
    """Limit and offset paging of the application's Club grants, with
    bounded limit and offset. Each page's grants become
    ``PartnerClubOut``."""

    class Input(Schema):
        limit: int = Field(PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)
        offset: int = Field(0, ge=0, le=MAX_OFFSET)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(max_limit=MAX_PAGE_SIZE, **kwargs)

    def paginate_queryset(
        self,
        queryset: QuerySet[ClubApplicationGrant],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        page = super().paginate_queryset(queryset, pagination, request, **params)
        page[self.items_attribute] = [
            PartnerClubOut(
                club=grant.club.public_code,
                name=grant.club.name,
                granted_at=grant.created_at,
            )
            for grant in page[self.items_attribute]
        ]
        return page


@partner_router.get(
    "/clubs",
    response={200: list[PartnerClubOut]},
    auth=PartnerAuth(any_of=[[Scope.MATCHES_WRITE], [Scope.MATCHES_READ]]),
    throttle=partner_throttle,
    operation_id="list_partner_clubs",
)
@paginate(PartnerClubPagination)
def list_partner_clubs(request: HttpRequest) -> QuerySet[ClubApplicationGrant]:
    """The Clubs that let your application name them on your direct matches, by
    OPEN Code and name, ordered by OPEN Code. A Club that is not available now,
    because an OPEN moderator took its page down, is left out until its page is
    back; its grant is kept.

    A Club's admin grants your application from the Club's side, with
    your client_id. A grant takes effect only while your application is
    approved to submit directly; the list shows it either way. The token
    needs `matches:write` or `matches:read`.
    """
    return club_grants.clubs_for_application(partner_application(request))
