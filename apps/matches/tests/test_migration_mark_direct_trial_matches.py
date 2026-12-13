"""The data migration marks every stored direct match as a trial match
(#557, ADR 0128).

Every application with direct authority is in its trial when the trial
ships, so its stored direct matches are trial matches: released only by a
moderator's release, and never confirmed by a duplicate. No status
changes. The test runs inside the test transaction, which rolls back.
Made-up data only.
"""

from collections.abc import Iterator

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchStatus, MatchType
from apps.matches.tests.factories import MatchFactory, raw_update

pytestmark = pytest.mark.django_db

BEFORE = [("matches", "0026_alter_match_corrects_alter_noticedigestentry_kind")]
AFTER = [("matches", "0028_mark_direct_trial_matches")]


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def test_it_marks_the_direct_matches_and_nothing_else(
    executor: MigrationExecutor,
) -> None:
    direct = {
        status: MatchFactory.create(direct=True, match_type=MatchType.LEAGUE)
        for status in MatchStatus
    }
    for status, match in direct.items():
        raw_update(match, status=status)
    others = [
        MatchFactory.create(),
        MatchFactory.create(by_application=True),
        MatchFactory.create(event=EventFactory.create()),
        MatchFactory.create(by_application=True, event=EventFactory.create()),
    ]
    before = dict(Match.objects.values_list("pk", "status"))
    # Deferred foreign key checks would block the schema changes below.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    executor.migrate(BEFORE)
    executor.loader.build_graph()
    executor.migrate(AFTER)

    marked = dict(Match.objects.values_list("pk", "application_trial"))
    assert marked == {
        **{match.pk: True for match in direct.values()},
        **{match.pk: False for match in others},
    }
    assert dict(Match.objects.values_list("pk", "status")) == before
