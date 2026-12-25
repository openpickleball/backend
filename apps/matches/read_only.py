"""A block that can only read (#296, ADR 0092).

The checks that answer what a submission would do, and record nothing, run
in it: the partner bulk check (``apps.matches.partner_submissions``) and the
results file preview (``apps.matches.results_files``, #760).
"""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection, transaction


@contextmanager
def read_only() -> Iterator[None]:
    """A block whose queries run in a read-only transaction, always
    rolled back.

    Postgres refuses any write in it, and any row lock (``FOR UPDATE``,
    ``FOR SHARE``). It does not refuse an advisory lock
    (``pg_advisory_xact_lock``): keep those out of the block's callers.
    The setting ends with the block's transaction or savepoint. The
    block is also always rolled back, so even a write the setting missed
    could never be kept. Nothing in it was written, so the rollback
    undoes nothing.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL transaction_read_only = on")
        try:
            yield
        finally:
            transaction.set_rollback(True)
