"""A rating that comes back after a replay removed it is not a first one.

A replay removes a rating when none of the player's matches count in that
format any more. When one counts again, the email shows the rating the
player has now, and never calls it their first (#58, ADR 0145). Made-up
data only.
"""

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from pytest_django.fixtures import Settings

from apps.ratings.tests.factories import make_history, make_replay
from apps.ratings.tests.notices import replayed, run_notices, verified_player

pytestmark = pytest.mark.django_db


def test_a_rating_that_comes_back_is_not_called_a_first_rating(
    settings: Settings,
) -> None:
    settings.RATING_CHANGE_EMAILS_ENABLED = True
    player = verified_player()
    make_history(player, rating=3.1)
    make_history(player, rating=3.1, kind="removed", replay=make_replay())
    replayed(player, 3.75, matches_played=1)

    run_notices()

    [message] = mail.outbox
    assert isinstance(message, EmailMultiAlternatives)
    html = str(message.alternatives[0][0])
    assert "Doubles\nNow 3.75\n" in message.body
    assert "Now 3.75" in html
    assert "First rating" not in message.body + html
