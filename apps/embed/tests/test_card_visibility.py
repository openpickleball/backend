"""Who the rating card shows, and on whose card (issue #717, ADR 0149).

A player shows only on the card of an app they linked and let see their
ratings. Everyone else gets one neutral card: the same body, status,
headers, and queries, whatever the reason, so the card never tells a
hidden player and an unknown code apart. Made-up data only.
"""

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from django.conf import settings
from django.core import signing
from django.db import connection
from django.http import HttpResponseBase
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_grant_model

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerFactory
from apps.embed.cards import (
    RATING_CARD_URL_SECONDS,
    TOKEN_MAX_LENGTH,
    TOKEN_SALT,
    card_application,
    card_token,
    read_card_token,
)
from apps.embed.tests.cards import (
    ORIGIN,
    SIZES,
    THEMES,
    add_rating,
    card_app,
    card_url,
    link,
    path_of,
    shown_player,
)
from apps.matches.models import RatingFormat, Team
from apps.partners.linked_apps import linked_app_scopes, revoke_linked_app
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.scopes import ScopeSet, linking_scopes_for, scopes_for
from apps.partners.tests.factories import LINKING_REDIRECT_URI, linking_application
from apps.partners.tests.test_linked_apps import _oauth_link, _token_row
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

# Set anew on every request.
PER_REQUEST = {"X-Request-ID"}
# What Django's signer reads.
CLOCK = "django.core.signing.time.time"
IFRAME = {"Sec-Fetch-Dest": "iframe"}


def _set_app(**values: object) -> None:
    """Change the stored app as no service would need to (raw)."""
    PartnerApplication.objects.filter(pk=card_app().pk).update(**values)


def _shown_url() -> str:
    return card_url(shown_player().public_code)


def _unknown() -> str:
    return card_url(generate(CodeType.PLAYER))


def _malformed_code() -> str:
    return card_url("zzz")


def _code_of_another_type() -> str:
    return card_url(generate(CodeType.CLUB))


def _under_13() -> str:
    year = timezone.now().year - 10
    player = shown_player()
    player.birth_year = year
    player.save(update_fields=["birth_year"])
    return card_url(player.public_code)


def _no_birth_year() -> str:
    player = shown_player()
    Player.objects.filter(pk=player.pk).update(birth_year=None)
    return card_url(player.public_code)


def _no_birth_month() -> str:
    player = shown_player()
    Player.objects.filter(pk=player.pk).update(birth_month=None)
    return card_url(player.public_code)


def _inactive() -> str:
    player = shown_player()
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])
    return card_url(player.public_code)


def _deleted() -> str:
    player = shown_player()
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})
    delete_account(player.account, actor=player.account)
    return card_url(player.public_code)


def _rated() -> Player:
    player: Player = PlayerFactory.create()
    add_rating(player)
    return player


def _code_row(application: PartnerApplication, player: Player, scope: str) -> None:
    """An authorization code the app has not exchanged yet."""
    get_grant_model().objects.create(
        user=player.account,
        application=application,
        code="made-up-code",
        code_challenge="",
        expires=timezone.now() + timedelta(seconds=60),
        redirect_uri=LINKING_REDIRECT_URI,
        scope=scope,
    )


def _not_linked() -> str:
    return card_url(_rated().public_code)


def _linked_another_app_only() -> str:
    other = linking_application(card_origins="https://other.example.org")
    return card_url(link(_rated(), other).public_code)


def _linked_without_ratings() -> str:
    scope = "eligibility:read profile:read"
    return card_url(link(_rated(), scope=scope).public_code)


def _organizer_link_only() -> str:
    player = _rated()
    PlatformPlayerLink.objects.create(
        application=card_app(),
        platform_player_id="made-up-member-1",
        player=player,
        source=LinkSource.ORGANIZER_CONFIRMED,
        confirmed_at=timezone.now(),
        organizer=OrganizerFactory.create(),
        confirmed_by=UserFactory.create(),
    )
    return card_url(player.public_code)


def _own_platform_link_only() -> str:
    player = _rated()
    _oauth_link(card_app(), player)
    return card_url(player.public_code)


def _client_credentials_token_only() -> str:
    _token_row(card_app(), None)
    return card_url(_rated().public_code)


def _expired_player_token_only() -> str:
    player = _rated()
    _token_row(card_app(), player.account, expires_in=timedelta(seconds=-1))
    return card_url(player.public_code)


def _app_removed_by_the_player() -> str:
    player = shown_player()
    _token_row(card_app(), player.account, with_refresh=True)
    revoke_linked_app(player.account, card_app().client_id)
    return card_url(player.public_code)


# Every reason a token of a sound application shows nothing.
HIDDEN = (
    _unknown,
    _malformed_code,
    _code_of_another_type,
    _under_13,
    _no_birth_year,
    _no_birth_month,
    _inactive,
    _deleted,
    _not_linked,
    _linked_another_app_only,
    _linked_without_ratings,
    _organizer_link_only,
    _own_platform_link_only,
    _client_credentials_token_only,
    _expired_player_token_only,
    _app_removed_by_the_player,
)


def _suspended() -> str:
    url = _shown_url()
    _set_app(suspended_at=timezone.now())
    return url


def _linking_withdrawn() -> str:
    url = _shown_url()
    _set_app(linking_approved_at=None, linking_approved_by=None)
    return url


def _narrower_scope_set() -> str:
    url = _shown_url()
    _set_app(scope_set=ScopeSet.RESULTS_ONLY)
    return url


def _revoked() -> str:
    url = _shown_url()
    _set_app(
        revoked_at=timezone.now(),
        approved_at=None,
        approved_by=None,
        scope_set=ScopeSet.NONE,
        linking_approved_at=None,
        linking_approved_by=None,
    )
    return url


def _public_client() -> str:
    url = _shown_url()
    _set_app(client_type=PartnerApplication.CLIENT_PUBLIC)
    return url


def _sandbox_app_outside_a_sandbox() -> str:
    url = _shown_url()
    _set_app(is_sandbox=True)
    return url


# Every reason an application shows no card at all.
APP_HIDDEN = (
    _suspended,
    _linking_withdrawn,
    _narrower_scope_set,
    _revoked,
    _public_client,
    _sandbox_app_outside_a_sandbox,
)


def _seen(
    url: str, headers: dict[str, str] = IFRAME
) -> tuple[int, dict[str, str], bytes]:
    response: HttpResponseBase = Client().get(url, headers=headers)
    kept = {
        name: value
        for name, value in response.headers.items()
        if name not in PER_REQUEST
    }
    return response.status_code, kept, getattr(response, "content", b"")


def _queries(url: str, headers: dict[str, str] = IFRAME) -> list[str]:
    """The statements a card runs, without their values."""
    with CaptureQueriesContext(connection) as captured:
        Client().get(url, headers=headers)
    return [_shape(query["sql"]) for query in captured]


def _shape(sql: str) -> str:
    # The values are literals in the captured text.
    return re.sub(r"'[^']*'(::\w+)?|\b\d+\b", "?", sql)


def _expired_url(monkeypatch: pytest.MonkeyPatch, code: str) -> str:
    made = time.time() - RATING_CARD_URL_SECONDS - 1
    with monkeypatch.context() as patch:
        patch.setattr(CLOCK, lambda: made)
        return card_url(code)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
def test_every_hidden_player_gets_the_same_answer(theme: str, size: str) -> None:
    answers = {
        case.__name__: _seen(case() + f"?theme={theme}&size={size}") for case in HIDDEN
    }

    neutral = answers["_unknown"]
    assert neutral[0] == 200
    assert b"Rating not available" in neutral[2]
    assert f"frame-ancestors {ORIGIN}" in neutral[1]["Content-Security-Policy"]
    assert answers == dict.fromkeys(answers, neutral)


def test_every_hidden_player_runs_the_same_queries() -> None:
    urls = {case.__name__: case() for case in HIDDEN}

    seen = {name: _queries(url) for name, url in urls.items()}

    # The application, the player, and what the player allowed the app.
    assert len(seen["_unknown"]) == 3
    assert seen == dict.fromkeys(seen, seen["_unknown"])


@pytest.mark.parametrize("case", APP_HIDDEN)
def test_an_application_that_may_not_show_cards_gives_the_same_answer(
    case: Callable[[], str],
) -> None:
    neutral, queries = _seen(_unknown()), _queries(_unknown())

    url = case()

    assert _seen(url) == neutral
    assert _queries(url) == queries


@pytest.mark.parametrize("dest", ["document", "frame", "embed", "object", "empty", ""])
def test_only_an_iframe_shows_a_rating(dest: str) -> None:
    url, unknown = _shown_url(), _unknown()
    headers = {"Sec-Fetch-Dest": dest}

    assert b"3.51" in _seen(url)[2]
    assert _seen(url, headers) == _seen(unknown)
    assert _queries(url, headers) == _queries(unknown)


def test_a_browser_that_does_not_say_where_it_shows_the_card_is_let_through() -> None:
    assert b"3.51" in _seen(_shown_url(), {})[2]


def test_an_expired_address_is_neutral_and_still_framed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = shown_player().public_code
    unknown = _unknown()

    expired = _expired_url(monkeypatch, code)

    assert _seen(expired) == _seen(unknown)
    assert _queries(expired) == _queries(unknown)


def test_an_address_lasts_an_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_800_000_000
    monkeypatch.setattr(CLOCK, lambda: now)
    token = card_token("made-up", "P-1")
    for later, expired in ((0, False), (3600, False), (3601, True)):
        monkeypatch.setattr(CLOCK, lambda later=later: now + later)
        card = read_card_token(token)
        assert card is not None
        assert card.expired is expired


def _tampered() -> str:
    url = _shown_url()
    return url[:-1] + ("A" if url[-1] != "A" else "B")


def _signed_for_something_else() -> str:
    shown_player()
    return path_of(signing.dumps([card_app().client_id, "P-1"], salt="another.use"))


def _signed_shape(payload: object) -> Callable[[], str]:
    return lambda: path_of(signing.dumps(payload, salt=TOKEN_SALT))


@pytest.mark.parametrize(
    "case",
    [
        _tampered,
        _signed_for_something_else,
        lambda: path_of("zzz"),
        lambda: path_of(":"),
        lambda: path_of("::"),
        lambda: path_of("%00"),
        lambda: path_of("%C3%A9:1:x"),
        lambda: path_of("A" * 6000),
        _signed_shape("made-up-card-client"),
        _signed_shape({"client_id": "made-up-card-client"}),
        _signed_shape(["made-up-card-client"]),
        _signed_shape(["made-up-card-client", 7]),
        _signed_shape([None, "P-1"]),
        _signed_shape(["a\x00b", "P-1"]),
    ],
)
def test_a_bad_address_is_neutral_no_site_may_frame_it_and_it_runs_no_query(
    case: Callable[[], str],
) -> None:
    url = case()

    status, headers, body = _seen(url)

    assert status == 200
    assert body == _seen(_unknown())[2]
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert _queries(url) == []


def test_a_deleted_applications_address_is_framed_nowhere() -> None:
    player = link(_rated())
    url = card_url(player.public_code)
    bad = _seen(path_of("zzz"))

    LinkConsent.objects.all().delete()
    card_app().delete()

    assert _seen(url) == bad


def test_the_longest_client_id_still_fits_a_token() -> None:
    client_id = "\U0001f3d3" * 255

    token = card_token(client_id, generate(CodeType.PLAYER))

    card = read_card_token(token)
    assert card is not None
    assert card.client_id == client_id
    assert len(token) <= TOKEN_MAX_LENGTH < 8000


def test_a_key_rotation_keeps_old_addresses_working() -> None:
    url = _shown_url()

    with override_settings(SECRET_KEY="made-up-new-key" * 4):
        assert b"3.51" not in _seen(url)[2]
    with override_settings(
        SECRET_KEY="made-up-new-key" * 4,
        SECRET_KEY_FALLBACKS=[settings.SECRET_KEY],
    ):
        assert b"3.51" in _seen(url)[2]


def test_the_neutral_card_never_repeats_the_code() -> None:
    player = _rated()

    assert player.public_code.encode() not in _seen(card_url(player.public_code))[2]


def test_a_shown_player_gets_the_same_headers_as_a_hidden_one() -> None:
    shown = _seen(_shown_url())
    hidden = _seen(_unknown())

    assert shown[2] != hidden[2]
    assert {**shown[1], "Content-Length": ""} == {**hidden[1], "Content-Length": ""}


def test_a_shown_card_runs_one_more_query_and_reads_no_name() -> None:
    player = shown_player()
    add_rating(player, RatingFormat.SINGLES)
    url = card_url(player.public_code)

    with CaptureQueriesContext(connection) as captured:
        assert b"3.51" in Client().get(url).content

    assert len(captured) == 4
    for column in ("first_name", "last_name", "gender_division", "email"):
        assert not [query for query in captured if column in query["sql"]]


def test_a_player_aged_13_to_17_is_shown_like_an_adult() -> None:
    player = shown_player(minor=True)

    assert b"3.51" in _seen(card_url(player.public_code))[2]


def test_the_age_is_judged_on_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    # Born January 2009: 13 from 31 January 2022 at UTC-12.
    player = _rated()
    player.birth_year, player.birth_month = 2009, 1
    player.save(update_fields=["birth_year", "birth_month"])
    link(player)
    url = card_url(player.public_code)
    for moment, shown in (
        (datetime(2022, 1, 31, 11, 59, tzinfo=UTC), False),
        (datetime(2022, 1, 31, 12, tzinfo=UTC), True),
    ):
        monkeypatch.setattr(timezone, "now", lambda moment=moment: moment)
        assert (b"3.51" in _seen(url)[2]) is shown


@pytest.mark.parametrize("how", ["token", "refresh_token", "code"])
def test_a_live_token_or_code_alone_links_the_app(how: str) -> None:
    # A consent page from before the current linking approval stores no
    # Link Consent (ADR 0116).
    player = _rated()
    if how == "code":
        _code_row(card_app(), player, "profile:read ratings:read")
    else:
        _token_row(
            card_app(),
            player.account,
            scope="profile:read ratings:read",
            expires_in=timedelta(hours=1 if how == "token" else -1),
            with_refresh=how == "refresh_token",
        )

    assert b"3.51" in _seen(card_url(player.public_code))[2]


def test_removing_the_app_hides_the_next_card() -> None:
    player = shown_player()
    url = card_url(player.public_code)
    assert b"3.51" in _seen(url)[2]

    revoke_linked_app(player.account, card_app().client_id)

    assert _seen(url) == _seen(_unknown())


def test_the_scopes_are_the_union_for_that_one_pair() -> None:
    app, other = card_app(), linking_application()
    player = link(_rated(), app, "profile:read")
    _token_row(app, player.account, scope="ratings:read")
    _code_row(app, player, "eligibility:read")
    _token_row(other, _rated().account, scope="ratings:read")
    _token_row(app, None, scope="matches:write")

    assert linked_app_scopes(player.account_id, app.pk) == {
        "profile:read",
        "ratings:read",
        "eligibility:read",
    }
    assert linked_app_scopes(player.account_id, other.pk) == frozenset()


def test_no_account_never_matches_a_token_with_no_account() -> None:
    app = card_app()
    _token_row(app, None, scope="ratings:read")

    with CaptureQueriesContext(connection) as captured:
        assert linked_app_scopes(None, app.pk) == frozenset()

    assert len(captured) == 1


def test_only_get_and_head_are_answered() -> None:
    url = _shown_url()
    client = Client(enforce_csrf_checks=True)

    head = client.head(url)
    assert head.status_code == 200
    assert head.content == b""
    for method in ("post", "put", "patch", "delete", "options"):
        response = getattr(client, method)(url)
        assert response.status_code == 405
        assert response["Allow"] == "GET, HEAD"
        assert response["X-Frame-Options"] == "DENY"


def test_judging_the_applications_scopes_reads_nothing_more() -> None:
    """The card loads only some columns: each one the scope rules read must
    be among them, or every card would query the application again."""
    stored = linking_application()
    application = card_application(stored.client_id)
    assert application is not None

    with CaptureQueriesContext(connection) as captured:
        assert linking_scopes_for(application)
        assert scopes_for(application)

    assert len(captured) == 0
