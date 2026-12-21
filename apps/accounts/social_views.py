"""OPEN's social login views (#176, ADR 0151).

Social login is served on the browser client only: the app client's
provider paths, and the provider token endpoint on both clients, answer
404 (``not_served``).
"""

from typing import TYPE_CHECKING, Any, ClassVar

from allauth.account.adapter import get_adapter
from allauth.account.models import EmailAddress
from allauth.decorators import rate_limit
from allauth.headless.base.response import ConflictResponse
from allauth.headless.socialaccount.inputs import SignupInput as BaseSignupInput
from allauth.headless.socialaccount.views import (
    ManageProvidersView as BaseManageProvidersView,
)
from allauth.headless.socialaccount.views import (
    ProviderSignupView as BaseProviderSignupView,
)
from allauth.headless.socialaccount.views import (
    RedirectToProviderView as BaseRedirectToProviderView,
)
from allauth.socialaccount.internal import flows
from django.db import transaction
from django.http import Http404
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
        with transaction.atomic():
            user, response = super().try_save(request)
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
                    user=user, email=cleaned["email"], verified=True
                ).first()
                if login is not None:
                    player = create_player_from_hold(login)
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


# allauth's own signup limit, on OPEN's handle, as at email signup: every
# provider signup POST counts once, on the same counter.
@method_decorator(rate_limit(action="signup"), name="handle")
class ProviderSignupView(BaseProviderSignupView):
    """allauth's provider signup, behind OPEN's age screen.

    Order, as at email signup: the rate limit, the signed-in (409) and
    closed signup (403) answers, the pending provider login (409), then
    the age screen and the other signup details, then allauth's input.
    Under 13 flags the session and ends the pending provider login.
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
        response: HttpResponseBase = super().handle(request, *args, **kwargs)
        return response


def _is_refusal(response: "HttpResponseBase") -> bool:
    """Whether ``response`` is the under-13 refusal (no ``param``)."""
    return b'"signup_refused"' in getattr(response, "content", b"")


class RedirectToProviderView(BaseRedirectToProviderView):
    pass


class ManageProvidersView(BaseManageProvidersView):
    pass
