"""A player under 13 who still has birth data gets no platform player ID
in a partner response (#32 review). The link query left out only players
aged 13 to 17. Made-up data only.
"""

from apps.platform_links import services
from apps.platform_links.tests.conftest import PLATFORM_ID, Setup
from apps.players.age import age_limit_date
from apps.players.models import Player


def test_a_player_under_13_with_birth_data_gets_no_platform_id(
    setup: Setup,
) -> None:
    services.create_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        platform_player_id=PLATFORM_ID,
        player_code=setup.player.public_code,
    )
    services.confirm_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        player_code=setup.player.public_code,
        platform_player_id=PLATFORM_ID,
    )
    # A wrong birth year found later: the player is 12. A raw write, since
    # Player.save() refuses an age under 13.
    Player.objects.filter(pk=setup.player.pk).update(
        birth_year=age_limit_date().year - 12, birth_month=1
    )
    player = Player.objects.get(pk=setup.player.pk)

    single = services.shared_platform_player_ids(
        setup.application, setup.organizer.pk, [player]
    )
    batched = services.shared_platform_player_ids_by_organizer(
        setup.application, {setup.organizer.pk: [player]}
    )

    assert single == {}
    assert batched == {}
