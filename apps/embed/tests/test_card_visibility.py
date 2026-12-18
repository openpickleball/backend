"""Who the public rating card shows (issue #96, ADR 0140).

Everyone else gets one neutral card: the same body, status, and headers,
whatever the reason, so the card never tells a minor, an opted-out player,
and an unknown code apart. Made-up data only.
"""

from datetime import UTC, datetime
from urllib.parse import quote

import pytest
from django.db import connection
from django.http import HttpResponseBase
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.embed.tests.cards import (
    SIZES,
    THEMES,
    add_rating,
    card_url,
    shown_player,
    turn_card_on,
)
from apps.matches.models import RatingFormat, Team
from apps.players.models import GenderDivision, Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

# Set anew on every request.
PER_REQUEST = {"X-Request-ID"}


def _unknown() -> str:
    return generate(CodeType.PLAYER)


def _malformed() -> str:
    return "zzz"


def _control_characters() -> str:
    return quote("P-\x00\n<b>")


def _too_long() -> str:
    return "P" * 500


def _other_type() -> str:
    return generate(CodeType.CLUB)


def _opted_out() -> str:
    player = PlayerFactory.create()
    add_rating(player)
    return str(player.public_code)


def _minor() -> str:
    return str(shown_player(minor=True).public_code)


def _no_birth_year() -> str:
    player = shown_player()
    Player.objects.filter(pk=player.pk).update(birth_year=None)
    return str(player.public_code)


def _no_birth_month() -> str:
    player = shown_player()
    Player.objects.filter(pk=player.pk).update(birth_month=None)
    return str(player.public_code)


def _inactive() -> str:
    player = shown_player()
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])
    return str(player.public_code)


def _deleted() -> str:
    player = shown_player()
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})
    delete_account(player.account, actor=player.account)
    return str(player.public_code)


def _unrated() -> str:
    return str(turn_card_on(PlayerFactory.create()).public_code)


def _only_a_category() -> str:
    player = turn_card_on(PlayerFactory.create(gender_division=GenderDivision.MENS))
    add_rating(player, RatingFormat.DOUBLES_MEN)
    return str(player.public_code)


def _no_privacy_row() -> str:
    player = shown_player()
    PlayerPrivacy.objects.filter(player=player).delete()
    return str(player.public_code)


HIDDEN = (
    _unknown,
    _malformed,
    _control_characters,
    _too_long,
    _other_type,
    _opted_out,
    _minor,
    _no_birth_year,
    _no_birth_month,
    _inactive,
    _deleted,
    _unrated,
    _only_a_category,
    _no_privacy_row,
)


def _seen(response: HttpResponseBase) -> tuple[int, dict[str, str], bytes]:
    headers = {
        name: value
        for name, value in response.headers.items()
        if name not in PER_REQUEST
    }
    return response.status_code, headers, getattr(response, "content", b"")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
def test_every_hidden_player_gets_the_same_answer(theme: str, size: str) -> None:
    answers = {
        case.__name__: _seen(
            Client().get(card_url(case()) + f"?theme={theme}&size={size}")
        )
        for case in HIDDEN
    }

    neutral = answers["_unknown"]
    assert neutral[0] == 200
    assert b"Rating not available" in neutral[2]
    assert answers == dict.fromkeys(answers, neutral)


def test_the_neutral_card_never_repeats_the_code() -> None:
    for code in (_unknown(), _opted_out(), _minor(), "made-up-code"):
        body = Client().get(card_url(code)).content.decode()
        assert code not in body


def test_a_shown_player_gets_the_same_headers_as_a_hidden_one() -> None:
    shown = _seen(Client().get(card_url(shown_player().public_code)))
    hidden = _seen(Client().get(card_url(_unknown())))

    assert shown[2] != hidden[2]
    assert {
        name: value for name, value in shown[1].items() if name != "Content-Length"
    } == {name: value for name, value in hidden[1].items() if name != "Content-Length"}


def test_an_unknown_and_an_opted_out_code_run_the_same_queries() -> None:
    def queries(code: str) -> list[str]:
        with CaptureQueriesContext(connection) as captured:
            Client().get(card_url(code))
        return [query["sql"].replace(code, "CODE") for query in captured]

    unknown = queries(_unknown())

    assert len(unknown) == 1
    assert queries(_opted_out()) == unknown


def test_a_shown_card_runs_two_queries() -> None:
    player = shown_player()
    add_rating(player, RatingFormat.SINGLES)

    with CaptureQueriesContext(connection) as captured:
        Client().get(card_url(player.public_code))

    assert len(captured) == 2


def test_turning_the_setting_off_hides_the_next_card() -> None:
    player = shown_player()
    assert b"3.51" in Client().get(card_url(player.public_code)).content

    PlayerPrivacy.objects.filter(player=player).update(public_card=False)

    body = Client().get(card_url(player.public_code)).content
    assert b"3.51" not in body
    assert b"Rating not available" in body


def test_the_age_is_judged_on_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    # Born January 2009: 18 from 31 January 2027 at UTC-12.
    player = shown_player(birth_year=2009, birth_month=1)
    for moment, shown in (
        (datetime(2027, 1, 31, 11, 59, tzinfo=UTC), False),
        (datetime(2027, 1, 31, 12, tzinfo=UTC), True),
    ):
        monkeypatch.setattr(timezone, "now", lambda moment=moment: moment)
        body = Client().get(card_url(player.public_code)).content
        assert (b"3.51" in body) is shown


def test_only_get_and_head_are_answered() -> None:
    url = card_url(shown_player().public_code)
    client = Client(enforce_csrf_checks=False)

    head = client.head(url)
    assert head.status_code == 200
    assert head.content == b""
    for method in ("post", "put", "patch", "delete", "options"):
        response = getattr(client, method)(url)
        assert response.status_code == 405
        assert response["Allow"] == "GET, HEAD"
