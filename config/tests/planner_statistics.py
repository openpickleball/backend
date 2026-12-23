"""Keep Postgres's plans for the tests' queries steady (issue #780).

A test rolls its rows back, so autovacuum finds only dead rows in a test
database and records that the table holds 0 rows. The planner then expects
1 row however many a later test adds in its own transaction, and picks
nested loops over full scans. The time of such a query grows with the
square of the rows: one test took 28 minutes, and takes 4 without
autovacuum. When autovacuum comes is chance.

Without it the table files stay large, so the planner expects many rows.
Postgres then compiles a long query to machine code before it runs it
(JIT), which can take far longer than the query itself on the few rows a
test has. So JIT is off too.
"""

from django.db import connection
from django.db.backends.utils import CursorWrapper


def turn_off_autovacuum(cursor: CursorWrapper) -> None:
    """Turn autovacuum off on every ordinary table of the current schema."""
    cursor.execute(
        "SELECT oid::regclass::text FROM pg_class"
        " WHERE relkind = 'r' AND relnamespace = current_schema()::regnamespace"
    )
    # regclass::text quotes a name that needs quotes.
    for (table,) in cursor.fetchall():
        cursor.execute(f"ALTER TABLE {table} SET (autovacuum_enabled = false)")


def turn_off_jit(cursor: CursorWrapper) -> None:
    """Turn JIT off for this connection and for later ones to its database."""
    cursor.execute("SELECT current_database()")
    (database,) = cursor.fetchone()
    name = connection.ops.quote_name(database)
    cursor.execute(f"ALTER DATABASE {name} SET jit = off")
    cursor.execute("SET jit = off")
