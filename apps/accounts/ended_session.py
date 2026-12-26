"""The answer to a request whose session ended while it waited (#833, #859).

A view that locks the Account may wait for the request that ends its
session. It then finds the session gone
(``apps.accounts.sessions.signed_in_account``) and answers with this.
"""

from typing import TYPE_CHECKING

from allauth.headless.base.response import AuthenticationResponse
from django.contrib.auth.models import AnonymousUser

from apps.accounts.social_callback import unread_session

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse


def ended_session_answer(request: "HttpRequest") -> "HttpResponse":
    """allauth's 401 for a request that is not signed in, with the session
    cookie left alone: the browser may hold a newer session by now, as
    after its own password change."""
    key = request.session.session_key
    request.user = AnonymousUser()
    answer: HttpResponse = AuthenticationResponse(request)
    # Last: building the answer read the session, and the session
    # middleware deletes the cookie of one that loads empty.
    unread_session(request, key)
    return answer
