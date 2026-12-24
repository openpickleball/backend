"""OPEN's social login views (#176, ADR 0151).

Social login is served on the browser client only: the app client's
provider paths, and the provider token endpoint on both clients, answer
404 (``not_served``).
"""

from typing import TYPE_CHECKING, Any, ClassVar

from allauth.account.adapter import get_adapter
from allauth.account.internal.flows.reauthentication import (
    is_reauthentication_required,
)
from allauth.account.models import EmailAddress
from allauth.core.internal.httpkit import add_query_params
from allauth.decorators import rate_limit
from allauth.headless.base.response import ConflictResponse
from allauth.headless.internal.restkit.response import ErrorResponse
from allauth.headless.socialaccount.forms import RedirectToProviderForm
from allauth.headless.socialaccount.inputs import SignupInput as BaseSignupInput
from allauth.headless.socialaccount.response import SocialAccountsResponse
from allauth.headless.socialaccount.views import (
    ManageProvidersView as BaseManageProvidersView,
)
from allauth.headless.socialaccount.views import (
    ProviderSignupView as BaseProviderSignupView,
)
from allauth.headless.socialaccount.views import (
    RedirectToProviderView as BaseRedirectToProviderView,
)
from allauth.socialaccount.adapter import get_adapter as get_socialaccount_adapter
from allauth.socialaccount.internal import flows
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers import registry
from allauth.socialaccount.providers.base import Provider, ProviderAccount
from allauth.socialaccount.providers.base.constants import AuthProcess
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponseRedirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt

from apps.accounts.agreements import current_versions, record_acceptance
from apps.accounts.forms import SignupAgeForm
from apps.accounts.headless_views import (
    _is_held_for_login,
    _screen_birth,
    _signup_not_allowed,
    is_any_accounts_login,
)
from apps.accounts.social_adapter import lock_account, record_social_change
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.players.signup import (
    SIGNUP_DETAILS_SESSION_KEY,
    SignupDetails,
    create_player_from_hold,
    drop_signup_details,
    hold_signup_details,
    store_signup_hold,
)

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.http import HttpRequest, HttpResponse, HttpResponseBase

    from apps.players.models import Player


@csrf_exempt
def not_served(
    request: "HttpRequest", *args: object, **kwargs: object
) -> "HttpResponse":
    """404 for a path allauth would serve but OPEN does not, whatever the
    method. CSRF exempt, so an unsafe method gets the 404 too, not 403."""
    raise Http404


class ProviderSignupInput(BaseSignupInput):
    """allauth's provider signup input, with OPEN's signup rules.

    The form carries every OPEN signup detail and both agreements
    (``ACCOUNT_SIGNUP_FORM_CLASS``). An address is taken only when it is
    some Account's login, as at email signup, and a taken address gets
    email signup's enumeration-safe answer (the owner is mailed), never
    allauth's ``email_taken``, which names the provider.
    """

    def validate_unique_email(self, value: str) -> str:
        self.account_already_exists = is_any_accounts_login(value)
        email: str = get_adapter().validate_unique_email(value)
        return email

    def try_save(
        self, request: "HttpRequest"
    ) -> "tuple[AbstractBaseUser | None, HttpResponseBase | None]":
        """allauth's save, then OPEN's signup records, in one transaction.

        A new Account gets its agreement rows, its stored signup hold, and
        one ``social.signup`` event (the provider id only). When its login
        is an address the provider verified, its Player is made from the
        hold in the same transaction, as verifying the address would, and
        no verification mail is sent. A taken address writes nothing.
        """
        versions = current_versions()
        cleaned = self.cleaned_data
        details = SignupDetails(
            birth_year=cleaned["birth_year"],
            birth_month=cleaned["birth_month"],
            gender_division=cleaned["gender_division"],
            first_name=cleaned["first_name"],
            last_name=cleaned["last_name"],
            city=cleaned["city"],
            region=cleaned["region"],
        )
        player = None
        account = self.sociallogin.account
        if SocialAccount.objects.filter(
            provider=account.provider, uid=account.uid
        ).exists():
            raise ProviderAccountTaken
        try:
            with transaction.atomic():
                user, response, player = self._save(request, versions, details)
        except IntegrityError as error:
            # Another signup or connect inserted the same provider account
            # after the check: everything this signup wrote rolls back.
            if _is_provider_uid_conflict(error):
                raise ProviderAccountTaken from error
            raise
        session = request.session
        held = session.get(SIGNUP_DETAILS_SESSION_KEY)
        if user is None and _is_held_for_login(held, cleaned.get("email")):
            session[SIGNUP_DETAILS_SESSION_KEY] = held
        else:
            hold_signup_details(session, user, details, versions)
        if player is not None and user is not None:
            # The session's plain-text copy must not outlive the Player.
            drop_signup_details(session, user)
        return user, response

    def _save(
        self, request: "HttpRequest", versions: dict[str, int], details: SignupDetails
    ) -> "tuple[AbstractBaseUser | None, HttpResponseBase | None, Player | None]":
        """allauth's save, then OPEN's records for a new Account (inside the
        caller's transaction)."""
        user, response = super().try_save(request)
        player = None
        if user is not None:
            record_acceptance(user, versions, timezone.now())
            store_signup_hold(user, details)
            record_event(
                action=AuditAction.SOCIAL_SIGNUP,
                target=user,
                actor=user,
                after={"provider": self.sociallogin.account.provider},
            )
            login = EmailAddress.objects.filter(
                user=user, email=self.cleaned_data["email"], verified=True
            ).first()
            if login is not None:
                player = create_player_from_hold(login)
        return user, response, player


class ProviderAccountTaken(Exception):
    """The provider account of a pending signup is another Account's."""


# The unique constraint allauth's migration puts on (provider, uid).
_PROVIDER_UID_CONSTRAINT = "socialaccount_socialaccount_provider_uid_"


def _is_provider_uid_conflict(error: IntegrityError) -> bool:
    """Whether ``error`` is the (provider, uid) unique constraint's."""
    diag = getattr(error.__cause__, "diag", None)
    name = getattr(diag, "constraint_name", None) or ""
    return name.startswith(_PROVIDER_UID_CONSTRAINT)


# allauth's own signup limit, on OPEN's handle, as at email signup: every
# provider signup POST counts once, on the same counter.
@method_decorator(rate_limit(action="signup"), name="handle")
class ProviderSignupView(BaseProviderSignupView):
    """allauth's provider signup, behind OPEN's age screen.

    Order, as at email signup: the rate limit, the signed-in (409) and
    closed signup (403) answers, the pending provider login (409), then
    the age screen and the other signup details, then allauth's input.
    Under 13 flags the session and ends the pending provider login. A
    provider account another Account already holds gets one fixed 400
    (``connected_other``) and ends the pending provider login too.
    """

    input_class: ClassVar[dict[str, type[ProviderSignupInput]]] = {
        "POST": ProviderSignupInput
    }

    def handle(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponseBase":
        if request.method == "POST":
            early = _signup_not_allowed(request)
            if early is None and not flows.signup.get_pending_signup(request):
                early = ConflictResponse(request)
            if early is None:
                early = _screen_birth(request, SignupAgeForm, self._parse_json)
                if early is not None and _is_refusal(early):
                    flows.signup.clear_pending_signup(request)
            if early is not None:
                return early
        try:
            response: HttpResponseBase = super().handle(request, *args, **kwargs)
        except ProviderAccountTaken:
            # One fixed answer in allauth's shape, naming no address or uid.
            # The pending signup ends: it can never complete.
            flows.signup.clear_pending_signup(request)
            message = get_socialaccount_adapter().error_messages["connected_other"]
            error = ValidationError(message, code="connected_other")
            taken: HttpResponseBase = ErrorResponse(request, exception=error)
            return taken
        return response


def _is_refusal(response: "HttpResponseBase") -> bool:
    """Whether ``response`` is the under-13 refusal (no ``param``)."""
    return b'"signup_refused"' in getattr(response, "content", b"")


class RedirectToProviderView(BaseRedirectToProviderView):
    """allauth's redirect to the provider, with connect's sign-in and
    reauthentication checked first.

    allauth checks it only at the callback, after the provider round trip.
    Here a signed-in connect without a recent reauthentication goes back to
    the web app's callback URL with allauth's own error
    (``reauthentication_required``, ``error_process=connect``) and never
    reaches the provider. A signed-out connect goes back with
    ``permission_denied``, the callback's own answer. An Account with no
    usable password and no MFA can never reauthenticate, so it never
    connects (decision 1).
    """

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        form = RedirectToProviderForm(request.POST)
        if form.is_valid() and form.cleaned_data["process"] == AuthProcess.CONNECT:
            error = None
            if not request.user.is_authenticated:
                # Only a signed-in session connects: the callback's answer.
                error = "permission_denied"
            elif is_reauthentication_required(request, app="allauth.socialaccount"):
                error = "reauthentication_required"
            if error is not None:
                url = add_query_params(
                    form.cleaned_data["callback_url"],
                    {"error": error, "error_process": "connect"},
                )
                return HttpResponseRedirect(url)
        response: HttpResponse = super().post(request, *args, **kwargs)
        return response


class TurnedOffProvider(Provider):
    """Stands in for the provider of a connected provider account that the
    settings no longer hold (#177).

    It has the id and a name and starts no login, so allauth can still
    list and disconnect the provider account.
    """

    uses_apps = False
    account_class = ProviderAccount

    def __init__(self, request: "HttpRequest", provider_id: str) -> None:
        super().__init__(request)
        known = registry.get_class(provider_id)
        self.id = provider_id
        self.name = known.name if known else provider_id.capitalize()


def _with_provider(request: "HttpRequest", social: Any) -> Any:
    """``social`` with its provider looked up, or its stand-in when the
    provider is turned off. ``SocialAccount.get_provider`` keeps the first
    provider it finds on the instance, so allauth asks for no other."""
    try:
        social.get_provider(request)
    except SocialApp.DoesNotExist:
        social._provider = TurnedOffProvider(request, social.provider)
    return social


@method_decorator(transaction.atomic, name="dispatch")
class ManageProvidersView(BaseManageProvidersView):
    """allauth's provider account list and disconnect, audited.

    The disconnect locks the Account row first (as Account deletion does),
    then records one ``social.disconnect`` event (the provider id only) in
    a savepoint before allauth's delete, so allauth's reauthentication
    refusal rolls the event back.

    A provider account whose provider is turned off is still listed, with
    no flows, and disconnected by the same rules (#177).
    """

    @classmethod
    def respond_provider_accounts(
        cls, request: "HttpRequest"
    ) -> SocialAccountsResponse:
        return SocialAccountsResponse(
            request,
            [
                _with_provider(request, social)
                for social in SocialAccount.objects.filter(user=request.user)
            ],
        )

    def dispatch(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponseBase":
        if request.method == "DELETE" and request.user.is_authenticated:
            lock_account(request.user.pk)
        response: HttpResponseBase = super().dispatch(request, *args, **kwargs)
        return response

    def delete(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponse":
        social = _with_provider(request, self.input.cleaned_data["account"])
        with transaction.atomic():
            record_social_change(AuditAction.SOCIAL_DISCONNECT, request.user, social)
            response: HttpResponse = super().delete(request, *args, **kwargs)
        return response
