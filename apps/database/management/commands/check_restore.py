"""Check a restored database before trusting it (issue #67, ADR 0089).

Run against the default connection, so point DATABASE_URL at the restored
copy (the restore runbook, docs/runbooks/restore.md, says how). It checks:

- migrations: every migration in the code is applied, and the database
  records none the code lacks.
- tables: every concrete managed model's table exists, many-to-many
  tables included.
- audit triggers: the audit log's append-only triggers exist on
  ``audit_auditevent``, are enabled, and call ``audit_auditevent_append_only``.
- nonempty TABLE (``--nonempty``, repeatable): that table has a row.

It prints each model table's row count, never a row. It reads only, and
fails with every failed check named.
"""

from typing import Any

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations.loader import MigrationLoader

AUDIT_TABLE = "audit_auditevent"
AUDIT_FUNCTION = "audit_auditevent_append_only"
AUDIT_TRIGGERS = ("audit_auditevent_no_update_delete", "audit_auditevent_no_truncate")
# pg_trigger.tgenabled: O fires in the usual (origin) mode, A always.
# D is disabled; R fires only in replica mode, so not for the app.
ENABLED = ("O", "A")


def model_tables() -> list[str]:
    """Every concrete managed model's table, auto-created ones included."""
    tables = {
        model._meta.db_table
        for model in apps.get_models(include_auto_created=True)
        if model._meta.managed and not model._meta.proxy and not model._meta.swapped
    }
    return sorted(tables)


def migrations_ok(connection: BaseDatabaseWrapper) -> bool:
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    applied = set(loader.applied_migrations)
    in_code = set(loader.graph.nodes)
    known = in_code | set(loader.disk_migrations)
    unapplied = in_code - applied
    unknown = applied - known
    return not unapplied and not unknown


def audit_triggers_ok(connection: BaseDatabaseWrapper) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT t.tgname, t.tgenabled, p.proname "
            "FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_proc p ON p.oid = t.tgfoid "
            "WHERE n.nspname = current_schema() AND c.relname = %s "
            "AND NOT t.tgisinternal",
            [AUDIT_TABLE],
        )
        found = {name: (enabled, function) for name, enabled, function in cursor}
    return all(
        name in found and found[name][0] in ENABLED and found[name][1] == AUDIT_FUNCTION
        for name in AUDIT_TRIGGERS
    )


class Command(BaseCommand):
    help = "Check a restored database: migrations, tables, audit triggers, counts."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--nonempty",
            action="append",
            default=[],
            metavar="TABLE",
            help="Fail when this model table has no rows. Repeatable.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        connection = connections[DEFAULT_DB_ALIAS]
        failed: list[str] = []

        def report(name: str, ok: bool) -> None:
            self.stdout.write(f"{name}: {'ok' if ok else 'FAILED'}")
            if not ok:
                failed.append(name)

        report("migrations", migrations_ok(connection))

        expected = model_tables()
        existing = set(connection.introspection.table_names())
        present = [table for table in expected if table in existing]
        report("tables", len(present) == len(expected))
        report("audit triggers", audit_triggers_ok(connection))

        counts: dict[str, int] = {}
        with connection.cursor() as cursor:
            for table in present:
                cursor.execute(
                    f"SELECT count(*) FROM {connection.ops.quote_name(table)}"  # noqa: S608 - table names from the models, quoted
                )
                row = cursor.fetchone()
                counts[table] = int(row[0]) if row else 0
                self.stdout.write(f"{table} {counts[table]}")

        for table in options["nonempty"]:
            report(f"nonempty {table}", counts.get(table, 0) > 0)

        if failed:
            raise CommandError("check_restore failed: " + ", ".join(failed))
