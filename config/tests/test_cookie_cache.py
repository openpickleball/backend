"""PrivateWhenCookieMiddleware (#578, ADR 0129)."""

from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from config.cookie_cache import PrivateWhenCookieMiddleware


def _through(cache_control: str, *, cookie: bool) -> HttpResponse:
    def view(request: HttpRequest) -> HttpResponse:
        response = HttpResponse()
        response["Cache-Control"] = cache_control
        if cookie:
            response.set_cookie("made-up", "1")
        return response

    result = PrivateWhenCookieMiddleware(view)(RequestFactory().get("/"))
    assert isinstance(result, HttpResponse)
    return result


def test_public_in_any_case_becomes_private_with_a_cookie() -> None:
    for value in ("public, max-age=300", "PUBLIC, max-age=300", "Public"):
        header = _through(value, cookie=True)["Cache-Control"].lower()
        assert "public" not in header, value
        assert "private" in header, value


def test_max_age_is_kept() -> None:
    assert (
        "max-age=300" in _through("public, max-age=300", cookie=True)["Cache-Control"]
    )


def test_without_a_cookie_nothing_changes() -> None:
    assert _through("public, max-age=300", cookie=False)["Cache-Control"] == (
        "public, max-age=300"
    )
