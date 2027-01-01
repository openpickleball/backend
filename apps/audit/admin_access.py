"""Admin hooks that audit access rows (#158, ADR 0033).

``AccessAuditAdminMixin`` goes first in the bases of every admin that
saves or deletes an Organizer Member, a Club Role, or a grant, or deletes
a row that cascades to one (a Club, an Organizer, a Partner Application,
an Account). It routes those changes through ``apps.audit.access`` with
``request.user`` as the actor, in the admin's transaction.

A delete of access rows themselves (a grant admin's delete page and its
``delete_selected``) goes through ``delete_access_row``, one row at a
time in pk order, once ``lock_access_rows`` has locked them all, so the Organizer's or Club's other admins get the
security notice, as the self-service removal sends it (#653). A delete of
a parent row records the access rows it cascades to with
``record_cascaded_removals``, which sends no notice: the parent is going.
"""

from typing import Any

from django.contrib import admin
from django.db import transaction
from django.db.models import Model, QuerySet
from django.forms import BaseInlineFormSet, ModelForm
from django.http import HttpRequest

from apps.audit.access import (
    AuditedAccessModel,
    delete_access_row,
    lock_access_rows,
    record_cascaded_removals,
    save_access_row,
)


class AccessAuditAdminMixin(admin.ModelAdmin[Any]):
    """Record access row changes made through this admin."""

    def save_model(
        self, request: HttpRequest, obj: Any, form: ModelForm[Any], change: bool
    ) -> None:
        if isinstance(obj, AuditedAccessModel):
            save_access_row(obj, actor=request.user)
        else:
            super().save_model(request, obj, form, change)

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        if isinstance(obj, AuditedAccessModel):
            delete_access_row(obj, actor=request.user)
            return
        with transaction.atomic():
            record_cascaded_removals([obj], actor=request.user)
            super().delete_model(request, obj)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        with transaction.atomic():
            if issubclass(self.model, AuditedAccessModel):
                rows = list(queryset.order_by("pk"))
                lock_access_rows(self.model, rows)
                for row in rows:
                    delete_access_row(row, actor=request.user)
                return
            record_cascaded_removals(queryset, actor=request.user)
            super().delete_queryset(request, queryset)

    def save_formset(
        self,
        request: HttpRequest,
        form: ModelForm[Any],
        formset: BaseInlineFormSet[Any, Model, Any],
        change: bool,
    ) -> None:
        model = formset.model
        if model is None or not issubclass(model, AuditedAccessModel):
            super().save_formset(request, form, formset, change)
            return
        with transaction.atomic():
            # commit=False leaves the deleted rows for us to delete.
            rows = formset.save(commit=False)
            lock_access_rows(model, [*formset.deleted_objects, *rows])
            for row in formset.deleted_objects:
                delete_access_row(row, actor=request.user)
            for row in rows:
                save_access_row(row, actor=request.user)
            formset.save_m2m()
