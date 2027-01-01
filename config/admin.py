"""OPEN's admin site: staff with MFA, a recent step, and audited changes.

Staff can read and change other players' records, verify Organizers, and
void matches, so the admin asks more than Django's (issue #99, #101, ADR
0043):

- It is served at ``settings.ADMIN_URL``, a private path in production
  (``config/urls.py``).
- It opens only to an active staff Account that has a method the login
  page takes (``apps.accounts.mfa.has_admin_method``, read from the
  database on every request: TOTP, or a passkey when
  ``ADMIN_WEBAUTHN_ORIGIN`` is set, #466, ADR 0158) whose session passed
  MFA within
  ``ADMIN_SESSION_SECONDS`` (``apps.accounts.mfa.last_admin_step_at``).
- With ``ADMIN_REQUIRE_PASSKEY`` on, only a passkey is such a method, and
  only a passkey step counts as the MFA step, here and below (#979).
- A signed-in Account that is not active staff gets 404 on every admin
  URL, the login page included, the same answer as an unknown path.
- Logout works for any signed-in active staff Account, whatever the limits.
- Every unsafe request (anything but GET, HEAD, OPTIONS), logout aside,
  needs an MFA step within ``ADMIN_REAUTHENTICATION_SECONDS``. Otherwise
  nothing runs and it is redirected to the login page, which then asks
  for a code or a passkey. A redirected form's data is lost: the admin
  enters it again.
- Every add, change, delete, and custom action made through it records
  an Audit Event (``register`` adds ``apps.audit.admin_audit``'s mixin
  to every admin).
- A tampered autocomplete id gets the form's error, never a 500
  (``config.admin_autocomplete``, issue #161): ``register`` gives every
  admin and its inlines safe autocomplete widgets, and fixed error text
  on their choice and many-to-many fields (issue #162).
- A staff Account's own password change records ``password.change`` and
  sends ``sign_in_method_changed`` (#976). It
  locks the Account first, and is refused when its session ended while it
  waited (#859).
- The login page takes no password. Its script
  (``apps/accounts/static/accounts/admin_login.js``) signs in through
  allauth's headless browser client (``auth/login``, then
  ``auth/2fa/authenticate``), so allauth's login rules, rate limits, and
  OPEN's MFA views apply, or confirms a code for a signed-in session
  (``auth/2fa/reauthenticate``). With ``ADMIN_WEBAUTHN_ORIGIN`` set it
  also takes a passkey, alone or after the password
  (``auth/webauthn/login``, ``auth/webauthn/authenticate``), or to
  confirm (``auth/webauthn/reauthenticate``). A staff Account without a
  method gets a page that tells it to set one up in the OPEN app. With
  ``ADMIN_REQUIRE_PASSKEY`` on the page never offers a code (#979).

- ``operations/`` is the staff Operations dashboard (#141, #806, ADR
  0165): an overview, and a tab for each area under ``operations/<tab>/``
  (``apps.operations.tabs``). It reads only, answers 405 to anything but
  GET and HEAD, and shows no personal data. A tab that a staff Account may
  not see answers 403. The admin index links to the overview.
- ``operations/charts/`` shows every chart component with made-up data
  (#805, ``apps.charts.demo``). It is there with DEBUG on only, and 404
  otherwise. Nothing links to it.

``config.apps.OpenAdminConfig`` installs this site as ``admin.site``, so
every ``@admin.register`` stays as it is.
"""

import re
import time
from collections.abc import Callable
from functools import update_wrapper
from typing import TYPE_CHECKING, Any, TypeVar, cast

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.template.response import TemplateResponse
from django.urls import URLPattern, URLResolver, path, reverse
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect

from apps.accounts.mfa import (
    has_admin_method,
    has_code_method,
    has_passkey,
    last_admin_step_at,
)
from apps.audit.admin_audit import audited_admin_class
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from config import security_counts
from config.admin_autocomplete import safe_autocomplete_class
from config.admin_errors import AdminSessionEnded
from config.security_counts import Kind

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

MFA_REQUIRED_MESSAGE = (
    "Set up two-factor authentication with an authenticator app in the OPEN "
    "app before using the admin."
)
# The same with ADMIN_WEBAUTHN_ORIGIN set (#466, ADR 0158).
MFA_OR_PASSKEY_REQUIRED_MESSAGE = (
    "Set up two-factor authentication with an authenticator app or a passkey "
    "in the OPEN app before using the admin."
)
# With ADMIN_REQUIRE_PASSKEY on (#979, ADR 0158).
PASSKEY_REQUIRED_MESSAGE = (
    "The admin needs a passkey. Add one in the OPEN app, then sign in here "
    "with it. Add two, on different devices, so a lost device does not lock "
    "you out."
)

# allauth's headless browser client, which the login page's script calls.
ALLAUTH_BROWSER_BASE = "/_allauth/browser/v1"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_View = TypeVar("_View", bound=Callable[..., HttpResponseBase])


def _account(request: HttpRequest) -> "_User | None":
    """The signed-in Account, or None."""
    # Reading is_authenticated first sets up Django's lazy request.user.
    if not request.user.is_authenticated:
        return None
    return cast("_User", getattr(request.user, "_wrapped", request.user))


def _is_active_staff(account: "_User") -> bool:
    return bool(account.is_active and account.is_staff)


def _mfa_within(request: HttpRequest, account: "_User", seconds: int) -> bool:
    """True when the session's latest step that the admin takes is at most
    ``seconds`` old."""
    last = last_admin_step_at(request.session, account)
    return last is not None and time.time() - last <= seconds


class OpenAdminSite(admin.AdminSite):
    """Django's admin site, open only to active staff with a recent step.

    A visit that is refused for good is counted by its reason (#816). The
    redirect to the login page and the 403 of a refresh are not: they are
    mostly a staff member's own session that ended (ADR 0165, OD4).
    """

    # Django's index with a link to the Operations page above the app list.
    index_template = "admin/open_index.html"

    def get_urls(self) -> list[URLResolver | URLPattern]:
        """Django's admin URLs, with the Operations pages first."""
        return [
            path(
                "operations/",
                self.admin_view(self.operations),
                name="operations",
            ),
            path(
                "operations/charts/",
                self.admin_view(self.charts_demo),
                name="charts_demo",
            ),
            path(
                "operations/<slug:tab>/",
                self.admin_view(self.operations),
                name="operations_tab",
            ),
            *super().get_urls(),
        ]

    def operations(self, request: HttpRequest, tab: str = "") -> HttpResponse:
        """The staff Operations dashboard: read only, no personal data.

        Served through ``admin_view``, so it opens under the same rules as
        every other admin page. It takes no action: anything but GET and
        HEAD gets 405. HTMX and the page's timer get the panel alone.
        """
        if request.method not in ("GET", "HEAD"):
            return HttpResponseNotAllowed(["GET", "HEAD"])
        account = _account(request)
        if account is None:
            raise PermissionDenied
        # Imported here: they load app models and the engine.
        from apps.accounts.middleware import is_background_refresh
        from apps.operations.dashboard import View, build_page
        from apps.operations.services import TimeRange
        from apps.operations.tabs import TABS

        slug = request.GET.get("range", TimeRange.DAY.slug)
        time_range = next((one for one in TimeRange if one.slug == slug), None)
        if time_range is None:
            raise Http404
        view = View(account, time_range, background=is_background_refresh(request))
        request.current_app = self.name
        context = {"site_title": self.site_title, "page": build_page(view, TABS, tab)}
        template = "admin/operations/fragment.html"
        # After Back, a browser without the page asks for all of it.
        if (
            request.headers.get("HX-Request") != "true"
            or request.headers.get("HX-History-Restore-Request") == "true"
        ):
            template = "admin/operations/page.html"
            context |= {**self.each_context(request), "title": "Operations"}
        response = TemplateResponse(request, template, context)
        patch_vary_headers(response, ["HX-Request"])
        return response

    def charts_demo(self, request: HttpRequest) -> HttpResponse:
        """Every chart component with made-up data (#805), DEBUG only."""
        if not settings.DEBUG:
            raise Http404
        if request.method not in ("GET", "HEAD"):
            return HttpResponseNotAllowed(["GET", "HEAD"])
        # Imported here: only this page needs it.
        from apps.charts.demo import MAX_STEP, demo

        text = request.GET.get("step", "")
        step = int(text) if re.fullmatch(r"[0-9]{1,4}", text) else 0
        if step > MAX_STEP:
            step = 0
        request.current_app = self.name
        context = {
            **self.each_context(request),
            "title": "Chart components",
            "step": step,
            "demo": demo(step),
        }
        return TemplateResponse(request, "admin/open_charts_demo.html", context)

    def register(
        self,
        model_or_iterable: Any,
        admin_class: type[admin.ModelAdmin[Any]] | None = None,
        **options: Any,
    ) -> None:
        """Register with ``AdminAuditMixin`` first in the admin's bases
        (``apps/audit/admin_audit.py``), so every admin change is audited,
        and ``SafeAutocompleteAdminMixin`` next
        (``config/admin_autocomplete.py``).
        """
        super().register(
            model_or_iterable,
            audited_admin_class(
                safe_autocomplete_class(admin_class or admin.ModelAdmin)
            ),
            **options,
        )

    def has_permission(self, request: HttpRequest) -> bool:
        account = _account(request)
        return (
            account is not None
            and _is_active_staff(account)
            and has_admin_method(account)
            and _mfa_within(request, account, settings.ADMIN_SESSION_SECONDS)
        )

    def admin_view(self, view: _View, cacheable: bool = False) -> _View:
        """Django's wrapper, behind the 404 rule and the write rule."""
        # Imported here, as in operations().
        from apps.accounts.middleware import is_background_refresh

        inner = super().admin_view(view, cacheable)
        # Logout without the permission check, CSRF still checked: a staff
        # session the admin no longer opens (past its limit, password only,
        # or without MFA) must still be able to end itself.
        logout = csrf_protect(never_cache(view))

        def guarded(
            request: HttpRequest, *args: Any, **kwargs: Any
        ) -> HttpResponseBase:
            self._refuse_non_staff(request)
            is_logout = request.path == reverse("admin:logout", current_app=self.name)
            if is_logout and _account(request) is not None:
                return logout(request, *args, **kwargs)
            if is_background_refresh(request) and not self.has_permission(request):
                # Never to the login page: the browser would follow with
                # the same header, and that page moves "last seen" (OD27).
                return HttpResponseForbidden()
            if (
                request.method not in SAFE_METHODS
                and not is_logout
                and self.has_permission(request)
                and not self._recent_code(request)
            ):
                return redirect_to_login(
                    request.path, reverse("admin:login", current_app=self.name)
                )
            try:
                return inner(request, *args, **kwargs)
            except AdminSessionEnded:
                raise
            except PermissionDenied:
                security_counts.note(Kind.ADMIN_VISITS, "no_permission")
                raise

        return cast(_View, update_wrapper(never_cache(guarded), inner))

    def password_change(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> TemplateResponse:
        """Django's own password change, recording ``password.change`` in
        the change's transaction when it succeeds (a redirect), and nothing
        when the form is refused.

        A POST locks the Account first and reads it and the session again,
        since another request may have ended the session or changed the
        Account while this one waited (#859). A session that no longer
        signs in gets 403, and an Account no longer staff 404. Django's
        form then checks and saves the Account read under the lock. The
        form, its breached password lookup included, runs under the lock,
        as on the set-password page.
        """
        # Imported here: they load allauth's models.
        from apps.accounts.sessions import (
            end_sessions_after_password_change,
            signed_in_account,
        )
        from apps.accounts.sign_in_methods import (
            SignInMethodChange,
            report_sign_in_change,
        )
        from apps.accounts.social_adapter import lock_account
        from apps.accounts.social_callback import unread_session

        old_key = request.session.session_key
        loaded = _account(request)
        with transaction.atomic():
            if request.method == "POST" and loaded is not None:
                lock_account(loaded.pk)
                stored = signed_in_account(request, loaded.pk)
                if stored is None:
                    # Nothing may save the ended session: it would be a 400.
                    unread_session(request, old_key)
                    raise AdminSessionEnded
                request.user = stored
                self._refuse_non_staff(request)
            response = super().password_change(request, extra_context)
            account = _account(request)
            if (
                request.method == "POST"
                and response.status_code == 302
                and account is not None
            ):
                record_event(
                    action=AuditAction.PASSWORD_CHANGE, actor=account, target=account
                )
                # No allauth signal tells of this one (#976).
                report_sign_in_change(account.pk, SignInMethodChange.PASSWORD_CHANGED)
                # The other sessions end; this one keeps its row (#100).
                end_sessions_after_password_change(request, account, old_key)
            return response

    @staticmethod
    def _refuse_non_staff(request: HttpRequest) -> None:
        """404 for a signed-in Account that is not active staff."""
        account = _account(request)
        if account is not None and not _is_active_staff(account):
            security_counts.note(Kind.ADMIN_VISITS, "not_staff")
            raise Http404

    @staticmethod
    def _recent_code(request: HttpRequest) -> bool:
        account = _account(request)
        return account is not None and _mfa_within(
            request, account, settings.ADMIN_REAUTHENTICATION_SECONDS
        )

    def _next(self, request: HttpRequest) -> str:
        """The page to open after signing in: ``next`` when it stays on
        this site, otherwise the admin index."""
        target = request.GET.get(REDIRECT_FIELD_NAME, "")
        if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=True
        ):
            return target
        return reverse("admin:index", current_app=self.name)

    # csrf_exempt: the page accepts no POST at all, so a POST gets 405
    # whatever its token. Its form posts nowhere: the script calls
    # allauth's endpoints, which keep their own CSRF check.
    @method_decorator(csrf_exempt)
    @method_decorator(never_cache)
    @login_not_required
    def login(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        """OPEN's login page: a sign-in or a step to confirm, never a
        password form."""
        self._refuse_non_staff(request)
        if request.method not in ("GET", "HEAD"):
            return HttpResponseNotAllowed(["GET", "HEAD"])
        request.current_app = self.name
        account = _account(request)
        context = {**self.each_context(request), "title": "Log in", "subtitle": None}
        passkeys = bool(settings.ADMIN_WEBAUTHN_ORIGIN)
        passkey_only: bool = settings.ADMIN_REQUIRE_PASSKEY
        if account is not None and not has_admin_method(account):
            security_counts.note(Kind.ADMIN_VISITS, "no_second_factor")
            if passkey_only:
                message = PASSKEY_REQUIRED_MESSAGE
            elif passkeys:
                message = MFA_OR_PASSKEY_REQUIRED_MESSAGE
            else:
                message = MFA_REQUIRED_MESSAGE
            return TemplateResponse(
                request,
                "admin/open_mfa_required.html",
                {**context, "message": message},
                status=403,
            )
        target = self._next(request)
        if (
            account is not None
            and self.has_permission(request)
            and self._recent_code(request)
        ):
            return HttpResponseRedirect(target)
        context.update(
            {
                "mode": "login" if account is None else "code",
                # A sign-in offers a passkey to anyone: the page cannot
                # know who it is yet. A signed-in Account is offered what
                # it has.
                "offer_passkey": passkeys and (account is None or has_passkey(account)),
                "offer_code": not passkey_only
                and account is not None
                and has_code_method(account),
                "passkey_only": passkey_only,
                "next": target,
                "allauth_base": ALLAUTH_BROWSER_BASE,
                "csrf_cookie_name": settings.CSRF_COOKIE_NAME,
                **(extra_context or {}),
            }
        )
        return TemplateResponse(request, "admin/open_login.html", context)
