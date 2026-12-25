"""migrate, on the direct connection when DIRECT_DATABASE_URL is set (ADR 0038).

When DIRECT_DATABASE_URL is set, settings add a ``direct`` database
alias. A schema change should not go through a pool in
transaction mode. So ``manage.py migrate`` from the command line (the
deploy job), with ``--database`` not given, points the ``default``
connection at the direct database for its own process, then migrates
``default``. Every migration, data migration, and post_migrate handler
that uses the default alias then runs on the direct connection, with no
edits to any migration.

An in-process ``call_command("migrate")`` never rebinds: in a test run's
parallel workers the direct alias is not mirrored, and the rebind is
never undone. It migrates ``default``, or the ``--database`` it names.
An explicit ``--database`` is honored as given too: ``--database
default`` by hand goes through the pool. In pooled mode
(``settings.DATABASE_POOLED``) with no ``direct`` alias, ``manage.py
migrate`` with ``--database`` not given refuses to run: it would go
through the pool as the runtime user (#103, ADR 0087). Without a pool
there is no ``direct`` alias and nothing changes.
"""

import copy
from typing import Any

from django.conf import settings
from django.core.management.base import CommandError, CommandParser
from django.core.management.commands import migrate
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.utils import ConnectionHandler

DIRECT_ALIAS = "direct"


def rebinds_default(database: str | None) -> bool:
    """Whether migrate points default at the direct database first."""
    return database is None and DIRECT_ALIAS in settings.DATABASES


def refuses_pool(database: str | None) -> bool:
    """Whether migrate would run through the pool with no direct alias."""
    return (
        database is None
        and bool(getattr(settings, "DATABASE_POOLED", False))
        and DIRECT_ALIAS not in settings.DATABASES
    )


def point_default_at_direct(handler: ConnectionHandler = connections) -> None:
    """Make the default alias connect to the direct database in this process.

    The default connection is closed and its cached wrapper dropped, so the
    next access builds one from the direct alias's settings. Default keeps
    its own TEST settings.
    """
    handler[DEFAULT_DB_ALIAS].close()
    rebound = copy.deepcopy(handler.settings[DIRECT_ALIAS])
    rebound["TEST"] = copy.deepcopy(handler.settings[DEFAULT_DB_ALIAS]["TEST"])
    handler.settings[DEFAULT_DB_ALIAS] = rebound
    del handler[DEFAULT_DB_ALIAS]


class Command(migrate.Command):
    help = (
        f"{migrate.Command.help} When DIRECT_DATABASE_URL is set and "
        "--database is not given, the default database is reached through "
        "DIRECT_DATABASE_URL instead of the pool. In pooled mode without "
        "DIRECT_DATABASE_URL it refuses to run unless --database is given; "
        "--database default goes through the pool on purpose."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        super().add_arguments(parser)
        # None tells "not given" apart from an explicit --database default.
        parser.set_defaults(database=None)

    # True only for manage.py migrate, set in run_from_argv.
    from_command_line = False

    def run_from_argv(self, argv: list[str]) -> None:
        self.from_command_line = True
        super().run_from_argv(argv)

    def execute(self, *args: Any, **options: Any) -> str | None:
        # Before execute's system checks, which connect to the database.
        if self.from_command_line and refuses_pool(options["database"]):
            raise CommandError(
                "DATABASE_POOLED is on but DIRECT_DATABASE_URL is empty, so "
                "migrate would run through the pool. Set DIRECT_DATABASE_URL "
                "to the database itself, or pass --database default to go "
                "through the pool on purpose (see ADR 0038)."
            )
        if self.from_command_line and rebinds_default(options["database"]):
            point_default_at_direct()
        if options["database"] is None:
            options["database"] = DEFAULT_DB_ALIAS
        output: str | None = super().execute(*args, **options)
        return output
