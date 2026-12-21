"""OPEN's social login views (#176, ADR 0151).

Social login is served on the browser client only: the app client's
provider paths, and the provider token endpoint on both clients, answer
404 (``not_served``).
"""

from typing import TYPE_CHECKING

from allauth.headless.socialaccount.views import (
    ManageProvidersView as BaseManageProvidersView,
)
from allauth.headless.socialaccount.views import (
    ProviderSignupView as BaseProviderSignupView,
)
from allauth.headless.socialaccount.views import (
    RedirectToProviderView as BaseRedirectToProviderView,
)
from django.http import Http404
from django.views.decorators.csrf import csrf_exempt

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse


@csrf_exempt
def not_served(
    request: "HttpRequest", *args: object, **kwargs: object
) -> "HttpResponse":
    """404 for a path allauth would serve but OPEN does not, whatever the
    method. CSRF exempt, so an unsafe method gets the 404 too, not 403."""
    raise Http404


class ProviderSignupView(BaseProviderSignupView):
    pass


class RedirectToProviderView(BaseRedirectToProviderView):
    pass


class ManageProvidersView(BaseManageProvidersView):
    pass
