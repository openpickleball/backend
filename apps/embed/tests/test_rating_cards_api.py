"""``create_rating_cards``: signed card addresses for an app's server (issue
#717, ADR 0149).

The answer is made from the request and the application alone. It says
nothing about any player: every well-formed OPEN Code gets an address, and
only the card decides who is shown. Made-up data only.
"""

import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from oauth2_provider.models import set_token_value

from apps.embed.cards import read_card_token
from apps.embed.tests.cards import card_app, link, shown_player
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approved_application
from apps.partners.tests.test_linked_apps import _token_row
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.tests.test_partner_ratings import _token

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

URL = "/api/v1/rating-cards"


def _post(raw: str | None, body: Any) -> "Response":
    headers = {} if raw is None else {"Authorization": f"Bearer {raw}"}
    return Client().post(URL, body, content_type="application/json", headers=headers)


def _error(response: "Response") -> dict[str, Any]:
    assert response.status_code == 422
    [error] = response.json()["errors"]
    found: dict[str, Any] = error
    return found


def test_the_address_shows_the_players_card() -> None:
    player = shown_player()

    response = _post(_token(card_app()), {"players": [player.public_code]})

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    body = response.json()
    [card] = body["cards"]
    assert card["player"] == player.public_code
    assert card["url"] == f"http://testserver/embed/v2/cards/{card['card']}"
    shown = Client().get(card["url"], headers={"Sec-Fetch-Dest": "iframe"})
    assert b"3.51" in shown.content
    assert player.public_code.encode() in shown.content


def test_the_answer_says_when_the_addresses_stop_working() -> None:
    before = timezone.now()

    body = _post(_token(card_app()), {"players": [generate(CodeType.PLAYER)]}).json()

    expires = parse_datetime(body["expires_at"])
    assert isinstance(expires, datetime)
    hour = timedelta(hours=1)
    # Whole seconds, and never later than the token's own time.
    assert before + hour - timedelta(seconds=1) <= expires <= timezone.now() + hour


def test_the_address_is_on_the_configured_origin() -> None:
    with override_settings(BACKEND_URL="https://api.example.org"):
        body = _post(
            _token(card_app()), {"players": [generate(CodeType.PLAYER)]}
        ).json()

    [card] = body["cards"]
    assert card["url"] == f"https://api.example.org/embed/v2/cards/{card['card']}"


def test_every_well_formed_code_gets_the_same_kind_of_answer() -> None:
    raw = _token(card_app())
    linked = shown_player().public_code
    hidden = PlayerFactory.create().public_code
    unknown = generate(CodeType.PLAYER)
    codes = [linked, hidden, unknown, linked]

    with CaptureQueriesContext(connection) as captured:
        response = _post(raw, {"players": codes})
    with CaptureQueriesContext(connection) as alone:
        _post(raw, {"players": [unknown]})

    cards = response.json()["cards"]
    assert [card["player"] for card in cards] == codes
    assert {frozenset(card) for card in cards} == {frozenset({"player", "card", "url"})}
    assert len({len(card["card"]) for card in cards}) == 1
    # Nothing about a player is read, one code or many.
    assert len(captured) == len(alone)
    assert not [query for query in captured if "players_" in query["sql"]]


def test_any_spelling_of_a_code_gets_the_canonical_one() -> None:
    code = generate(CodeType.PLAYER)

    body = _post(
        _token(card_app()), {"players": [code.lower().replace("-", "")]}
    ).json()

    assert body["cards"][0]["player"] == code


def test_the_address_names_the_calling_application() -> None:
    other = approved_application(ScopeSet.READ_ONLY)
    code = link(shown_player(), other).public_code

    [card] = _post(_token(other), {"players": [code]}).json()["cards"]

    read = read_card_token(card["card"])
    assert read is not None
    assert (read.client_id, read.code) == (other.client_id, code)


@pytest.mark.parametrize("bad", ["made-up-value", "", 7, None, ["P-1"], "P-\x00"])
def test_a_malformed_code_is_a_422_on_its_field(bad: object) -> None:
    raw = _token(card_app())
    codes = [generate(CodeType.PLAYER), bad]

    with CaptureQueriesContext(connection) as captured:
        response = _post(raw, {"players": codes})

    assert _error(response)["field"] == "body.players.1"
    assert "made-up-value" not in response.content.decode()
    assert not [query for query in captured if "players_" in query["sql"]]


def test_an_organizers_code_is_malformed_here() -> None:
    response = _post(_token(card_app()), {"players": [generate(CodeType.ORGANIZER)]})

    assert _error(response)["field"] == "body.players.0"


@pytest.mark.parametrize("players", [[], ["zzz"] * 101, "P-1", None])
def test_one_to_100_codes(players: object) -> None:
    raw = _token(card_app())

    assert _error(_post(raw, {"players": players}))["field"] == "body.players"
    codes = [generate(CodeType.PLAYER) for _ in range(100)]
    assert len(_post(raw, {"players": codes}).json()["cards"]) == 100


def test_an_unknown_key_is_a_422() -> None:
    response = _post(
        _token(card_app()), {"players": [generate(CodeType.PLAYER)], "x": 1}
    )

    assert _error(response)["field"] == "body.x"


def test_it_needs_the_ratings_scope_and_a_token() -> None:
    body = {"players": [generate(CodeType.PLAYER)]}
    without = _post(_token(card_app(), "matches:read"), body)

    assert without.status_code == 403
    assert without.json()["code"] == "insufficient_scope"
    assert _post(None, body).status_code == 401
    results_only = approved_application(ScopeSet.RESULTS_ONLY)
    assert _post(_token(results_only), body).status_code == 403


def test_a_players_token_is_refused() -> None:
    player = shown_player()
    row = _token_row(card_app(), player.account)
    set_token_value(row, "made-up-player-token")
    row.save()

    response = _post("made-up-player-token", {"players": [player.public_code]})

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
    assert "client credentials" in response.json()["message"]


def test_a_signed_in_account_cannot_use_it(user_client: Client) -> None:
    response = user_client.post(
        URL, {"players": [generate(CodeType.PLAYER)]}, content_type="application/json"
    )

    assert response.status_code == 401


@override_settings(RATING_CARDS_ENABLED=False)
def test_it_answers_while_cards_are_off() -> None:
    player = shown_player()

    [card] = _post(_token(card_app()), {"players": [player.public_code]}).json()[
        "cards"
    ]

    assert b"Rating not available" in Client().get(card["url"]).content


@override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1)
def test_it_spends_the_applications_budget() -> None:
    raw = _token(card_app())
    body = {"players": [generate(CodeType.PLAYER)]}

    assert _post(raw, body).status_code == 200
    assert _post(raw, body).status_code == 429


def test_a_token_is_only_letters_digits_and_the_scripts_other_characters() -> None:
    [card] = _post(_token(card_app()), {"players": [generate(CodeType.PLAYER)]}).json()[
        "cards"
    ]

    assert re.fullmatch(r"[A-Za-z0-9_:-]{1,4200}", card["card"])
