"""Audit Events for rows that grant access or consent (#158, ADR 0033).

Organizer Members, Club Roles, Club Organizer Grants, Organizer
Application Grants, and Club Application Grants (#556) decide who may
submit counted matches, and whom one may name (CLAUDE.md, hard rule 8).
Their models inherit ``AuditedAccessModel``, which names their actions
and their ``audit_values()``. The admin, and any service that changes
these rows, changes them only through the functions here, passing the
acting Account explicitly:

- ``save_access_row()`` saves one row and records an add or a change in
  the same transaction, with an optional ``reason`` (a moderator ending
  New Member Holds, #232). A save that changes nothing records nothing,
  and a save that raises records nothing.
- ``delete_access_row()`` records one row's removal, then deletes it.
- ``lock_access_rows()`` locks, in one order, what several of these saves
  or deletes in one transaction lock. Call it before the first of them.
- ``record_cascaded_removals()`` records a removal for every access row a
  delete of other rows (a Club, an Organizer, a Partner Application, an
  Account) will cascade to. Call it in the delete's transaction, just
  before the delete.

After recording an add, a change, or a removal, ``save_access_row`` and
``delete_access_row`` call the model's ``access_changed``, which carries
out what the change means for other rows (an application is suspended when
its owner stops being an admin, ADR 0185). It is part of the change: if it
fails, the change fails too. ``record_cascaded_removals`` does not call
it.

Then ``save_access_row`` and
``delete_access_row`` call the row's ``access_notice``, which schedules
the security notice to the other admins (#232, ``apps.clubs.notices``).
A caller that tells them itself about all it removes (a close of an
Organizer, #889) passes ``notify=False`` to ``delete_access_row``.
``record_cascaded_removals`` sends none: the parent row is going.

A plain ORM save or delete, a cascade outside these functions, and raw
writes (``bulk_create``, ``QuerySet.update``, ``bulk_update``, raw SQL,
``loaddata``) record nothing. ``before`` and ``after`` hold roles, OPEN
Codes, Account row ids, and client ids, never an email or an Organizer's
name.
"""

import logging
from collections.abc import Iterable
from typing import Any, ClassVar, Literal, Self

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser
from django.db import models, router, transaction
from django.db.models.deletion import Collector, ProtectedError, RestrictedError

from apps.audit.models import AuditAction

Actor = AbstractBaseUser | AnonymousUser | None
AccessChange = Literal["add", "change", "remove"]
logger = logging.getLogger(__name__)


class AuditedAccessModel(models.Model):
    """A row whose adds, changes, and removals are audited (see module)."""

    AUDIT_ADD: ClassVar[AuditAction]
    AUDIT_CHANGE: ClassVar[AuditAction]
    AUDIT_REMOVE: ClassVar[AuditAction]
    # Passed to select_related when the stored row is read.
    AUDIT_RELATED: ClassVar[tuple[str, ...]] = ()
    # Foreign keys whose rows a save or a delete locks before the row
    # itself, in the order the model's own save and the parent's delete
    # lock them.
    AUDIT_LOCK_FIRST: ClassVar[tuple[str, ...]] = ()
    # Whether a save that moves the row to another parent locks the stored
    # one too, for a model whose access_changed locks rows of that parent.
    AUDIT_LOCK_STORED: ClassVar[bool] = False

    class Meta:
        abstract = True

    def audit_values(self) -> dict[str, Any]:
        """The values ``before`` and ``after`` hold. Never an identifying
        personal data field's value (ADR 0009).
        """
        raise NotImplementedError

    @classmethod
    def access_changed(
        cls, before: Self | None, after: Self | None, *, actor: "Actor"
    ) -> None:
        """Carry out what a recorded add, change, or removal means for
        other rows (ADR 0185). Nothing by default.

        ``before`` is the stored row as it was, None for an add, and
        ``after`` as it is now, None for a removal. Called inside the
        change's transaction, after its Audit Event and before its notice.
        An error here fails the change.
        """

    def access_notice(
        self,
        change: AccessChange,
        *,
        actor: "Actor",
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        """Schedule the security notice for a recorded add, change, or
        removal (#232). Nothing by default. Called inside the change's
        transaction, after its Audit Event; ``before`` and ``after`` are
        the event's values."""


def save_access_row(row: AuditedAccessModel, *, actor: Actor, reason: str = "") -> None:
    """Save ``row`` and record its add or change with ``actor``, and
    ``reason`` when given (a moderator's, #232)."""
    with transaction.atomic():
        _lock_parents(row)
        stored = _stored(row, lock=True)
        before = None if stored is None else stored.audit_values()
        row.save()
        saved = _stored(row, lock=False)
        if saved is None:
            raise RuntimeError("The saved row could not be read back.")
        after = saved.audit_values()
        if before is None:
            _record(
                saved, saved.AUDIT_ADD, actor, before=None, after=after, reason=reason
            )
            type(saved).access_changed(None, saved, actor=actor)
            _notify(saved, "add", actor, before=None, after=after)
        elif before != after:
            _record(
                saved,
                saved.AUDIT_CHANGE,
                actor,
                before=before,
                after=after,
                reason=reason,
            )
            type(saved).access_changed(stored, saved, actor=actor)
            _notify(saved, "change", actor, before=before, after=after)


def delete_access_row(
    row: AuditedAccessModel, *, actor: Actor, notify: bool = True
) -> None:
    """Record ``row``'s removal with ``actor``, then delete it.

    A row already gone records nothing and deletes nothing. ``notify``
    False skips the row's own security notice, never its Audit Event: only
    for a caller that sends one notice for all it removes.
    """
    with transaction.atomic():
        _lock_parents(row)
        stored = _stored(row, lock=True)
        if stored is None:
            return
        _record_removal(stored, actor)
        type(stored).access_changed(stored, None, actor=actor)
        if notify:
            _notify(stored, "remove", actor, before=stored.audit_values(), after=None)
        row.delete()


def record_cascaded_removals(
    objs: Iterable[models.Model] | models.QuerySet[Any], *, actor: Actor
) -> None:
    """Record a removal for each access row deleting ``objs`` would remove.

    Call it inside the delete's transaction, just before the delete. It
    collects the delete as Django will run it, so the rows it records are
    the rows that go, ``objs`` themselves included when they are access
    rows. A delete Django would refuse (a protected or restricted link)
    records nothing here; the delete itself then raises.

    When the delete removes ``actor``'s own Account, every event it
    records has no actor, the other selected Accounts' rows included: an
    event naming a deleted Account fails the delete at commit.
    """
    rows = list(objs)
    if not rows:
        return
    model = type(rows[0])
    using = router.db_for_write(model)
    # Lock the deleted rows first, as their own deletes do (Organizer).
    list(
        model._base_manager.using(using)
        .select_for_update()
        .filter(pk__in=[row.pk for row in rows])
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    try:
        collector = _collect(rows, using)
        # Lock every row the delete cascades through, then collect again:
        # a row added under one of them before the lock is found now, and
        # one added after it waits until the delete commits.
        for deleted_model, deleted in sorted(
            collector.data.items(), key=lambda item: item[0]._meta.label
        ):
            list(
                deleted_model._base_manager.using(using)
                .select_for_update()
                .filter(pk__in=[i.pk for i in deleted])
                .order_by("pk")
                .values_list("pk", flat=True)
            )
        collector = _collect(rows, using)
    except (ProtectedError, RestrictedError):
        return
    actor = _actor_unless_deleted(actor, collector)
    for collected_model, instances in sorted(
        _access_rows(collector).items(), key=lambda item: item[0]._meta.label
    ):
        for pk in sorted(instances):
            stored = _stored_by_pk(collected_model, pk, lock=True)
            if stored is not None:
                _record_removal(stored, actor)


def _collect(rows: list[models.Model], using: str) -> Collector:
    collector = Collector(using=using, origin=rows[0])
    collector.collect(rows)
    return collector


def _access_rows(
    collector: Collector,
) -> dict[type[AuditedAccessModel], set[Any]]:
    """The primary keys of the access rows the collected delete removes."""
    found: dict[type[AuditedAccessModel], set[Any]] = {}
    for model, instances in collector.data.items():
        if issubclass(model, AuditedAccessModel):
            found.setdefault(model, set()).update(i.pk for i in instances)
    for queryset in collector.fast_deletes:
        if issubclass(queryset.model, AuditedAccessModel):
            found.setdefault(queryset.model, set()).update(
                queryset.values_list("pk", flat=True)
            )
    return found


def _actor_unless_deleted(actor: Actor, collector: Collector) -> Actor:
    if actor is None or not actor.is_authenticated:
        return actor
    account_model = get_user_model()
    deleted = {i.pk for i in collector.data.get(account_model, ())}
    return None if actor.pk in deleted else actor


def lock_access_rows[M: AuditedAccessModel](model: type[M], rows: Iterable[M]) -> None:
    """Lock all that saving or deleting ``rows`` of ``model``, one after the
    other, locks of its own: every parent first, then every stored row, each
    kind by id.

    Call it in the transaction, before the first save or delete of more
    than one row. Account deletion takes the same rows in the same order, so
    neither stops the other.
    """
    rows = list(rows)
    _lock_parents_of(model, rows)
    list(
        model._base_manager.select_for_update(of=("self",))
        .filter(pk__in=[row.pk for row in rows if row.pk is not None])
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _lock_parents(row: AuditedAccessModel) -> None:
    _lock_parents_of(type(row), [row])


def _lock_parents_of[M: AuditedAccessModel](model: type[M], rows: list[M]) -> None:
    """Lock the rows ``AUDIT_LOCK_FIRST`` names before ``rows`` themselves:
    the ones ``rows`` name now and, with ``AUDIT_LOCK_STORED``, the ones
    their stored rows name. One kind at a time, by id."""
    stored = model._base_manager.filter(
        pk__in=[row.pk for row in rows if row.pk is not None]
    )
    for name in model.AUDIT_LOCK_FIRST:
        field = model._meta.get_field(name)
        assert isinstance(field, models.ForeignKey)  # noqa: S101 - for mypy: AUDIT_LOCK_FIRST names foreign keys
        parents = {getattr(row, field.attname) for row in rows}
        if model.AUDIT_LOCK_STORED:
            parents.update(stored.values_list(field.attname, flat=True))
        list(
            field.related_model._base_manager.select_for_update()
            .filter(pk__in=parents - {None})
            .order_by("pk")
            .values_list("pk", flat=True)
        )


def _stored[M: AuditedAccessModel](row: M, *, lock: bool) -> M | None:
    """The stored row for ``row``'s primary key, or None."""
    if row.pk is None:
        return None
    return _stored_by_pk(type(row), row.pk, lock=lock)


def _stored_by_pk[M: AuditedAccessModel](
    model: type[M], pk: Any, *, lock: bool
) -> M | None:
    rows = model._base_manager.select_related(*model.AUDIT_RELATED)
    if lock:
        rows = rows.select_for_update(of=("self",))
    stored: M | None = rows.filter(pk=pk).first()
    return stored


def _notify(
    row: AuditedAccessModel,
    change: AccessChange,
    actor: Actor,
    *,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    """Run the row's ``access_notice``. A failure is logged with the row's
    id and the error class only, and never fails the change."""
    try:
        # A savepoint, so a database error in the hook rolls back only the
        # hook and leaves the change's transaction usable.
        with transaction.atomic():
            row.access_notice(change, actor=actor, before=before, after=after)
    except Exception as exc:
        # The broad catch is safe: the hook only builds plain values and
        # registers an on_commit callback; a notice is never worth failing
        # the change over.
        logger.warning(
            "Could not schedule a security notice for %s %s (%s).",
            row._meta.label,
            row.pk,
            type(exc).__name__,
        )


def _record_removal(stored: AuditedAccessModel, actor: Actor) -> None:
    _record(
        stored, stored.AUDIT_REMOVE, actor, before=stored.audit_values(), after=None
    )


def _record(
    target: AuditedAccessModel,
    action: AuditAction,
    actor: Actor,
    *,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    reason: str = "",
) -> None:
    # Imported here: apps.audit.services imports django-oauth-toolkit's
    # models, which must not load while the models that use this module do.
    from apps.audit.services import record_event

    record_event(
        action=action,
        target=target,
        actor=actor,
        before=before,
        after=after,
        reason=reason,
    )
